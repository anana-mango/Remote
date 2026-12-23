"""Phone regression on the product HTTP/WS, session and web UI. Synthetic PC, no upstream."""
import argparse
import asyncio
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from mobile_trial import Mobile, async_playwright, sample, APPROVAL, QUESTION
from companion import Refused

COMMAND = "Write-Output 'PHONE_UI_OK'"
DRAFT = "첨부한 화면에서 입력창과 승인 버튼을 확인해 주세요."
PROJECT = "모바일 클라이언트 디자인 검토 · 연결과 알림 기능 개선"


class LocalPC:
    """Simulate Codex replies in memory only. Never start a CLI or interpret a command."""
    def __init__(self):
        self.reader = SimpleNamespace(done=lambda:False)
        self.ws = self
        self.calls, self.answers = [], []

    async def call(self, method, **fields):
        self.calls.append((method,fields))
        return {"turnId":"work","turn":{"id":"work"}}

    async def send(self, raw):
        self.answers.append(json.loads(raw))

    async def close(self):
        pass


class Fixture:
    def __init__(self):
        self.server = Mobile(None,Path.cwd(),[Path(PROJECT+" A"),Path(PROJECT+" B")])
        self.pc = LocalPC()
        self.s = s = self.server.session
        s.client, s.thread, s.turn = self.pc, "sample-01", "work"
        s.index = [dict(id=f"sample-0{i+1}", project=i//2,
                        title="휴대폰 화면 · 승인과 입력창 개선 "+suffix)
                   for i,suffix in enumerate(["검토","재검증","검토","재검증"])]
        s.messages = [dict(who=who,text=message) for _ in range(3) for who,message in [
            ("me","프로젝트별로 최근 작업을 찾아볼 수 있게 해 주세요."),
            ("pc","전체 목록에서 프로젝트별로 열린 세션을 볼 수 있어요. 같은 이름은 아래 번호로 구분할 수 있습니다."),
            ("me","화면을 돌려도 사진과 작성 중인 글이 남아 있으면 좋겠어요."),
            ("pc","가로 화면과 좁은 화면에서 입력창을 확인하고 있습니다. 결과를 정리해 드릴게요.")]]
        self.freeze = False
        self.original = s.action
        s.action = self.action
        def no_push(_):
            raise Refused("화면 시험에서 푸시는 사용하지 않습니다.")
        self.server.push.register = no_push

    async def action(self, m):
        op = m.get("op")
        if op == "list":
            return
        if op in ("open","new"):
            await self.s.leave()
            self.s.client = self.pc
            if op == "new":
                self.s.index.insert(0,dict(id="test-new",project=m["project"],title="새 대화"))
            self.s.thread = m["id"] if op == "open" else "test-new"
            return
        await self.original(m)
        if self.freeze:
            await self.server.socket.close(4010)
            return
        if op == "send":
            self.event("question")
        elif op == "answer":
            if self.pc.answers[-1]["id"] == "question":
                if "approval" not in self.s.answered:
                    self.event("approval")
            else:
                self.s.handle(dict(method="turn/completed",params=dict(threadId=self.s.thread,
                              turn=dict(id=self.s.turn,status="completed"))))

    def event(self, kind, command=COMMAND):
        p = dict(threadId=self.s.thread,turnId=self.s.turn)
        if kind == "approval":
            p.update(kind="command",command=command,availableDecisions=["accept","decline","cancel"],
                     reason="화면 검증용 예시입니다. 실제 PC 명령은 실행되지 않습니다.")
            method = APPROVAL
        else:
            p.update(questions=[dict(id="q",question="어느 화면을 먼저 살펴볼까요?",
                                     options=[dict(label="휴대폰"),dict(label="태블릿")])])
            method = QUESTION
        assert self.s.handle(dict(id=kind,method=method,params=p))

    async def publish(self):
        await self.server.publish(self.s.state())


async def preview():
    f = Fixture()
    # A disposable, synthetic dataset only. Never use a real pairing code in the demo.
    f.server.code = "202612222311"
    print(await f.server.start(),flush=True)
    try:
        await asyncio.wait_for(f.server.listener.wait_closed(),timeout=300)
    except asyncio.TimeoutError:
        pass
    finally:
        await f.server.close()


SIZES = [(390,844),(320,640),(375,667),(376,667),(689,740),(690,740),
         (820,844),(844,390),(390,470),(320,320),(390,560),(390,561),
         (360,780),(430,932),(768,1024),(1024,768),(1280,800),(390,844)]
MEASURE = """() => {
    const box = e => e.getBoundingClientRect();
    const toast = box(document.querySelector('#toast'));
    const seen = el => el.getClientRects().length > 0;
    const elements = [...document.querySelectorAll('#send,#text,#attach,#remove,#choices button')].filter(seen);
    const buttons = [...document.querySelectorAll('button,select')].filter(seen);
    const desk = document.querySelector('#desk');
    return {
      width:innerWidth,height:innerHeight,focus:document.activeElement.id,
      overflow:Math.max(document.documentElement.scrollWidth-innerWidth,desk.scrollWidth-desk.clientWidth),
      vertical:desk.scrollHeight-desk.clientHeight,
      minTouch:Math.min(...buttons.map(e=>box(e).height)),
      feed:box(document.querySelector('#feed')).height,
      actions:elements.map(el=>{
        const b = box(el);
        const dx = Math.max(0, Math.min(b.right,toast.right)-Math.max(b.left,toast.left));
        const dy = Math.max(0, Math.min(b.bottom,toast.bottom)-Math.max(b.top,toast.top));
        return {id:el.id||el.textContent,overlap:dx*dy/(b.width*b.height),
                visible:b.top>=0 && b.bottom<=innerHeight+.5 && b.left>=0 && b.right<=innerWidth+.5,
                hit:el.contains(document.elementFromPoint(b.x+b.width/2,b.y+b.height/2))};
      })
    };
}"""


async def check_layout(page, out, log, mode):
    for i,(w,h) in enumerate(SIZES):
        await page.set_viewport_size({"width":w,"height":h})
        await page.evaluate("new Promise(ok=>requestAnimationFrame(()=>requestAnimationFrame(()=>ok(true))))")
        data = await page.evaluate(MEASURE)
        data["mode"] = mode
        log["layouts"].append(data)
        if i in (0,1,6,7,8,9,16):
            await page.screenshot(path=out/f"{mode}-{w}x{h}.png")
        if mode == "draft":
            assert await page.input_value("#text")==DRAFT and await page.is_visible("#thumb")
            assert [a["id"] for a in data["actions"]]==["remove","attach","text","send"]
        else:
            assert await page.is_visible("#ask") and await page.is_visible("#toast")
            assert [a["id"] for a in data["actions"]]==["한 번 허용","거절","취소"]
        if (data["overflow"] or data["vertical"] or data["minTouch"]<44 or
            any(not a["visible"] or not a["hit"] or a["overlap"] for a in data["actions"])):
            print("LAYOUT",data,flush=True)
            log["errors"].append(f"{mode}-{w}x{h}")


async def walkthrough(page, f, out, log):
    def check(ok, label):
        assert ok, label
        log["checks"].append(label)
    async def visible(css):
        await page.locator(css).wait_for(state="visible")
    async def notice(message):
        await page.locator("#toast").filter(has_text=message).wait_for()
    async def idle():
        await page.locator("#progress").filter(has_text="대기 중").wait_for()
    async def click(name):
        await page.get_by_role("button",name=name,exact=True).tap()
    approvals = []
    async def choice(dialog):
        approvals.append(dialog.message)
        if len(approvals)==1:
            await dialog.dismiss()
        else:
            await dialog.accept()
    page.on("dialog",choice)
    await page.goto(f.server.origin)
    await page.screenshot(path=out/"pair.png")
    await page.fill("#code","123")
    await page.tap("#join")
    await notice("숫자 12자리")
    check(f.server.failures==0,"short code blocked before authentication")
    await page.fill("#code",f.server.code)
    await page.tap("#join")
    await visible("#text")
    await page.tap("#browse")
    check(await page.locator("#entries h3").all_text_contents()==[PROJECT+" A · 2개",PROJECT+" B · 2개"]
          and await page.locator("#entries small").count()==4,"two full project names, counts and four session identifiers")
    await page.screenshot(path=out/"catalog.png")
    await page.tap("#closeCatalog")
    await page.fill("#text",DRAFT)
    await page.dispatch_event("#text","compositionstart")
    check(await page.is_disabled("#send"),"IME composition blocks incomplete message")
    await page.dispatch_event("#text","compositionend")
    await page.locator("#feed").evaluate("el=>el.scrollTop=0")
    await visible("#latest")
    f.s.messages[-1]["text"] += " 새 응답이 도착했습니다."
    await f.publish()
    await page.get_by_text("새 응답이 도착했습니다.",exact=False).wait_for(state="attached")
    check(await page.locator("#feed").evaluate("el=>el.scrollTop===0"),"reading position kept while new text streams")
    await page.tap("#latest")
    check(await page.is_hidden("#latest"),"jump to latest response")
    await page.tap("#toggleTools")
    await page.select_option("#project","1")
    check(await page.is_disabled("#send"),"cross-project send blocked")
    await page.select_option("#project","0")
    await page.select_option("#session","sample-02")
    check(await page.is_disabled("#send"),"cross-session send blocked")
    await page.select_option("#session","sample-01")
    await page.set_input_files("#file",sample())
    await visible("#thumb")
    await page.focus("#text")
    await check_layout(page,out,log,"draft")
    check(all(x["focus"]=="text" for x in log["layouts"]),"typing focus survives viewport changes")
    await page.reload()
    await visible("#thumb")
    await notice("초안을 복구")
    check(await page.input_value("#text")==DRAFT and await page.is_enabled("#send"),"text and image restored on reload")
    await page.select_option("#project","1")
    f.event("approval")
    await f.publish()
    await notice("명령 승인 요청")
    check(await page.input_value("#session")=="sample-01" and await page.is_disabled("#project") and
          await page.is_hidden("#composer"),"incoming request restores and locks the correct target")
    await page.tap("#browse")
    check(PROJECT+" A" in await page.inner_text("#entries") and PROJECT+" B" not in await page.inner_text("#entries")
          and not await page.locator("#entries button").count(),"approval identity panel read only and correct")
    await page.tap("#closeCatalog")
    await check_layout(page,out,log,"approval")
    await click("한 번 허용")
    check(COMMAND in approvals[0] and PROJECT+" A" in approvals[0] and not f.pc.answers,
          "confirmation includes target and command, dismissed without response")
    await page.reload()
    await visible("#ask")
    check(await page.is_visible("#ask") and await page.is_hidden("#composer"),"pending approval survives reload")
    await click("한 번 허용")
    await idle()
    check(f.pc.answers==[dict(id="approval",result=dict(decision="accept"))],"exactly one approval delivered to simulated PC")
    check(await page.input_value("#text")==DRAFT and await page.is_visible("#thumb"),"answer kept the unsent draft")
    await page.tap("#send")
    await notice("질문에 답변")
    check(f.pc.calls[-1][0]=="turn/start" and f.pc.calls[-1][1]["input"][1]["url"].startswith("data:image/jpeg"),
          "message and re-encoded photo sent to simulated PC")
    check(await page.evaluate("!sessionStorage.getItem('codex.mobile.draft') && !sessionStorage.getItem('codex.mobile.draft.image')"),
          "draft and image cleared on send receipt")
    await page.screenshot(path=out/"question.png")
    await click("휴대폰")
    await visible("#composer")
    check(f.pc.answers[-1]["result"]["answers"]["q"]["answers"]==["휴대폰"],"question answered")
    await page.fill("#text","작업 중 추가 지시")
    f.freeze = True
    await page.tap("#send")
    await notice("전송 결과")
    f.freeze = False
    await page.locator("#send:enabled").wait_for()
    check(f.pc.calls[-1][0]=="turn/steer" and len(f.pc.calls)==2,"connection restored without replay")
    await page.reload()
    await visible("#text")
    await notice("불확실")
    check(len(f.pc.calls)==2 and await page.input_value("#text")=="작업 중 추가 지시","uncertain send marked after reload")
    await page.fill("#text","")
    await page.tap("#new")
    await page.locator("#progress").filter(has_text="새 대화").wait_for()
    check(await page.is_hidden("#toast") and not await page.input_value("#text"),"new session excludes prior alerts and drafts")
    await page.fill("#text","다른 선택으로 넘어가면 사라지는 임시 글")
    await page.set_input_files("#file",sample())
    await visible("#thumb")
    await page.tap("#browse")
    await page.locator("#entries section").last.locator("button").first.tap()
    await page.locator("#progress").filter(has_text="휴대폰 화면").wait_for()
    check(await page.input_value("#project")=="1" and not await page.input_value("#text") and
          await page.is_hidden("#preview"),"catalog changes target and clears prior text and photo")
    await page.fill("#text","세션 키 변경 시험")
    f.s.epoch = "new-session-epoch"
    await page.reload()
    await visible("#text")
    check(not await page.input_value("#text"),"same thread but changed epoch rejects old draft")
    await page.fill("#text","만료된 초안")
    await page.evaluate("""() => {
      const key='codex.mobile.draft', data=JSON.parse(sessionStorage.getItem(key));
      data.until=0;sessionStorage.setItem(key,JSON.stringify(data));
    }""")
    await page.reload()
    await visible("#text")
    check(not await page.input_value("#text"),"expired draft not restored")
    await page.fill("#text","아주 긴 문장과 여러 줄 입력입니다.\n"*200)
    await page.set_input_files("#file",sample())
    await visible("#thumb")
    await page.set_viewport_size({"width":320,"height":320})
    await page.wait_for_function("document.body.classList.contains('compact')")
    q = await page.evaluate(MEASURE)
    check(q["overflow"]==q["vertical"]==0 and all(a["visible"] and a["hit"] for a in q["actions"]),
          "multiline input and photo at 320x320")
    f.s.turn = "long-command"
    f.event("approval",COMMAND+"\n"+"x"*4500)
    await f.publish()
    await notice("명령 승인 요청")
    await page.screenshot(path=out/"long-command.png")
    q = await page.evaluate(MEASURE)
    check(q["overflow"]==q["vertical"]==0 and len(q["actions"])==3 and
          all(a["visible"] and a["hit"] and not a["overlap"] for a in q["actions"]) and
          await page.locator("#detail").evaluate("e=>e.scrollHeight>e.clientHeight && e.scrollWidth===e.clientWidth"),
          "long command scrolls while choices remain reachable")
    await click("거절")
    await idle()
    check(f.pc.answers[-1]["result"]["decision"]=="decline","decline sent without command execution")
    f.s.turn = "long-question"
    options = [dict(label=f"{i+1}. 결과를 다시 검토한 뒤 보고서에 반영해 주세요.") for i in range(8)]
    assert f.s.handle(dict(id="many",method=QUESTION,params=dict(threadId=f.s.thread,turnId=f.s.turn,
        questions=[dict(id="many",question="어떤 방법을 사용할까요? "*30,options=options)])))
    await f.publish()
    await notice("질문에 답변")
    check(await page.locator("#choices").evaluate("e=>e.scrollHeight>e.clientHeight && e.scrollWidth===e.clientWidth")
          and await page.locator("#desk").evaluate("e=>e.scrollWidth===e.clientWidth && e.scrollHeight===e.clientHeight"),
          "long question options scroll inside the card")
    check(await page.locator("#choices button").evaluate_all(
          "els=>els.length===8 && els.every(el=>el.scrollHeight<=el.clientHeight && el.scrollWidth<=el.clientWidth)"),
          "each long option exposes all lines without text clipping")
    await page.screenshot(path=out/"long-question.png")
    await page.locator("#choices button").last.tap()
    await idle()
    check(f.pc.answers[-1]["result"]["answers"]["many"]["answers"]==[options[-1]["label"]],
          "last of eight wrapped options submitted")
    await page.tap("#remove")
    check(await page.evaluate("!sessionStorage.getItem('codex.mobile.draft.image')"),
          "explicit photo removal erases tab copy")
    await page.fill("#text","연결 해제 시험")
    await page.set_input_files("#file",sample())
    await visible("#thumb")
    await f.server.close()
    await visible("#pair")
    check(await page.evaluate("""() => !localStorage.getItem("access") && !sessionStorage.getItem("codex.mobile.draft")
          && !sessionStorage.getItem("codex.mobile.draft.image")
          && !document.querySelector("#feed").textContent && !document.querySelector("#entries").textContent
          && !document.querySelector("#text").value && !document.querySelector("#preview img[src]")"""),
          "PC revoke clears all local UI data")


async def run(out):
    out.mkdir(parents=True,exist_ok=False)
    f = Fixture()
    log = dict(source="Real web UI + Mobile + Session, in-memory PC, isolated Chromium",checks=[],layouts=[],errors=[],
               pid=os.getpid(),started=datetime.now().astimezone().isoformat(),command=sys.argv)
    log["origin"] = await f.server.start()
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch()
            log["browser"] = browser.version
            page = await browser.new_page(viewport={"width":390,"height":844},has_touch=True,is_mobile=True)
            page.set_default_timeout(4800)
            page.on("pageerror",lambda e:log["errors"].append(str(e)))
            try:
                await walkthrough(page,f,out,log)
                assert not log["errors"],log["errors"]
                log["status"] = "PASS"
            except Exception:
                log["status"] = "FAIL"
                await page.screenshot(path=out/"failure.png")
                raise
            finally:
                await browser.close()
    finally:
        await f.server.close()
        log["closed"] = datetime.now().astimezone().isoformat()
        (out/"measurements.json").write_text(json.dumps(log,ensure_ascii=False,indent=2),encoding="utf8")
        print(len(log["checks"]),"checks",len(log["layouts"]),"layouts",log["errors"])


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview",action="store_true")
    mode.add_argument("--output",type=Path)
    args = parser.parse_args()
    asyncio.run(preview() if args.preview else run(args.output))
