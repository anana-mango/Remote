"""Exercise the disclosure on the shipped web UI and loopback transport, without a live Codex."""
import argparse
import asyncio
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import platform
import sys

from test_phone_ui import Fixture, async_playwright, sample


async def run(out):
    out.mkdir(parents=True,exist_ok=False)
    f = Fixture()
    s = f.s
    s.projects = [Path("Remote"),Path("다른 프로젝트")]
    s.index[0]["title"] = "모바일 대화 화면 개선"
    s.config = dict(model="gpt-6.3-astra",effort="xhigh",source="server")
    s.thread = None
    s.turn = None
    now = lambda:datetime.now().astimezone().isoformat()
    data = dict(pid=os.getpid(),started=now(),command=sys.argv,os=platform.platform(),
                origin=await f.server.start(),checks=[],layouts=[],errors=[])
    data["hashes"] = {p:hashlib.sha256(Path(p).read_bytes()).hexdigest()
                      for p in ["mobile/index.html","mobile/app.css","mobile/app.js"]}
    def check(ok, label):
        assert ok, label
        data["checks"].append(label)
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch()
            try:
                data["browser"] = browser.version
                page = await browser.new_page(viewport=dict(width=390,height=844),has_touch=True,is_mobile=True)
                page.set_default_timeout(8000)
                page.on("pageerror",lambda error:data["errors"].append(str(error)))
                async def settle():
                    await page.evaluate("new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
                async def measure():
                    await settle()
                    return await page.evaluate("""() => {
                      const el=id=>document.getElementById(id),feed=el("feed"),desk=el("desk");
                      const hit=id=>{const e=el(id),r=e.getBoundingClientRect();
                        return e.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))};
                      return {w:innerWidth,h:innerHeight,zoom:visualViewport.scale,feed:feed.clientHeight,
                        overflow:desk.scrollWidth-desk.clientWidth,vertical:desk.scrollHeight-desk.clientHeight,
                        top:feed.scrollTop,bottom:feed.scrollHeight-feed.scrollTop-feed.clientHeight,
                        bar:el("bar").offsetHeight,nav:el("sessionTools").offsetHeight,
                        toggle:hit("toggleTools"),browse:hit("browse"),send:hit("send"),
                        expanded:el("toggleTools").getAttribute("aria-expanded")};
                    }""")
                async def toggle():
                    await page.tap("#toggleTools")
                    return await measure()
                await page.goto(data["origin"])
                await page.fill("#code",f.server.code)
                await page.tap("#join")
                await page.wait_for_selector("#open:enabled")
                check(await page.is_visible("#project") and await page.is_disabled("#toggleTools"),"initial controls visible before selection")
                await page.tap("#open")
                await page.wait_for_selector("#text")
                check(await page.is_hidden("#sessionTools"),"first open folds controls")
                s.config = dict(model="gpt-6.3-astra",effort="xhigh",source="server")
                s.turn="test-turn"
                s.messages=[dict(who=who,text=value) for _ in range(6) for who,value in [
                    ("me","프로젝트마다 여러 대화를 열어 두고 싶어."),
                    ("pc","전체 목록에서 프로젝트를 고르면 세션별 모델과 추론 강도를 함께 볼 수 있어요."),
                    ("me","상단을 접어도 지금 읽던 곳을 유지할 수 있어?"),
                    ("pc","대화 제목 옆의 **설정**을 누르면 프로젝트, 세션, 모델을 펼칠 수 있어요. 읽던 위치는 그대로 유지됩니다.")]]
                await f.publish()
                await page.locator("#progress").filter(has_text="작업 중").wait_for()
                await page.fill("#text","이어서 정리해 줘.")
                for w,h in [(390,844),(320,568),(820,1180)]:
                    await page.set_viewport_size(dict(width=w,height=h))
                    await settle()
                    await page.evaluate("document.querySelector('#feed').scrollTop=1000000")
                    folded = await measure()
                    await page.screenshot(path=out/f"folded-{w}.png")
                    opened = await toggle()
                    await page.screenshot(path=out/f"expanded-{w}.png")
                    again = await toggle()
                    data["layouts"].append(dict(folded=folded,opened=opened,gain=folded["feed"]-opened["feed"]))
                    check(folded["expanded"]=="false" and not folded["nav"] and opened["expanded"]=="true"
                          and opened["nav"]>0 and folded["feed"]-opened["feed"]>=100 and
                          again["feed"]==folded["feed"],f"restores chat area {w}")
                    check(all(m["toggle"] and m["browse"] and m["send"] and not m["overflow"]
                              and not m["vertical"] and abs(m["bottom"])<=2 for m in (folded,opened,again)),f"touch targets and bottom follow {w}")
                await page.set_viewport_size(dict(width=390,height=844))
                await page.set_input_files("#file",sample())
                await page.wait_for_selector("#thumb")
                await page.evaluate("document.querySelector('#feed').scrollTop=145")
                await page.wait_for_selector("#latest")
                await toggle()
                await page.select_option("#session","sample-02")
                check(await page.is_disabled("#send"),"previewing another target locks sending")
                after = await toggle()
                check(after["top"]==145 and await page.is_visible("#latest"),"reading position stable when toggling")
                check(await page.input_value("#session")=="sample-01" and await page.is_enabled("#send")
                      and await page.input_value("#text")=="이어서 정리해 줘." and await page.is_visible("#thumb"),
                      "discard uncommitted preview on fold with draft and image retained")
                await page.tap("#latest")
                await page.reload()
                await page.wait_for_selector("#thumb")
                check(await page.is_hidden("#sessionTools") and await page.input_value("#text")=="이어서 정리해 줘.","folded preference survives reload")
                await toggle()
                await page.reload()
                await page.wait_for_selector("#thumb")
                check(await page.is_visible("#modelInfo"),"explicit expansion survives reload")
                await page.set_viewport_size(dict(width=844,height=390))
                await settle()
                check(await page.is_hidden("#sessionTools"),"short screen folds automatically")
                await toggle()
                check(await page.is_visible("#sessionTools") and await page.is_visible("#modelInfo"),"controls still reachable in landscape")
                await page.tap("#modelInfo")
                await page.wait_for_selector("#modelDialog")
                await page.tap("#closeModel")
                await page.set_viewport_size(dict(width=390,height=844))
                await settle()
                f.event("approval")
                await f.publish()
                await page.wait_for_selector("#ask")
                check(await page.is_hidden("#sessionTools") and await page.is_disabled("#toggleTools")
                      and await page.is_enabled("#browse"),"approval priority and target accessible")
                s.pending.clear()
                await f.publish()
                await page.wait_for_selector("#thumb")
                check(await page.is_visible("#sessionTools"),"restore expansion after approval")
                check(not data["errors"] and not f.pc.calls and not f.pc.answers,"no page errors or PC commands")
                data["status"]="PASS"
            except Exception:
                data["status"]="FAIL"
                await page.screenshot(path=out/"failure.png")
                raise
            finally:
                await browser.close()
    finally:
        await f.server.close()
        data["closed"]=now()
        (out/"result.json").write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding="utf8")
        print(data.get("status"),len(data["checks"]),data["errors"])


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--output",type=Path,required=True)
    asyncio.run(run(parser.parse_args().output))
