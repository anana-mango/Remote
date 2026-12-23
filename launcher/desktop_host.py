"""Desktop-owned stdio transport with an independently authenticated local server."""
import asyncio
from dataclasses import asdict
import json
import os
from pathlib import Path
import re
import sys
import threading
import time
import tempfile

from launch import Verifier, ownership, reason
from mobile_start import SHIM
from transport import Upstream, Observer, DesktopLink
from windows_host import Identity, processes, package, elevated, desktop_owners
from verify_desktop import Record, STATE, ROOT


def ancestors(shim, image):
    rows=processes()
    pid=rows[shim.pid][1]
    for _ in range(10):
        if rows.get(pid,("",0))[0]!="chatgpt.exe":
            break
        current=Identity.read(pid,image)
        pid=rows[pid][1]
        if rows.get(pid,("",0))[0]!="chatgpt.exe":
            return current
    raise RuntimeError("unexpected_package")


def pipe_reader(loop, queue):
    try:
        while True:
            line=sys.stdin.buffer.readline(64*1024*1024)
            if not line:
                break
            if not line.endswith(b"\n"):
                break
            asyncio.run_coroutine_threadsafe(queue.put(line),loop).result()
    finally:
        if not loop.is_closed():
            asyncio.run_coroutine_threadsafe(queue.put(None),loop)


def write_line(raw):
    data=raw.encode("utf8") if isinstance(raw,str) else raw
    sys.stdout.buffer.write(data.rstrip(b"\r\n")+b"\n")
    sys.stdout.buffer.flush()


async def relay(link, ws, outbound):
    if outbound:
        queue=asyncio.Queue(32)
        threading.Thread(target=pipe_reader,args=(asyncio.get_running_loop(),queue),daemon=True).start()
        while True:
            line=await queue.get()
            if line is None:
                return
            raw=line.decode("utf8").rstrip("\r\n")
            try:
                link.observe(raw,True)
            except (TypeError,ValueError,AttributeError):
                pass
            await ws.send(raw)
    else:
        async for raw in ws:
            try:
                link.observe(raw,False)
            except (TypeError,ValueError,AttributeError):
                pass
            await asyncio.to_thread(write_line,raw)


class Control:
    def __init__(self,upstream,home,record):
        self.upstream,self.home,self.record=upstream,home,record
        self.mobile=None
        self.lock=asyncio.Lock()
        self.stop=threading.Event()

    async def action(self,op,paths):
        async with self.lock:
            if op=="off":
                if self.mobile:
                    await self.mobile.close()
                    self.mobile=None
                return "모바일 연결을 종료했습니다.", None
            if self.record.data.get("status") not in {"LINKED","LIVE"}:
                return "공유 연결이 확인된 후 다시 시도하세요.",None
            if self.mobile and not self.mobile.closed:
                return "기존 모바일 연결을 먼저 해제하세요.",None
            if op=="test":
                from mobile_trial import trial
                folder=ROOT/"output"/("shared-"+str(int(time.time())))
                try:
                    result=await trial(self.upstream,self.home,folder,on_desktop=True)
                except Exception as exc:
                    failure=folder/"failed.json"
                    if not failure.is_file():
                        raise
                    report=json.loads(failure.read_text(encoding="utf8"))
                    stage=report.get("failed_check") or type(exc).__name__
                    note=" · 시험 대화 중단 미확인" if report.get("interrupted")=="unconfirmed" else ""
                    return f"시험 실패 · {stage}{note}\noutput/{folder.name}/failed.json",None
                return f"시험 통과 {len(result['checks'])}개 · output/{folder.name}",None
            if op!="pair" or not paths or not all(p.is_dir() for p in paths):
                return "PC에서 공유할 프로젝트 폴더를 추가하세요.",None
            from mobile_server import Mobile
            mobile=Mobile(self.upstream,self.home,list(paths))
            origin=await mobile.start(private=True)
            self.mobile=mobile
            code=" ".join(mobile.code[i:i+4] for i in range(0,12,4))
            return "같은 Tailscale의 휴대폰으로 열어 주세요.",(origin,code)


async def observe(verifier,control):
    link=verifier.link
    deadline=time.monotonic()+60
    while True:
        link.wakeup.clear()
        try:
            await verifier.tick(handshake_due=time.monotonic()>deadline)
        except Exception:
            try:
                verifier.record.update("UNVERIFIED","observer_offline")
            except OSError:
                pass
        try:
            await asyncio.wait_for(link.wakeup.wait(),5)
        except asyncio.TimeoutError:
            pass


async def parent_lifetime(shim,app):
    while shim.alive() and app.alive():
        await asyncio.sleep(1)


async def run(record,app,shim,exe,home,lab):
    args=sys.argv[1:]
    if ("app-server" not in args or "--analytics-default-enabled" not in args
            or any(x.startswith(("--ws-","--listen","--stdio","--startup-")) for x in args)):
        raise RuntimeError("safety_check")
    env={k:v for k,v in os.environ.items() if not k.startswith("MOBILE_")}
    upstream=Upstream(exe,Path.cwd(),env,server_args=args)
    observer=Observer(upstream,home)
    link=DesktopLink(upstream,None)
    control=Control(upstream,home,record)
    tasks=[]
    try:
        await upstream.wait()
        link.root,link.peer=app,shim
        record.update("WAITING",server=asdict(upstream.identity),server_port=upstream.port,
                      desktop=asdict(app),peer=asdict(shim))
        ws=await upstream.open()
        link.connected=ws
        # In a disposable smoke test the user's existing server must not be queried.
        owner_query=(lambda:{upstream.child.pid}) if lab else lambda:desktop_owners(upstream.child.pid)
        verifier=Verifier(link,observer,record,owner_query)
        channels=[asyncio.create_task(relay(link,ws,d)) for d in (False,True)]
        channels.append(asyncio.create_task(parent_lifetime(shim,app)))
        tasks=channels+[asyncio.create_task(observe(verifier,control))]
        if not lab:
            from mobile_panel import show
            threading.Thread(target=show,args=(control,asyncio.get_running_loop()),daemon=True).start()
        else:
            async def check_mobile():
                for _ in range(300):
                    if record.data.get("status") in {"LINKED","LIVE"}:
                        break
                    await asyncio.sleep(.1)
                from mobile_trial import PC, trial
                from test_desktop_host import TrialPipe
                folder=ROOT/"output"/("host-"+record.data["run"])
                pc=PC(TrialPipe(home))
                try:
                    await trial(upstream,home,folder,pc=pc)
                    (home/"passed").write_text("ok")
                except Exception as exc:
                    import traceback
                    (home/"error").write_text(traceback.format_exc(),encoding="utf8")
                finally:
                    pc.reader.cancel()
                    await asyncio.gather(pc.reader,return_exceptions=True)
            tasks.append(asyncio.create_task(check_mobile()))
        done,_=await asyncio.wait(channels,return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
        return ("CLOSED",None) if record.data.get("first_link") else ("FAILED","early_exit")
    finally:
        control.stop.set()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)
        try:
            if control.mobile:
                await control.mobile.close()
            await observer.close()
            if link.connected:
                await link.connected.close()
        finally:
            upstream.stop()


def main():
    runid=os.environ.get("MOBILE_RUN","")
    if not re.fullmatch("[0-9a-f]{24}",runid):
        return 4
    base=STATE
    lab=os.environ.get("MOBILE_LAB")=="1"
    if lab:
        home=Path(os.environ["CODEX_HOME"]).resolve()
        if (home.name!="home" or not home.parent.name.startswith("codex-v3-test-")
                or not (home/"temporary-test-only").is_file() or (home/"auth.json").exists()):
            return 5
        base=home.parent/"state"
    else:
        if elevated() or os.environ.get("CODEX_HOME"):
            return 5
        home=Path.home()/".codex"
    with ownership(base):
        record=Record(base,runid)
        record.update("STARTING",runner=asdict(Identity.read(os.getpid())),verifier_version=3,
                      transport="desktop_stdio",has_app_binding=bool(os.getenv("CODEX_MCP_PARENT_BINDING")),
                      has_tools_pipe=bool(os.getenv("CODEX_APP_TOOLS_PIPE_PATH")))
        try:
            shim=Identity.read(os.getppid(),SHIM)
            exe=Path(os.environ["MOBILE_CLI_EXE"])
            if lab:
                app=Identity.read(processes()[shim.pid][1])
            else:
                image,binary,version=package()
                if exe!=binary:
                    raise RuntimeError("unexpected_package")
                app=ancestors(shim,image)
                record.data["version"]=version
            status,why=asyncio.run(run(record,app,shim,exe,home,lab))
        except Exception as exc:
            status,why="FAILED",reason(exc)
        record.update(status,why)
        return 0 if status=="CLOSED" else 1


if __name__=="__main__":
    sys.exit(main())
