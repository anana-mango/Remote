"""Model controls with the actual phone channel and a scripted offline Codex client."""
import argparse
import asyncio
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import platform
import sys

from test_phone_ui import Fixture, async_playwright
from test_session_models import models


async def run(out):
    out.mkdir(parents=True,exist_ok=False)
    f=Fixture()
    s=f.s
    s.projects=[Path("Remote"),Path("Example Workspace")]
    s.turn=None
    s.messages=[dict(who="pc",text="세션의 모델과 추론 강도는 위에서 확인할 수 있어요.")]
    s.config=dict(model="gpt-6.3-astra",effort="xhigh",source="server")
    s.index=[dict(id="sample-01",title="모바일 원격제어",project=0),
             dict(id="sample-02",title="태블릿 사용성 검토",project=0,
                  settings=dict(model="gpt-6.1-sol",effort="high",source="record")),
             dict(id="sample-03",title="이전 작업 기록",project=1,history=True,
                  settings=dict(model="gpt-6-astra",effort="ultra",source="record")),
             dict(id="sample-04",title="이전 설계 검토",project=1,history=True)]
    calls=[]
    async def pc(method,**args):
        calls.append(method)
        if method=="model/list":
            return {"data":models()}
        assert method=="turn/start"
        assert args["threadId"]=="sample-01" and args["model"]=="gpt-6.1-sol" and args["effort"]=="high"
        return {"turn":{"id":"turn1"}}
    f.pc.call=pc
    async def action(m):
        if m["op"]=="list":
            return
        if m["op"]=="open":
            await s.leave()
            s.thread=m["id"]
            s.read_only=True
            s.messages=[dict(who="pc",text="이전 기록입니다.")]
            return
        await f.original(m)
    s.action=action
    now=lambda:datetime.now().astimezone().isoformat()
    data=dict(pid=os.getpid(),command=sys.argv,started=now(),os=platform.platform(),origin=await f.server.start(),
              checks=[],errors=[],layouts=[],calls=calls,hashes={})
    for path in ["mobile/index.html","mobile/app.css","mobile/app.js","launcher/companion.py","launcher/session_models.py"]:
        data["hashes"][path]=hashlib.sha256(Path(path).read_bytes()).hexdigest()
    def check(ok,name):
        assert ok,name
        data["checks"].append(name)
    try:
        async with async_playwright() as pw:
            browser=await pw.chromium.launch()
            data["browser"]=browser.version
            try:
                page=await browser.new_page(viewport=dict(width=390,height=844),is_mobile=True,has_touch=True)
                page.set_default_timeout(10000)
                page.on("pageerror",lambda e:data["errors"].append(str(e)))
                await page.goto(data["origin"])
                await page.fill("#code",f.server.code)
                await page.tap("#join")
                await page.locator("#toggleTools:enabled").tap()
                await page.wait_for_selector("#modelInfo")
                check("6.3-astra" in await page.inner_text("#modelLabel") and "매우 높음" in await page.inner_text("#effortLabel"),"active session setting")
                await page.screenshot(path=out/"phone.png")
                await page.tap("#browse")
                lines=await page.locator("#entries .model-line").all_text_contents()
                check(len(lines)==4 and "6.1-sol" in lines[1] and "최고" in lines[2] and "미확인" in lines[3],"recorded models, ultra and unknown in catalog")
                await page.screenshot(path=out/"list.png")
                await page.tap("#closeCatalog")
                await page.select_option("#session","sample-02")
                await page.tap("#modelInfo")
                check(await page.is_hidden("#modelPicker") and "6.1-sol" in await page.inner_text("#modelDetails"),"unopened session is view only")
                await page.tap("#closeModel")
                await page.select_option("#session","sample-01")
                await page.fill("#text","세션별 설정 확인")
                await page.tap("#modelInfo")
                await page.tap("#loadModels")
                await page.wait_for_selector("#modelFields")
                check(await page.locator("#modelSelect option").count()==3,"only visible models and placeholder")
                await page.select_option("#modelSelect","gpt-6.1-sol")
                await page.select_option("#effortSelect","high")
                for w,h in [(390,844),(320,568),(844,390),(820,1180),(390,844)]:
                    await page.set_viewport_size(dict(width=w,height=h))
                    await page.evaluate("new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
                    await page.locator("#stageModel").scroll_into_view_if_needed()
                    dims=await page.evaluate("""() => {
                      const d=document.querySelector('#modelDialog'),btn=document.querySelector('#stageModel'),r=btn.getBoundingClientRect();
                      return {width:innerWidth,height:innerHeight,zoom:visualViewport.scale,overflow:d.scrollWidth-d.clientWidth,
                              hit:document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)===btn};
                    }""")
                    data["layouts"].append(dims)
                    check(dims["hit"] and not dims["overflow"] and await page.input_value("#effortSelect")=="high",f"picker {w}x{h}")
                    if w in (390,320,820): await page.screenshot(path=out/f"picker-{w}.png")
                await page.tap("#stageModel")
                check(calls==["model/list"] and "다음 지시" in await page.inner_text("#modelSource"),"stage without changing PC")
                await page.reload()
                await page.wait_for_selector("#modelInfo")
                check("다음 지시" in await page.inner_text("#modelSource") and await page.input_value("#text")=="세션별 설정 확인","reload keeps staged pair with draft")
                await page.tap("#modelInfo")
                await page.tap("#inheritModel")
                check("6.3-astra" in await page.inner_text("#modelInfo"),"cancel restores original")
                await page.tap("#modelInfo")
                await page.tap("#loadModels")
                await page.select_option("#modelSelect","gpt-6.1-sol")
                await page.select_option("#effortSelect","high")
                await page.tap("#stageModel")
                await page.tap("#send")
                await page.locator("#progress").filter(has_text="작업 중").wait_for()
                check(calls==["model/list","model/list","turn/start"],"selected pair submitted once")
                s.handle(dict(method="model/rerouted",params=dict(threadId=s.thread,turnId=s.turn,toModel="gpt-6.3-astra")))
                await f.publish()
                await page.tap("#modelInfo")
                await page.locator("#modelDetails").filter(has_text="실행 모델").wait_for()
                check(await page.is_hidden("#modelPicker") and "gpt-6.1-sol" in await page.inner_text("#modelDetails"),"active reroute separated from configured model")
                await page.screenshot(path=out/"reroute.png")
                f.event("approval")
                await f.publish()
                await page.wait_for_selector("#ask")
                check(await page.is_hidden("#modelDialog"),"approval takes precedence")
                s.pending.clear()
                s.handle(dict(method="turn/completed",params=dict(threadId=s.thread,turn=dict(id=s.turn,status="completed"))))
                await f.publish()
                await page.wait_for_selector("#ask",state="hidden")
                await page.tap("#browse")
                await page.locator("#entries .history").first.tap()
                await page.locator("#progress").filter(has_text="읽기 전용").wait_for()
                await page.tap("#modelInfo")
                check(await page.is_hidden("#modelPicker") and "ultra" in await page.inner_text("#modelDetails"),"relocated history cannot be changed")
                await page.screenshot(path=out/"readonly.png")
                check(not data["errors"],"no page errors")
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
        print(len(data["checks"]),data.get("status"),data["errors"])


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--output",type=Path,required=True)
    asyncio.run(run(parser.parse_args().output))
