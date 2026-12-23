"""Offline presentation and session tests. Exposes only newly created local fixtures."""
import argparse
import asyncio
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from test_phone_ui import Fixture, async_playwright, sample
from companion import public_history
from mobile_media import Media

TABLE = """## 모바일 앱 사용성 테스트 10개 항목

| 번호 | 테스트 항목 | 정상 동작 기준 |
|---|---|---|
| 1 | PC 연결 | 연결 코드 입력 후 정상 접속 |
| 2 | 프로젝트 목록 | 허용된 프로젝트가 정확하게 표시됨 |
| 3 | 세션 전환 | 선택한 세션의 대화 내용이 표시됨 |
| 4 | 새 세션 생성 | 기존 대화와 분리된 새 대화가 열림 |
| 5 | 실시간 동기화 | PC와 모바일의 대화 내용이 동기화됨 |
| 6 | 한글 입력 | 글자 깨짐이나 입력 누락이 없음 |
| 7 | 이미지 첨부 | 사진 선택과 미리보기, 삭제가 정상 작동함 |
| 8 | 화면 회전 | 가로·세로 전환 시 입력 내용과 화면 배치가 유지됨 |
| 9 | 승인 및 질문 응답 | 요청 내용과 선택 버튼이 정상 표시됨 |
| 10 | 푸시 알림 | 작업 완료 시 잠금 화면에 알림이 도착함 |

모바일 테스트 완료"""
DOC = """## 이번 주 진행 상황

**검토 완료** · *모바일과 태블릿* · ~~보류~~

- [x] 화면 점검
- [ ] 수신 확인

> 연결 중인 기기에서 확인하세요.

```python
def total(values):
    return sum(values)
```

$$\\sum_{i=1}^n i=\\frac{n(n+1)}{2}$$

[참고 링크](https://example.org/)

```text
a|b
---|---
1|2
```
"""
CHART = """### 요일별 처리 건수
```chart
{"type":"bar","data":{"labels":["월","화","수","목","금"],"datasets":[{"label":"완료","data":[4,7,3,9,6],"backgroundColor":"#168576","borderRadius":5}]},"options":{"plugins":{"legend":{"display":false}}}}
```
"""
FLOW = """### 연결 흐름
```mermaid
flowchart TD
  A[모바일] --> B{PC 확인}
  B -->|허용| C[작업 진행]
  B -->|거절| D[중지]
```
"""
WIDE = """|번호|지역|일자|진행|상태|메모|
|--|--|--|--:|:--:|--|
|1|강남|금요일|12|**완료**|가\\|나|
|2|성동|목요일|7|진행|`참조`|"""
HTML = """<style>
body{font-family:system-ui;background:#ecf5f2;color:#103d3a;padding:12px}
#panel{display:grid;grid-template-columns:1fr 1fr;gap:12px}
section{padding:18px;background:white;border-radius:15px}
button{border:0;background:#087268;font-size:16px;font-weight:600;border-radius:10px;color:white;padding:13px}
#count{font-size:36px;font-weight:700;display:block;margin:12px 0}
@media(max-width:600px){#panel{grid-template-columns:1fr}}
</style>
<h2>오늘의 작업</h2>
<div id="panel"><section>검토할 항목<span id="count">3</span><button id="plus">항목 추가</button></section>
<section>모바일 검토<p>카드를 눌러 변경 사항을 확인하세요.</p><img src="sample.png" alt="예시"></section></div>
<script>
const count = document.getElementById("count");
document.getElementById("plus").onclick=()=>count.textContent=String(Number(count.textContent)+1);
try {window.parent.document.title="UNSAFE";}catch{document.body.dataset.isolated="yes";}
try {window.localStorage.getItem("access");}catch{document.body.dataset.blocked="yes";}
</script>"""


async def walk(f,page,root,out,log):
    def check(test,name):
        if not test:
            raise AssertionError(name)
        log["checks"].append(name)

    async def show(text):
        f.s.messages=[dict(who="pc",text=text)]
        await f.publish()
        await page.locator("#feed").get_by_text(text.split("\n")[0].lstrip("# "),exact=True).wait_for()

    async def picture(name):
        await page.screenshot(path=out/(name+".png"))

    async def first():
        await page.locator("#feed").evaluate("e=>e.scrollTop=0")
        await page.evaluate("new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r(true))))")

    async def shut():
        await page.tap("#closeMedia")
        await page.locator("#mediaView").wait_for(state="hidden")

    f.s.media.project=root
    f.s.media.home=root/"private"
    project_image=root/"sample.png"
    project_image.write_bytes(sample()["buffer"])
    (root/"demo.html").write_text(HTML,encoding="utf8")
    viz=f.s.media.home/"visualizations"/"2026"/"12"/"22"/f.s.thread/"test.html"
    viz.parent.mkdir(parents=True)
    viz.write_text(HTML.replace('<img src="sample.png" alt="예시">',''),encoding="utf8")
    f.s.messages=[dict(who="pc",text=TABLE)]
    await page.goto(f.server.origin)
    await page.fill("#code",f.server.code)
    await page.tap("#join")
    await page.locator("#feed tbody tr").first.wait_for()
    for w,h in [(369,800),(320,640),(390,844),(844,390),(820,1180),(369,800)]:
        await page.set_viewport_size(dict(width=w,height=h))
        await first()
        result=await page.evaluate("""() => {
            const feed=document.querySelector('#feed'), table=feed.querySelector('table');
            const button=document.querySelector('#latest').getBoundingClientRect();
            return {width:innerWidth,height:innerHeight,rows:table.tBodies[0].rows.length,
             cols:table.tHead.rows[0].cells.length,
             over:Math.max(feed.scrollWidth-feed.clientWidth,document.documentElement.scrollWidth-innerWidth),
             clipped:[...table.querySelectorAll("td,th")].filter(e=>e.scrollWidth>e.clientWidth+1).length,
             overlap:button.height>0 && button.bottom>feed.getBoundingClientRect().top+.5};
        }""")
        log["measurements"].append(result)
        check(result["rows"]==10 and result["cols"]==3 and not result["over"] and
              not result["clipped"] and not result["overlap"],f"10 rows 3 columns {w}x{h}")
        if w in (369,820):
            await picture("table-"+str(w))
    await page.tap(".table-tools button")
    check(await page.locator("#mediaBody td").count()==30,"expanded 30 cells")
    await picture("table-large")
    await shut()
    await show(DOC+"\\(a^2+b^2=c^2\\)\n")
    await first()
    check(await page.locator("#feed strong").count()==1 and await page.locator("#feed blockquote").count()==1
          and await page.locator("#feed li").count()==2 and await page.locator("#feed del").count()==1,
          "headings lists quotes and inline emphasis")
    check(await page.locator("#feed pre code").count()==2 and await page.locator("#feed table").count()==0 and
          await page.locator("#feed .hljs-keyword").count()>0,"fences and highlighting, literal table source")
    check(await page.locator("#feed math").count()==2,"inline and display math typesetting")
    await picture("markdown")
    await show(CHART)
    chart=page.frame_locator("#feed iframe")
    await chart.locator("canvas").wait_for()
    check(await chart.locator("canvas").evaluate("c=>!!Chart.getChart(c) && Chart.getChart(c).data.labels.length===5"),
          "five point chart rendered")
    await picture("chart")
    await show(FLOW)
    await page.frame_locator("#feed iframe").locator("main>svg").wait_for()
    check(await page.frame_locator("#feed iframe").locator("svg .node").count()==4,"Mermaid four nodes")
    check(await page.frame_locator("#feed iframe").locator("main").evaluate(
        "m=>[...m.querySelectorAll('.node')].every(n=>n.getBoundingClientRect().top>=0 && n.getBoundingClientRect().bottom<=m.clientHeight+1)"),
        "all diagram nodes fit")
    await picture("diagram")
    await page.tap(".visual-tools button")
    await page.frame_locator("#mediaBody iframe").locator("main>svg").wait_for()
    await page.get_by_text("200%",exact=True).tap()
    check(await page.locator("#mediaBody").evaluate("e=>e.scrollWidth>e.clientWidth"),"diagram zoom")
    await shut()
    await show("### 사진\n\n![모바일 사진](sample.png)")
    await page.locator(".photo").evaluate("img=>img.decode()")
    await page.tap(".photo-button")
    check(await page.locator("#mediaBody img").count()==1,"authenticated project image and zoom")
    await shut()
    await show("### 시안\n\n[리뷰 열기](demo.html)")
    await page.tap(".open-file")
    preview=page.frame_locator("#mediaBody iframe")
    await preview.locator("#count").wait_for()
    await preview.locator("#plus").tap()
    check(await preview.locator("#count").inner_text()=="3","no HTML scripts run automatically")
    check(await preview.locator("img").evaluate("img=>img.naturalWidth===320"),"relative preview image")
    page.once("dialog",lambda d:asyncio.create_task(d.accept()))
    await page.get_by_text("동작 실행",exact=True).tap()
    await preview.locator("body[data-isolated=yes][data-blocked=yes]").wait_for()
    await preview.locator("#plus").tap()
    check(await preview.locator("#count").inner_text()=="4" and await page.title()=="Codex · 모바일",
          "interactive preview isolated from pairing and parent")
    await picture("interactive")
    f.s.messages[0]["text"] += "\n\n후속 응답"
    await f.publish()
    await page.get_by_text("후속 응답").wait_for()
    check(await preview.locator("#count").inner_text()=="4","interactive state preserved on later stream text")
    await page.select_option("#mediaTools select","820px")
    await preview.locator("#panel").evaluate("e=>e.offsetWidth")
    check(await preview.locator("#panel").evaluate("e=>getComputedStyle(e).gridTemplateColumns.split(' ').length===2"),
          "preview changes from mobile to two columns")
    await shut()
    await show("### 벡터\n\n"+'```svg\n<svg viewBox="0 0 120 60"><circle cx="30" cy="30" r="26" fill="teal"/></svg>\n```')
    await page.frame_locator("#feed iframe").locator("circle").wait_for()
    check(await page.frame_locator("#feed iframe").locator("circle").count()==1,"SVG figure rendered")
    visual="\ue200visualize\ue202"+json.dumps({"path":viz.as_posix(),"title":"시험 도구"})+"\ue201"
    await show("### 시각화\n\n"+visual)
    await page.frame_locator("#feed iframe").locator("#panel").wait_for()
    check("visualize" not in await page.inner_text("#feed"),"same thread Codex visualization reference")
    await show("### 넓은 표\n\n"+WIDE)
    check(await page.locator(".table-scroll").evaluate("e=>e.scrollWidth>e.clientWidth") and
          await page.locator("tbody td").last.inner_text()=="참조" and
          await page.locator("tbody tr").first.locator("td").last.inner_text()=="가|나",
          "wide table isolated scroll and escaped delimiter")
    await show('### 안전 확인\n\n<img src="x" onerror="document.title=1">\n\n[잘못된 링크](javascript:alert(1))')
    check(not await page.locator("#feed img,#feed script,#feed a").count(),"raw tags and unsafe link not executed")
    await show("### 원본 확인\n\n![범위 밖](../outside.png)")
    check(not await page.locator("#feed img").count(),"out-of-scope file never rendered")
    await show("### HTML 코드\n\n```html\n<button>선택</button>\n```")
    await page.frame_locator("#feed iframe").get_by_text("선택").wait_for()
    check(await page.locator("#feed button").filter(has_text="선택").count()==0,"HTML code preview isolated")
    await show("### 스트리밍\n\n"+TABLE[:65])
    f.s.messages[-1]["text"]="### 스트리밍\n\n"+TABLE
    await f.publish()
    await page.locator("#feed tbody tr").last.wait_for()
    check(await page.locator("#feed tbody tr").count()==10,"stream composed into complete table")
    await first()
    await page.tap(".table-tools button")
    f.event("question")
    await f.publish()
    await page.locator("#ask").wait_for()
    check(await page.is_hidden("#mediaView"),"question closes expanded view")
    await f.server.close()
    await page.locator("#pair").wait_for()
    check(await page.locator("#feed *").count()==0 and await page.locator("#mediaBody *").count()==0,
          "revoke clears displayed materials")


async def run(out):
    out.mkdir(exist_ok=False,parents=True)
    f=Fixture()
    log=dict(checks=[],errors=[],measurements=[],start=datetime.now().astimezone().isoformat(),
             pid=os.getpid(),origin=await f.server.start())
    try:
        with tempfile.TemporaryDirectory(prefix="codex-mobile-reader-") as tmp:
            async with async_playwright() as pw:
                browser=await pw.chromium.launch()
                log["browser"]=browser.version
                page=await browser.new_page(viewport=dict(width=369,height=800),has_touch=True,is_mobile=True)
                page.set_default_timeout(6500)
                page.on("pageerror",lambda e:log["errors"].append(str(e)[:220]))
                page.on("console",lambda e:print(e.type,e.text[:195]) if e.type=="error" else None)
                try:
                    await walk(f,page,Path(tmp),out,log)
                    assert not log["errors"],log["errors"]
                    log["status"]="PASS"
                except Exception:
                    log["status"]="FAIL"
                    await page.screenshot(path=out/"failure.png")
                    raise
                finally:
                    await browser.close()
    finally:
        await f.server.close()
        log["end"]=datetime.now().astimezone().isoformat()
        (out/"reader.json").write_text(json.dumps(log,ensure_ascii=False,indent=2),encoding="utf8")
        print(len(log["checks"]),"checks",log["errors"])


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--output",type=Path,required=True)
    asyncio.run(run(parser.parse_args().output))
