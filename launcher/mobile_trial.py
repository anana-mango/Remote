"""Closed-loop test, with an isolated cwd and local scripted Responses provider."""
import asyncio
import base64
from contextlib import asynccontextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import time

from companion import ROOT
from mobile_server import Mobile
from transport import Upstream, Observer
from windows_host import package
from lab import Model, message, Client as FixtureClient
from verify_shared import question, command, tool_output, COMMAND, MARKER, STEER, DELTA
from bridge import QUESTION, APPROVAL, RESOLVED
from playwright.async_api import async_playwright
from PIL import Image
from websockets.asyncio.client import connect as websocket
from websockets.exceptions import InvalidStatus
from verify_desktop import now


class PC(FixtureClient):
    """Desktop stdio is protocol-only. Never emit fixture diagnostics on stdout."""
    async def wait(self, method, check=lambda p: True, timeout=15):
        async def find():
            while True:
                self.changed.clear()
                for item in self.events:
                    if item["method"]==method and check(item.get("params",{})):
                        return item
                if self.reader.done():
                    raise ConnectionError()
                await self.changed.wait()
        return await asyncio.wait_for(find(),timeout)


def require(ok, what):
    if not ok:
        raise RuntimeError(what)


# Only the fixed local fixture may receive an automated approval. This is the
# Microsoft-signed 7.6.9 runtime installed on this PC. A changed binary must
# be reviewed before a new digest is accepted. Never trust PATH or an incoming
# CODEX_POWERSHELL_PATH value as an allow-list.
PWSH_SHA256 = "2a6769a3330dc1084d0154bfde7d164ab750ca7f700f313f9d417c1be78b2233"


def fixture_shell(quoted, *, lab_profile=None):
    system = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    bundled = (lab_profile or Path.home()) / ".cache/codex-runtimes/codex-primary-runtime/dependencies/native/powershell/pwsh.exe"
    for name, path in (("system", system), ("codex-pwsh", bundled)):
        # App Server can present a quoted Windows path with doubled separators.
        expected = str(path).casefold()
        if quoted.casefold() not in ('"'+expected+'"', '"'+expected.replace("\\", "\\\\")+'"'):
            continue
        if not path.is_file() or path.resolve() != path:
            return None
        if name == "codex-pwsh" and hashlib.sha256(path.read_bytes()).hexdigest() != PWSH_SHA256:
            return None
        return name
    return None


async def stop_trial_turn(pc, tid, turn):
    """Only called for the test thread just created on this exact connection."""
    try:
        await asyncio.wait_for(pc.call("turn/interrupt", threadId=tid, turnId=turn), 5)
        await pc.wait("turn/completed", lambda p:p["threadId"]==tid and p["turn"]["id"]==turn,
                      timeout=5)
        return "confirmed"
    except Exception:
        return "unconfirmed"


async def remove_empty_trial_dir(cwd):
    # A Desktop watcher can keep the folder open. Python 3.10's recursive
    # TemporaryDirectory cleanup may hide the actual trial failure in this case.
    for delay in (0, .25, .5, 1):
        if delay:
            await asyncio.sleep(delay)
        try:
            cwd.rmdir()
            return "removed"
        except FileNotFoundError:
            return "absent"
        except OSError:
            pass
    return "retained"


def sample():
    buf=io.BytesIO()
    Image.new("RGB",(320,180),(20,155,146)).save(buf,format="PNG")
    return dict(name="sample.png",mimeType="image/png",buffer=buf.getvalue())


def env(root,home):
    keep={"SYSTEMROOT","WINDIR","PATH","PATHEXT","COMSPEC","SYSTEMDRIVE","USERNAME","USERDOMAIN",
          "PROGRAMFILES","PROGRAMFILES(X86)","PROCESSOR_ARCHITECTURE","NUMBER_OF_PROCESSORS",
          "PSMODULEPATH","PROGRAMDATA"}
    return dict({k:v for k,v in os.environ.items() if k.upper() in keep},
        CODEX_HOME=str(home),USERPROFILE=str(root),HOME=str(root),LOCALAPPDATA=str(root),
        APPDATA=str(root),TEMP=str(root),TMP=str(root),NO_PROXY="127.0.0.1,localhost",
        HTTP_PROXY="http://127.0.0.1:1",HTTPS_PROXY="http://127.0.0.1:1",GIT_ALLOW_PROTOCOL="file",
        GIT_TERMINAL_PROMPT="0",GIT_CONFIG_NOSYSTEM="1")


@asynccontextmanager
async def test_server(root):
    _,exe,_=await asyncio.to_thread(package)
    home=root/"home"
    home.mkdir()
    (home/"config.toml").write_text('''check_for_update_on_startup = false
[analytics]
enabled = false
[features]
plugins = false
remote_plugin = false
plugin_sharing = false
''',encoding="utf8")
    server=Upstream(exe,root,env(root,home),server_args=["app-server"])
    try:
        await server.wait()
        yield server,home
    finally:
        server.stop()
        await asyncio.sleep(.7)


async def execute(server,home,cwd,model,port,out,result, *, on_desktop=False,pc=None):
    def check(ok,label):
        if not ok:
            result["failed_check"]=label
        require(ok,label)
        result["checks"].append(label)
    observer=Observer(server,home)
    projects=[cwd]
    if not on_desktop:
        (cwd/"another-project").mkdir()
        projects.append(cwd/"another-project")
    mobile=Mobile(server,home,projects)
    own_pc=pc is None
    if own_pc:
        pc=PC(await server.open())
    release=tid=turn=None
    completed=False
    try:
        if own_pc:
            init=await pc.call("initialize",clientInfo={"name":"desktop_trial","version":"3"},
                               capabilities={"experimentalApi":True})
            check(Path(init["codexHome"]).resolve()==home.resolve(),"PC home")
        provider="probe"+secrets.token_hex(5)
        provider_cfg=dict(name="Local fixture",base_url=f"http://127.0.0.1:{port}/v1",wire_api="responses",
                          request_max_retries=0,stream_max_retries=0)
        cfg={"model_providers":{provider:provider_cfg},"features.default_mode_request_user_input":True,
             "features.request_permissions_tool":True,"features.code_mode_host":False}
        start=await pc.call("thread/start",model="mock-model",modelProvider=provider,config=cfg,
                    sandbox="read-only",approvalPolicy="on-request",cwd=str(cwd),ephemeral=False)
        tid=start["thread"]["id"]
        check(start["modelProvider"]==provider and Path(start["thread"]["cwd"])==cwd,"temporary provider and project")
        q,cmd=question(),command()
        release=model.reply(message("시험 작업이 진행 중입니다."),pause=True)
        model.reply(message(DELTA),q)
        model.reply(cmd)
        model.reply(message("시험이 완료되었습니다."))
        turn=(await pc.call("turn/start",threadId=tid,input=[dict(type="text",text="mobile test")]))["turn"]["id"]
        await model.receive(20)
        await pc.wait("item/completed",lambda p:p["item"]["type"]=="agentMessage")
        check(await observer.check(tid,turn),"live thread & turn")
        origin=await mobile.start()
        original=mobile.session.notify
        def notify(event):
            result["alerts"].append(event)
            original(event)
        mobile.session.notify=notify
        endpoint=origin.replace("http","ws",1)+"/channel"
        try:
            async with websocket(endpoint,origin="https://wrong.invalid",proxy=None):
                raise RuntimeError("foreign origin admitted")
        except InvalidStatus:
            check(True,"foreign origin blocked")
        async with async_playwright() as pw:
            browser=await pw.chromium.launch(headless=True)
            try:
                result["browser"]=browser.version
                page=await browser.new_page(viewport={"width":390,"height":844},has_touch=True,is_mobile=True)
                page.set_default_timeout(7000)
                errors=[]
                page.on("pageerror",lambda e:errors.append(type(e).__name__))
                async def shot(label):
                    width=page.viewport_size["width"]
                    check(await page.evaluate("document.documentElement.scrollWidth<=innerWidth"),label+" fits")
                    result["screens"].append(dict(file=label+".png",width=width))
                    await page.screenshot(path=str(out/(label+".png")),full_page=True)
                await page.goto(origin)
                await shot("pair")
                code=mobile.code
                await page.fill("#code",code)
                await page.tap("#join")
                await page.wait_for_selector("#desk")
                await page.locator("#open:enabled").wait_for()
                check(mobile.session.choices.get(tid)==0,"project scoped list")
                async with websocket(endpoint,origin=origin,proxy=None) as wrong:
                    await wrong.send(json.dumps({"code":code}))
                    check(json.loads(await wrong.recv())["kind"]=="denied","pair code single use")
                await page.tap("#open")
                await page.wait_for_selector("#send")
                check(mobile.session.turn==turn,"mobile same turn")
                await page.tap("#toggleTools")
                await page.fill("#text",STEER)
                if not on_desktop:
                    await page.select_option("#project","1")
                    check(await page.is_disabled("#send"),"mismatched selection disabled")
                    await page.select_option("#project","0")
                    check(await page.input_value("#text")==STEER,"draft after project switch")
                await page.set_input_files("#file",sample())
                await page.wait_for_selector("#thumb",state="visible")
                await shot("photo")
                await page.set_viewport_size({"width":820,"height":844})
                check(await page.input_value("#text")==STEER and await page.is_visible("#thumb"),"draft survives resize")
                await page.set_viewport_size({"width":360,"height":780})
                await shot("narrow")
                await page.tap("#send")
                await page.locator("#progress").filter(has_text="추가 지시 접수").wait_for()
                if not on_desktop:
                    await page.select_option("#project","1")
                    check(await page.input_value("#session")!=tid,"browsing a different project before question")
                release.set()
                received=await model.receive()
                check(STEER in json.dumps(received,ensure_ascii=False),"Korean steer reached model")
                imgs=[it["image_url"] for msg in received for it in msg.get("content",[]) if isinstance(it,dict) and it.get("type")=="input_image"]
                check(len(imgs)==1 and imgs[0].startswith("data:image/jpeg;base64,"),"one real image payload")
                image=Image.open(io.BytesIO(base64.b64decode(imgs[0].split(",")[1])))
                check(image.size==(320,180) and not image.getexif(),"image dimensions and no EXIF")
                request=await pc.wait(QUESTION)
                await page.get_by_role("button",name="작은 표본").wait_for()
                check(await page.input_value("#session")==tid and
                      await page.get_by_role("button",name="작은 표본").is_enabled(),
                      "pending question restores correct project and enabled answer")
                await page.locator("#toast").filter(has_text="질문에 답변이 필요합니다.").wait_for()
                check(True,"question alert displayed")
                check(request["id"] in mobile.session.pending,"shared question id")
                check(DELTA in await page.inner_text("#feed"),"live response text")
                await shot("question")
                await page.reload()
                await page.get_by_role("button",name="작은 표본").wait_for()
                await page.get_by_role("button",name="작은 표본").tap()
                await pc.wait(RESOLVED,lambda p:p["requestId"]==request["id"])
                check("작은 표본" in tool_output(await model.receive(),q),"question result after reconnect")
                approval=await pc.wait(APPROVAL)
                await page.get_by_role("button",name="한 번 허용").wait_for()
                await page.locator("#toast").filter(has_text="명령 승인 요청이 도착했습니다.").wait_for()
                check(True,"approval alert displayed")
                p=approval["params"]
                check(approval["id"] in mobile.session.pending and p["threadId"]==tid and p["turnId"]==turn,
                      "shared approval id and turn")
                app,separator,arguments=p["command"].partition(" -NoProfile -Command ")
                check(p["cwd"]==str(cwd) and p["itemId"]==cmd["call_id"],"approval cwd and item")
                check(bool(separator) and arguments=='"'+COMMAND+'"',"only fixed harmless trial command")
                lab_profile=None
                if not on_desktop and not own_pc and os.getenv("MOBILE_LAB")=="1":
                    lab_profile=Path(os.environ["MOBILE_LAB_PROFILE"])
                result["fixture_shell"]=fixture_shell(app,lab_profile=lab_profile)
                check(result["fixture_shell"] is not None,"verified PowerShell executable")
                await page.set_viewport_size({"width":820,"height":844})
                await shot("approval")
                async def confirm(dialog):
                    if (dialog.type=="confirm" and p["command"] in dialog.message
                            and fixture_shell(app,lab_profile=lab_profile)==result["fixture_shell"]):
                        await dialog.accept()
                    else:
                        await dialog.dismiss()
                page.on("dialog",confirm)
                await page.get_by_role("button",name="한 번 허용").tap()
                await pc.wait(RESOLVED,lambda x:x["requestId"]==approval["id"])
                result_text=tool_output(await model.receive(20),cmd)
                check("code 0" in result_text and result_text.rstrip().endswith(MARKER),"fixed command exit 0")
                await pc.wait("turn/completed",lambda p:p["turn"]["id"]==turn and p["turn"]["status"]=="completed")
                completed=True
                await page.locator("#progress").filter(has_text="대기 중").wait_for()
                await page.locator("#toast").filter(has_text="작업이 끝났습니다.").wait_for()
                check(True,"completion alert displayed")
                check(not await page.is_visible("#ask"),"approval removed")
                check(result["alerts"]==["ask","approve","done"],"notifications once per event")
                check(len([e for e in pc.events if e["method"]=="turn/started"])==1,"no duplicate turn")
                check(not errors,"no browser errors")
                await shot("finished")
                check(await page.evaluate("navigator.serviceWorker.ready.then(r=>!!r.active)"),"service worker active")
                if not on_desktop:
                    await page.tap("#new")
                    await page.locator("#progress").filter(has_text="새 대화").wait_for()
                    check(mobile.session.thread!=tid,"new session")
                await mobile.close()
                await page.wait_for_selector("#pair")
                check(await page.evaluate("!localStorage.getItem('access') && !document.getElementById('feed').textContent"),
                      "PC revoke clears token and conversation")
            finally:
                await browser.close()
        result["end"]=now()
        return result
    finally:
        if release:
            release.set()
        if own_pc and turn and not completed:
            result["interrupted"]=await stop_trial_turn(pc,tid,turn)
        await mobile.close()
        await observer.close()
        if own_pc:
            await pc.close()


async def trial(server,home,out,*,on_desktop=False,pc=None):
    out.mkdir(parents=True,exist_ok=False)
    model=Model()
    result=dict(start=now(),desktop_server=on_desktop,server_pid=server.child.pid,
                model="scripted loopback",checks=[],alerts=[],screens=[])
    cwd=Path(tempfile.mkdtemp(prefix="codex-mobile-task-")).resolve()
    try:
        async with await asyncio.start_server(model.handle,"127.0.0.1",0) as http:
            await execute(server,home,cwd,model,http.sockets[0].getsockname()[1],out,result,
                          on_desktop=on_desktop,pc=pc)
        result["status"]="PASS"
    except BaseException as exc:
        # Do not log RPC payloads, conversation ids, command lines or credentials.
        result.update(status="FAILED",error=type(exc).__name__,end=now())
        raise
    finally:
        if not on_desktop:
            await remove_empty_trial_dir(cwd/"another-project")
        result["cleanup"]=await remove_empty_trial_dir(cwd)
        if result["cleanup"]=="retained":
            result["temporary_folder"]=cwd.name
        filename="result.json" if result.get("status")=="PASS" else "failed.json"
        (out/filename).write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf8")
    await asyncio.sleep(.7)
    return result


async def main():
    out=ROOT/"output"/("trial-"+str(int(time.time())))
    print(out,flush=True)
    with tempfile.TemporaryDirectory(prefix="codex-mobile-home-") as tmp:
        async with test_server(Path(tmp).resolve()) as (server,home):
            result=await trial(server,home,out)
    print(json.dumps(result))


if __name__=="__main__":
    asyncio.run(main())
