"""One operator and one explicitly selected thread. No arbitrary RPC from a browser."""
import asyncio
import base64
import io
import json
import secrets
import sys
from pathlib import Path

from PIL import Image, ImageOps
from mobile_media import Media
from project_history import folder, moved_threads
from session_models import available_models, label as model_label, saved_settings, settings

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "verification"))
from bridge import APPROVAL, QUESTION, RESOLVED, card


class Refused(Exception):
    pass


MAX_PHOTOS = 6
MAX_PHOTO_DATA = 6_000_000


def image_inputs(message):
    images = message.get("images", [])
    if message.get("image") is not None:
        if "images" in message:
            raise Refused("사진 첨부 형식이 중복됐습니다.")
        images = [message["image"]]
    if (not isinstance(images, list) or len(images) > MAX_PHOTOS
            or any(not isinstance(url, str) for url in images)
            or sum(map(len, images)) > MAX_PHOTO_DATA):
        raise Refused("사진은 최대 6장입니다. 장수나 용량을 줄여 주세요.")
    return [image_input(url) for url in images]


def image_input(value):
    if not isinstance(value, str) or len(value) > 3_000_000:
        raise Refused("사진 용량이 큽니다. 더 작은 사진을 선택하세요.")
    try:
        prefix, data = value.split(",", 1)
        fmt = {"data:image/png;base64":"PNG", "data:image/jpeg;base64":"JPEG",
               "data:image/webp;base64":"WEBP"}[prefix]
        with Image.open(io.BytesIO(base64.b64decode(data, validate=True)), formats=[fmt]) as im:
            if im.width * im.height > 12_000_000 or getattr(im, "is_animated", False):
                raise ValueError()
            im = ImageOps.exif_transpose(im)
            im.thumbnail((1920, 1920), Image.Resampling.LANCZOS)
            rgba = im.convert("RGBA")
            rgb = Image.new("RGB", rgba.size, "white")
            rgb.paste(rgba, mask=rgba.getchannel("A"))
            buf = io.BytesIO()
            rgb.save(buf, "JPEG", quality=88)
            return {"type":"image","url":"data:image/jpeg;base64," +
                    base64.b64encode(buf.getvalue()).decode("ascii")}
    except Exception:
        raise Refused("읽을 수 있는 JPG, PNG, WebP 사진 한 장을 선택하세요.") from None


class Client:
    def __init__(self, ws):
        self.ws = ws
        self.seq = 0
        self.requests = {}
        self.events = asyncio.Queue(512)
        self.reader = asyncio.create_task(self._read())

    async def _read(self):
        try:
            async for frame in self.ws:
                item = json.loads(frame)
                if "method" in item:
                    self.events.put_nowait(item)
                else:
                    f = self.requests.get(item.get("id"))
                    if f and not f.done():
                        f.set_result(item)
        except Exception:
            pass
        finally:
            for f in self.requests.values():
                if not f.done():
                    f.set_exception(ConnectionError())
            await self.ws.close()

    async def call(self, method, **fields):
        self.seq += 1
        n = self.seq
        f = asyncio.get_running_loop().create_future()
        self.requests[n] = f
        try:
            await self.ws.send(json.dumps(dict(id=n, method=method, params=fields)))
            result = await asyncio.wait_for(f, 15)
            if "error" in result:
                raise Refused("서버가 요청을 거절했습니다. PC에서 상태를 확인하세요.")
            return result["result"]
        finally:
            self.requests.pop(n, None)

    async def close(self):
        await self.ws.close()
        await self.reader


async def connect(upstream, home):
    c = Client(await upstream.open())
    try:
        init = await c.call("initialize", clientInfo={"name":"mobile_companion","version":"3.0"},
                            capabilities={"experimentalApi":True})
        if Path(init["codexHome"]).resolve() != Path(home).resolve():
            raise ConnectionError()
        await c.ws.send(json.dumps(dict(method="initialized", params={})))
        return c
    except BaseException:
        await c.close()
        raise


def public_item(item, media=None):
    kind = item.get("type")
    if kind in ("agentMessage","plan") and item.get("text"):
        return dict(who="pc",text=item["text"][-64000:])
    if kind == "userMessage":
        content = item.get("content",[])
        text = "\n".join(c.get("text", "") if c.get("type")=="text" else
                         "▧ 사진" if c.get("type") in ("image","localImage") else "" for c in content)
        pictures = [key for c in content if media and c.get("type")=="image"
                    and (key:=media.embed(c.get("url")))]
        if text:
            return dict(who="me",text=text[-5000:],**({"pictures":pictures} if pictures else {}))
    if kind=="imageGeneration" and media:
        data = item.get("result")
        if isinstance(data,str) and data:
            key = media.embed(data if data.startswith("data:") else "data:image/png;base64,"+data)
            if key:
                return dict(who="pc",text="",pictures=[key])
    if kind in ("imageView","imageGeneration"):
        path = item.get("path") or item.get("savedPath")
        if isinstance(path,str) and Path(path).suffix.lower() in (".png",".jpg",".jpeg",".gif",".webp",".svg"):
            return dict(who="pc",text="![이미지](<"+path.replace("\\","/")+">)")
    return None


def public_history(thread,media=None):
    messages = []
    for turn in thread.get("turns", [])[-30:]:
        for item in turn.get("items", []):
            message = public_item(item,media)
            if message:
                messages.append(message)
    return messages[-40:]


async def recent_turns(c, tid):
    """Bound large paginated threads. No resume, no subscription, newest page first."""
    rows, cursor = [], None
    for _ in range(3):
        page = await c.call("thread/turns/list", threadId=tid, limit=10, cursor=cursor,
                            sortDirection="desc", itemsView="full")
        rows.extend(page["data"])
        cursor = page.get("nextCursor")
        if not cursor or sum(item.get("type") in ("userMessage","agentMessage","plan")
                             for turn in rows for item in turn.get("items",[])) >= 40:
            break
    return list(reversed(rows))


class Session:
    def __init__(self, upstream, home, projects, publish, notify):
        self.upstream, self.home = upstream, home
        self.projects = projects
        self.media = Media(home)
        self.publish, self.notify = publish, notify
        self.lock = asyncio.Lock()
        self.choices, self.pending, self.answered = {}, {}, set()
        self.client = self.worker = self.thread = self.turn = None
        self.messages, self.index = [], []
        self.epoch = secrets.token_urlsafe(16)
        self.last_agent = None
        self.note = ""
        self.read_only = False
        self.moved = {}
        self.reset_model()

    def reset_model(self):
        self.config = {}
        self.routed_model = None
        self.provider = None
        self.models = {}

    def selected_settings(self):
        return self.config or next((row.get("settings", {}) for row in self.index
                                    if row["id"] == self.thread), {})

    async def refresh_setting(self):
        if not self.thread:
            return
        stored = await asyncio.to_thread(saved_settings, self.home, [self.thread])
        value = stored.get(self.thread)
        if value:
            for row in self.index:
                if row["id"] == self.thread:
                    row["settings"] = value
            if not self.config or self.config.get("source") == "record":
                self.config = value

    def state(self):
        names=[p.name or str(p) for p in self.projects]
        return dict(kind="state", projects=[v if names.count(v)==1 else str(p)
                                            for p,v in zip(self.projects,names)],
                    sessions=self.index, selected=self.thread, turn=self.turn, epoch=self.epoch,
                    messages=self.media.messages(self.messages[-40:],self.thread), note=self.note,
                    readOnly=self.read_only, photoLimit=MAX_PHOTOS,
                    settings=self.selected_settings(), routedModel=self.routed_model,
                    modelOptions=list(self.models.values()),
                    online=self.client is not None and not self.client.reader.done(),
                    request=next((v[0] for v in self.pending.values()), None))

    async def recent(self, c, path):
        page = await c.call("thread/list", cwd=str(path), limit=60, archived=False,
                            modelProviders=[], sourceKinds=["cli","vscode","appServer"],
                            useStateDbOnly=True)
        return [t for t in page["data"] if folder(t["cwd"]) == path and not t.get("archived")]

    async def catalogue(self):
        c = await connect(self.upstream, self.home)
        try:
            out, choices, history = [], {}, {}
            moved = await asyncio.to_thread(moved_threads, self.home, self.projects)

            def add(t, i):
                tid = t["id"]
                choices[tid] = i
                out.append(dict(project=i, id=tid, history=tid in history,
                                settings=settings(t, "record"),
                                title=(t.get("name") or t.get("preview") or "새 대화")[:72]))

            for i, path in enumerate(self.projects):
                for t in await self.recent(c, path):
                    add(t, i)
                for tid, (before, after) in moved.items():
                    if after != path or tid in choices:
                        continue
                    try:
                        t = (await c.call("thread/read", threadId=tid, includeTurns=False))["thread"]
                    except Refused:
                        continue
                    if t["id"] == tid and folder(t["cwd"]) == before and not t.get("archived"):
                        history[tid] = (before, after)
                        add(t, i)
            records = await asyncio.to_thread(saved_settings, self.home, choices)
            for row in out:
                if records.get(row["id"]):
                    row["settings"] = records[row["id"]]
            self.index, self.choices, self.moved = out, choices, history
            if self.config.get("source") == "record":
                self.config = records.get(self.thread, {})
        finally:
            await c.close()

    async def leave(self):
        worker, client = self.worker, self.client
        # Detach first. An event can race cancellation of wait_for(queue.get())
        # while leave holds the action lock. Close the reader before joining.
        self.worker = self.client = self.thread = self.turn = self.last_agent = None
        self.messages.clear()
        self.media.clear()
        self.read_only = False
        self.reset_model()
        self.pending.clear()
        self.answered.clear()
        self.epoch = secrets.token_urlsafe(16)
        self.note = ""
        if worker:
            worker.cancel()
        try:
            if client:
                await client.close()
        finally:
            if worker:
                await asyncio.gather(worker, return_exceptions=True)

    async def choose(self, tid, project):
        if type(project) is not int or not 0 <= project < len(self.projects):
            raise Refused("PC에서 허용한 프로젝트를 선택하세요.")
        if tid is not None and (not isinstance(tid,str) or self.choices.get(tid) != project):
            raise Refused("세션 목록을 새로고침하세요.")
        if self.pending:
            raise Refused("대기 중인 요청을 PC 또는 이 화면에서 먼저 처리하세요.")
        path = self.projects[project]
        if not path.is_dir() or path.resolve() != path:
            raise Refused("프로젝트 폴더가 변경됐습니다.")
        c = await connect(self.upstream, self.home)
        try:
            if tid is None:
                await self.leave()
                opened = await c.call("thread/start", cwd=str(path))
                t = opened["thread"]
                self.choices[t["id"]] = project
                self.index.insert(0, dict(id=t["id"], title="새 대화", project=project))
            elif tid in self.moved:
                allowed = await asyncio.to_thread(moved_threads, self.home, self.projects)
                before, after = self.moved[tid]
                if allowed.get(tid) != (before, path) or after != path:
                    raise Refused("프로젝트 연결이 바뀌었습니다. 목록을 새로고침하세요.")
                t = (await c.call("thread/read", threadId=tid, includeTurns=False))["thread"]
                if t["id"] != tid or folder(t["cwd"]) != before or t.get("archived"):
                    raise Refused("이전 대화의 소속이 변경됐습니다.")
                t["turns"] = await recent_turns(c, tid)
                await self.leave()
                self.read_only, self.thread = True, tid
                self.note = "이전 작업 폴더 없음"
                self.messages = public_history(t, self.media)
                await c.close()
                return
            else:
                check = (await c.call("thread/read", threadId=tid))["thread"]
                if folder(check["cwd"]) != path or check["id"] != tid or check.get("archived"):
                    raise Refused("프로젝트가 변경됐습니다.")
                if not any(row["id"] == tid for row in await self.recent(c, path)):
                    raise Refused("세션 목록을 새로고침하세요.")
                await self.leave()
                opened = await c.call("thread/resume", threadId=tid)
                t = opened["thread"]
            if folder(t["cwd"]) != path or (tid and t["id"] != tid):
                raise Refused("대상 확인에 실패했습니다.")
            if tid and not t.get("turns"):
                t["turns"] = await recent_turns(c, tid)
            active = [x["id"] for x in t.get("turns",[]) if x["status"] == "inProgress"]
            self.thread, self.turn = t["id"], active[-1] if active else None
            self.config = settings(opened) or settings(t, "record")
            self.provider = model_label(opened.get("modelProvider")) or model_label(t.get("modelProvider"))
            if not self.config:
                await self.refresh_setting()
            self.media.project = path
            self.messages = public_history(t,self.media)
            self.client = c
            self.worker = asyncio.create_task(self._events(c))
        except BaseException:
            await c.close()
            raise

    async def _events(self, c):
        try:
            while self.client is c and not c.reader.done():
                try:
                    event = await asyncio.wait_for(c.events.get(), 1)
                except asyncio.TimeoutError:
                    continue
                if self.client is not c:
                    return
                async with self.lock:
                    if self.client is c and self.handle(event):
                        if event["method"] in ("turn/started", "turn/completed"):
                            await self.refresh_setting()
                        await self.publish(self.state())
        except asyncio.CancelledError:
            raise
        except Exception:
            await c.close()
        if self.client is c:
            self.pending.clear()
            self.note = "서버 연결 끊김 · 대화를 다시 선택하세요."
            await self.publish(self.state())

    def handle(self, event):
        method, p = event["method"], event.get("params") or {}
        if p.get("threadId") != self.thread:
            return False
        if method == "turn/started":
            self.models.clear()
            if self.turn != p["turn"]["id"]:
                self.pending.clear()
                self.turn = p["turn"]["id"]
                self.last_agent = None
                self.routed_model = None
                self.config = {}
            self.config = settings(p["turn"]) or self.config
            return True
        if method == "model/rerouted" and self.turn and p.get("turnId") == self.turn:
            self.routed_model = model_label(p.get("toModel"))
            return True
        if method == RESOLVED:
            return self.pending.pop(p["requestId"],None) is not None
        if not self.turn:
            return False
        if method == "turn/completed" and self.turn == p["turn"]["id"]:
            self.turn = self.last_agent = None
            self.routed_model = None
            self.pending.clear()
            self.note = "완료" if p["turn"]["status"] == "completed" else "작업 종료 · PC에서 확인하세요."
            self.notify("done")
            return True
        if p.get("turnId") != self.turn:
            return False
        if method == "item/agentMessage/delta":
            if self.last_agent != p.get("itemId") or not self.messages:
                self.last_agent = p.get("itemId")
                self.messages.append(dict(who="pc", text=""))
            self.messages[-1]["text"] = (self.messages[-1]["text"] + p["delta"])[-64000:]
            self.messages = self.messages[-40:]
            return True
        if method=="item/completed":
            item = p.get("item") or {}
            if item.get("type")=="userMessage":
                return False
            message = public_item(item,self.media)
            if not message:
                return False
            if (item.get("type")=="agentMessage" and item.get("id") and
                    item["id"]==self.last_agent and self.messages):
                self.messages[-1] = message
            else:
                self.messages.append(message)
            self.last_agent = None
            self.messages = self.messages[-40:]
            return True
        if "id" in event and method in (QUESTION, APPROVAL):
            rid = event["id"]
            data = card(method,p)
            if not data or (method==APPROVAL and not data[2]):
                self.note = "이 요청은 PC에서 확인하세요."
                self.notify("pc")
                return True
            if rid in self.pending or rid in self.answered:
                return False
            label, detail, options, replies = data
            show = dict(label=label, detail=detail, options=options,
                        nonce=secrets.token_urlsafe(20), approval=method==APPROVAL)
            self.pending[rid] = (show, replies)
            self.notify("approve" if method==APPROVAL else "ask")
            return True
        return False

    async def action(self, m):
        async with self.lock:
            op = m.get("op")
            if op == "list":
                await self.catalogue()
                return
            if m.get("epoch") != self.epoch:
                raise Refused("이전 화면의 요청입니다.")
            if op in ("open","new"):
                if op == "open" and not m.get("id"):
                    raise Refused("세션을 선택하세요.")
                await self.choose(m.get("id") if op=="open" else None, m.get("project"))
                return
            if self.read_only:
                raise Refused("이전 폴더의 대화는 읽기 전용입니다.")
            c = self.client
            if not c or c.reader.done() or m.get("turn") != self.turn or m.get("thread") != self.thread:
                raise Refused("작업이 변경됐습니다. 현재 대화를 다시 확인하세요.")
            if op == "models":
                if self.turn or self.pending:
                    raise Refused("작업이 끝난 뒤 모델을 선택하세요.")
                self.models = await available_models(c, self.provider)
                if not self.models:
                    raise Refused("서버에서 선택 가능한 모델을 확인하지 못했습니다.")
                return
            if op == "answer" and self.turn and self.pending:
                rid = next(iter(self.pending))
                public, replies = self.pending[rid]
                i = m.get("index")
                if (m.get("nonce") != public["nonce"] or type(i) is not int
                        or not 0 <= i < len(replies)):
                    raise Refused("이미 처리됐거나 만료된 요청입니다.")
                del self.pending[rid]
                self.answered.add(rid)
                await c.ws.send(json.dumps(dict(id=rid,result=replies[i])))
                self.note = "응답 전송"
                return
            if op != "send" or self.pending:
                raise Refused("현재 허용되지 않는 작업입니다.")
            override = {}
            if "selection" in m:
                choice = m["selection"]
                if self.turn or not isinstance(choice, dict) or set(choice) != {"model","effort"}:
                    raise Refused("작업이 없는 세션에서 모델과 추론 강도를 선택하세요.")
                model, effort = model_label(choice["model"]), model_label(choice["effort"])
                option = self.models.get(model)
                if not option or effort not in option["efforts"]:
                    raise Refused("선택할 수 있는 모델과 추론 강도를 다시 확인하세요.")
                if not option["images"] and (m.get("images") or m.get("image")):
                    raise Refused("선택한 모델은 사진 첨부를 지원하지 않습니다.")
                override = dict(model=model, effort=effort)
            text = m.get("text","")
            if not isinstance(text,str) or len(text)>8000:
                raise Refused("입력은 8,000자까지 가능합니다.")
            parts = [dict(type="text",text=text)] if text.strip() else []
            images = await asyncio.to_thread(image_inputs, m)
            parts.extend(images)
            if not parts:
                raise Refused("메시지나 사진을 추가하세요.")
            args = dict(threadId=self.thread, input=parts)
            if self.turn:
                result = await c.call("turn/steer", **args, expectedTurnId=self.turn)
                if result.get("turnId") != self.turn:
                    raise Refused("작업이 바뀌었습니다. PC에서 확인하세요.")
                self.note = "추가 지시 접수"
            else:
                started = (await c.call("turn/start", **args, **override))["turn"]
                self.turn = started["id"]
                self.config = settings(started) or settings(override) or self.config
                self.models.clear()
                self.note = "새 작업 시작"
            pictures = [key for image in images if (key := self.media.embed(image["url"]))]
            self.messages.append(dict(who="me", text=(f"▧ 사진 {len(images)}장\n" if images else "")+text,
                                      **({"pictures":pictures} if pictures else {})))
            self.last_agent = None
