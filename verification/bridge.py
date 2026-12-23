"""One active turn. The browser has no raw RPC, filesystem or account access."""
import asyncio
import secrets


QUESTION = "item/tool/requestUserInput"
APPROVAL = "item/commandExecution/requestApproval"
RESOLVED = "serverRequest/resolved"


def card(method, p):
    """Return display data and a closed set of responses, or no supported action."""
    if method == QUESTION and len(p.get("questions", [])) == 1:
        question = p["questions"][0]
        if question.get("isSecret") or not question.get("options"):
            return None
        options = [o["label"] for o in question["options"]]
        replies = [{"answers": {question["id"]: {"answers": [label]}}} for label in options]
        return "질문", question["question"], options, replies
    if method == APPROVAL and p.get("kind") == "command" and p.get("command"):
        choices = p.get("availableDecisions") or []
        names = {"accept": "한 번 허용", "decline": "거절", "cancel": "취소"}
        allowed = [k for k in names if k in choices]
        if allowed:
            return ("명령 실행 승인", p["command"] + "\n" + (p.get("reason") or ""),
                    [names[k] for k in allowed], [{"decision": k} for k in allowed])
    return None


class SingleTurn:
    def __init__(self, client, thread, turn):
        self.client = client
        self.thread = thread
        self.turn = turn
        self.pending = {}
        self.submitted = set()
        self.rejected = 0
        self.steer_receipt = None
        self.closed = False
        self.view = dict(text="", turn=turn, active=True, status="작업 중")
        self.publish = None
        self.lock = asyncio.Lock()

    def handle_event(self, event):
        method, p = event["method"], event["params"]
        if self.closed or p.get("threadId") != self.thread:
            return False
        if method == RESOLVED:
            return self.pending.pop(p["requestId"], None) is not None
        if method == "turn/completed" and p["turn"]["id"] == self.turn:
            self.pending.clear()
            self.closed = True
            self.view.update(active=False, status="종료 · "+p["turn"]["status"])
            return True
        if p.get("turnId") != self.turn:
            return False
        if method == "item/agentMessage/delta":
            self.view["text"] = (self.view["text"]+p["delta"])[-4000:]
            return True
        if "id" in event:
            supported = card(method, p)
            if not supported:
                self.view.update(error="이 요청은 PC에서 확인하세요.")
                return True
            label, detail, options, replies = supported
            public = dict(label=label, detail=detail, options=options,
                          nonce=secrets.token_urlsafe(18))
            if event["id"] not in self.submitted:
                self.pending.setdefault(event["id"], (public, replies))
                return True
        return False

    async def refresh(self):
        request = next(iter(self.pending.values()), None)
        await self.publish(dict(self.view, request=request[0] if request else None))

    async def relay(self, publish):
        self.publish = publish
        i = 0
        await self.refresh()
        while not self.closed:
            self.client.changed.clear()
            async with self.lock:
                while i < len(self.client.events):
                    event = self.client.events[i]
                    i += 1
                    if self.handle_event(event):
                        await self.refresh()
            if self.client.reader.done():
                self.closed = True
                self.pending.clear()
                self.view.update(active=False, status="연결 끊김")
                await self.refresh()
            if not self.closed:
                await self.client.changed.wait()

    async def input(self, cmd):
        async with self.lock:
            accepted = False
            try:
                if not self.closed and not self.client.reader.done():
                    accepted = await self._input(cmd)
            except (RuntimeError, ConnectionError, asyncio.TimeoutError):
                self.closed = True
                self.pending.clear()
                self.view.update(active=False, status="응답 미확인 · PC에서 확인하세요.")
            if accepted:
                self.view.pop("error", None)
            else:
                self.rejected += 1
                self.view["error"] = "만료되었거나 허용되지 않은 요청입니다."
            await self.refresh()

    async def _input(self, cmd):
        if cmd.get("op") == "steer" and cmd.get("turn") == self.turn:
            text = cmd.get("text")
            if not isinstance(text, str) or not 0 < len(text.strip()) <= 2000:
                return False
            ack = await self.client.call("turn/steer", threadId=self.thread,
                                         expectedTurnId=self.turn, input=[dict(type="text", text=text)])
            if ack["turnId"] != self.turn:
                raise RuntimeError("different turn")
            self.steer_receipt = ack["turnId"]
            self.view.update(status="작업 중 · 추가 지시 접수")
            return True
        if cmd.get("op") == "answer" and self.pending:
            rid = next(iter(self.pending))
            public, replies = self.pending[rid]
            index = cmd.get("index")
            if (cmd.get("nonce") != public["nonce"] or type(index) is not int
                    or not 0 <= index < len(replies)):
                return False
            # Invalidate before any network await. Never replay an uncertain decision.
            del self.pending[rid]
            self.submitted.add(rid)
            await self.client.respond(rid, replies[index])
            return True
        return False
