"""Touch UI and real Mobile WebSocket with an isolated scripted PC."""
import argparse
import asyncio
import base64
from datetime import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import sys
from unittest.mock import AsyncMock, patch

from PIL import Image, ImageDraw
from test_phone_ui import Fixture, async_playwright


def sample(index):
    colors = ["#157f72","#cf704d","#536ac1","#deab39","#57516c","#44798a"]
    im = Image.new("RGB",(360+index,300),colors[index])
    pen = ImageDraw.Draw(im)
    pen.ellipse((188,45,255,112),fill="#fff3c9")
    pen.polygon([(0,230),(110,92),(290,300),(0,300)],fill="#e1efea")
    pen.polygon([(75,300),(262,136),(370,246),(370,300)],fill="#193741")
    buf = io.BytesIO()
    im.save(buf,format="PNG")
    return dict(name=f"photo-{index}.png", mimeType="image/png", buffer=buf.getvalue())


async def main(out):
    out.mkdir(parents=True,exist_ok=False)
    fixture = Fixture()
    server, s = fixture.server, fixture.s
    root = Path.cwd()
    s.projects = [root,root/"launcher"]
    s.index = [dict(project=0,id="sample-01",title="모바일 사진 첨부 테스트")]
    s.action = fixture.original
    history = {"past-001":(root/"old",s.projects[1]),"past-002":(root/"old",s.projects[1])}
    calls = []
    async def rpc(method,**k):
        calls.append(method)
        if method=="thread/list":
            return {"data":[dict(id="sample-01",cwd=str(root),name="모바일 사진 첨부 테스트")]
                    if k["cwd"]==str(root) else []}
        if method=="thread/read":
            return {"thread":dict(id=k["threadId"],cwd=str(root/"old"),name="이전 세션 "+k["threadId"][-1])}
        if method=="thread/turns/list":
            return {"data":[dict(items=[dict(type="agentMessage",text="이전 폴더에 저장된 대화입니다.")])]}
        raise AssertionError(method)
    client = AsyncMock()
    client.call = rpc
    s.messages = [dict(who="me",text="사진 여러 장을 한꺼번에 보낼 수 있어?"),
                  dict(who="pc",text="사진을 최대 6장까지 선택하세요. 썸네일을 누르면 크게 볼 수 있고, ×를 누르면 그 사진만 빠집니다.")]
    now = lambda:datetime.now().astimezone().isoformat()
    log = dict(pid=os.getpid(),started=now(),command=sys.argv,os=platform.platform(),
               origin=await server.start(),calls=calls,checks=[],layouts=[],errors=[])
    paths = ["mobile/"+v for v in ("index.html","app.css","app.js","reader.js")]
    paths += ["launcher/"+v+".py" for v in ("companion","mobile_server","project_history")]
    log["hashes"] = {p:hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in paths}
    def check(ok,name):
        assert ok,name
        log["checks"].append(name)
    try:
        with patch("companion.connect",AsyncMock(return_value=client)),patch("companion.moved_threads",return_value=history):
            async with async_playwright() as pw:
                browser = await pw.chromium.launch()
                log["browser"] = browser.version
                try:
                    page = await browser.new_page(viewport=dict(width=390,height=844),has_touch=True,is_mobile=True)
                    page.set_default_timeout(6000)
                    page.on("pageerror",lambda e:log["errors"].append(str(e)))
                    await page.goto(server.origin)
                    await page.fill("#code",server.code)
                    await page.tap("#join")
                    await page.wait_for_selector("#text")
                    check(await page.locator("#file").evaluate("f=>f.multiple"),"photo picker accepts multiple files")
                    await page.fill("#text","이 사진들을 순서대로 비교해 줘.")
                    files = [sample(i) for i in range(6)]
                    async def count(n):
                        await page.wait_for_function("n=>document.querySelectorAll('.photo-card').length===n && !document.querySelector('#send').disabled",arg=n)
                    await page.set_input_files("#file",files[:3])
                    await count(3)
                    await page.get_by_label("사진 2 크게 보기").tap()
                    check(await page.locator("#mediaBody img").evaluate("x=>x.naturalWidth===361"),"individual full preview")
                    await page.tap("#closeMedia")
                    await page.get_by_label("사진 2 삭제").tap()
                    await count(2)
                    await page.set_input_files("#file",files[3:5])
                    await count(4)
                    await page.evaluate("""async () => {
                      const data=new DataTransfer();
                      for(const img of [...document.querySelectorAll('.inspect img')].slice(0,2)){
                        const bytes=Uint8Array.from(atob(img.src.split(',')[1]),x=>x.charCodeAt(0));
                        data.items.add(new File([bytes],'paste.jpg',{type:'image/jpeg'}));
                      }
                      document.querySelector('#text').dispatchEvent(new ClipboardEvent('paste',{clipboardData:data}));
                    }""")
                    await count(6)
                    await page.set_input_files("#file",files[:1])
                    await page.get_by_text("사진은 최대 6장",exact=False).last.wait_for()
                    check(await page.locator(".photo-card").count()==6,"over limit preserved previous six photos")
                    await page.reload()
                    await count(6)
                    check(await page.input_value("#text")=="이 사진들을 순서대로 비교해 줘.","tab reload restores six photos and Korean text")
                    for w,h in [(390,844),(320,568),(844,390),(820,1180),(390,844)]:
                        await page.set_viewport_size({"width":w,"height":h})
                        await page.wait_for_function("()=>document.body.classList.contains('compact')===(innerHeight<=560)")
                        await page.evaluate("()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
                        dims=await page.evaluate("""() => {
                            const box=document.querySelector('#desk'), strip=document.querySelector('#photos');
                            const send=document.querySelector('#send'), r=send.getBoundingClientRect();
                            return {width:innerWidth,height:innerHeight,overflow:box.scrollWidth-box.clientWidth,
                                    count:strip.children.length,hit:document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)===send,
                                    zoom:visualViewport.scale}
                        }""")
                        log["layouts"].append(dims)
                        check(not dims["overflow"] and dims["count"]==6 and dims["hit"],f"layout {w}x{h}")
                        if w in (390,820,320): await page.screenshot(path=out/f"photos-{w}.png")
                    await page.tap("#send")
                    await page.wait_for_selector("#preview",state="hidden")
                    check(len(fixture.pc.calls)==1,"one transaction")
                    method, params = fixture.pc.calls[0]
                    widths = [Image.open(io.BytesIO(base64.b64decode(x["url"].split(",")[1]))).width
                              for x in params["input"] if x["type"]=="image"]
                    log["widths"] = widths
                    check(method=="turn/steer" and widths==[360,362,363,364,360,362],"six JPEGs in selected order after deletion, append and paste")
                    check(await page.evaluate("!sessionStorage.getItem('codex.mobile.draft.image')"),"ack clears image draft")
                    check(len(s.state()["messages"][-1]["assets"])==6,"all six sent pictures available for the reader")
                    await page.set_input_files("#file",[files[0],dict(name="bad.png",mimeType="image/png",buffer=b"bad")])
                    await count(1)
                    check("2번 제외" in await page.inner_text("#toast"),"unreadable image identified and valid image retained")
                    await page.tap("#remove")
                    check(await page.is_disabled("#send"),"empty composer after removal blocks empty submission")
                    await page.tap("#browse")
                    await page.locator("#entries .history").first.wait_for()
                    check(await page.locator("#entries .history").count()==2 and calls.count("thread/list")==2,"auto refresh and two linked histories")
                    await page.screenshot(path=out/"history-list.png")
                    await page.locator("#entries .history").first.tap()
                    await page.get_by_text("이전 폴더에 저장된 대화입니다.").wait_for()
                    check(await page.is_hidden("#composer") and "읽기 전용" in await page.inner_text("#progress")
                          and "thread/resume" not in calls,"history read without resume or composer")
                    check(await page.locator("#progress span").evaluate("e=>e.scrollWidth<=e.clientWidth"),"history explanation fits")
                    await page.screenshot(path=out/"history-open.png")
                    check(not log["errors"],"no page errors")
                    log["status"]="PASS"
                except Exception:
                    log["status"]="FAIL"
                    await page.screenshot(path=out/"failure.png")
                    raise
                finally:
                    await browser.close()
    finally:
        await server.close()
        log["closed"]=now()
        (out/"results.json").write_text(json.dumps(log,indent=2,ensure_ascii=False),encoding="utf8")
        print(len(log["checks"]),log.get("status"),log["errors"])


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--output",type=Path,required=True)
    asyncio.run(main(parser.parse_args().output))
