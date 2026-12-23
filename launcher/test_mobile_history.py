"""Regression cases using no live sessions and no outbound connection."""
import base64
import io
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from PIL import Image

from companion import Refused, Session, image_inputs
from project_history import moved_threads


def picture(index):
    buf = io.BytesIO()
    Image.new("RGB", (90 + index, 65), (index * 30, 30, 70)).save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


class Attachments(IsolatedAsyncioTestCase):
    def test_invalid_or_ambiguous(self):
        for m in ({"images": "url"}, {"images": [None]}, {"images": [picture(1)] * 7},
                  {"images": [], "image": picture(1)}, {"images": ["x"*1_000_001]*6}):
            with self.subTest(keys=list(m)), self.assertRaises(Refused):
                image_inputs(m)
        self.assertEqual(len(image_inputs({"image":picture(0)})),1)

    async def test_batch_atomic_and_ordered(self):
        session = Session(None,None,[],None,None)
        session.thread = "a"
        client = SimpleNamespace(reader=SimpleNamespace(done=lambda:False),call=AsyncMock())
        session.client = client
        packet = dict(op="send",epoch=session.epoch,thread="a",turn=None,text="사진 확인")
        with self.assertRaises(Refused):
            await session.action(dict(packet, images=[picture(1),"not-an-image"]))
        client.call.assert_not_called()
        self.assertEqual(session.messages, [])
        client.call.return_value = {"turn":{"id":"turn"}}
        await session.action(dict(packet, images=[picture(i) for i in range(6)]))
        args, values = client.call.call_args
        self.assertEqual(args,("turn/start",))
        self.assertEqual([x["type"] for x in values["input"]],["text"]+["image"]*6)
        self.assertEqual(len(session.state()["messages"][-1]["assets"]),6)
        client.call.return_value = {"turnId":"turn"}
        await session.action(dict(packet, text="",turn="turn",images=[picture(3),picture(2)]))
        args, values = client.call.call_args
        self.assertEqual(args,("turn/steer",))
        self.assertEqual(values["expectedTurnId"],"turn")
        self.assertEqual([Image.open(io.BytesIO(base64.b64decode(x["url"].split(",")[1]))).width
                          for x in values["input"]],[93,92])


class Moved(IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.old, self.path = self.root/"former", self.root/"current"
        self.path.mkdir()
        self.state = self.root/".codex-global-state.json"
        self.mapping = {"local-projects":{"p":{"rootPaths":[str(self.old)]}},
            "thread-project-assignments":{k:{"projectKind":"local","projectId":"p"}
                for k in ["one","two","remote","archived","other","child","wrong"]},
            "thread-project-membership-host-ids":{"remote":"elsewhere"},
            "app-server-project-id-by-legacy-project-id-by-host":{"local:"+str(self.root):{"p":"new"}}}
        self.state.write_text(json.dumps(self.mapping))
        db = sqlite3.connect(self.root/"state_5.sqlite")
        db.execute("CREATE TABLE project_roots (project_id, path)")
        db.execute("INSERT INTO project_roots VALUES ('new',?)",(str(self.path),))
        db.execute("CREATE TABLE threads (id,cwd,archived,source,thread_source,attached_thread_parent_id,project_id)")
        for tid in [*self.mapping["thread-project-assignments"],"unassigned"]:
            cwd = self.root/"unrelated" if tid=="other" else self.old
            db.execute("INSERT INTO threads VALUES (?,?,?,'vscode','user',?,?)",
                (tid,str(cwd),tid=="archived","one" if tid=="child" else None,"x" if tid=="wrong" else None))
        db.commit()
        db.close()

    def test_only_exact_migrations(self):
        self.assertEqual(set(moved_threads(self.root,[self.path])),{"one","two"})
        self.assertEqual(moved_threads(self.root,[self.root]),{})
        self.old.mkdir()
        self.assertEqual(moved_threads(self.root,[self.path]),{})
        self.state.write_text("invalid")
        self.assertEqual(moved_threads(self.root,[self.path]),{})

    async def test_read_without_resume(self):
        async def rpc(method, **params):
            if method=="thread/list":
                self.assertEqual(params["cwd"],str(self.path))
                return {"data":[dict(id="current",cwd=str(self.path),status={"type":"notLoaded"}),
                                dict(id="other",cwd=str(self.root)),dict(id="hidden",cwd=str(self.path),archived=True)]}
            if method=="thread/turns/list":
                self.assertEqual(params["itemsView"],"full")
                first = not params["cursor"]
                return dict(data=[{"items":[dict(type="agentMessage",text="new" if first else "old")]}],
                            nextCursor="more" if first else None)
            self.assertEqual(method,"thread/read")
            self.assertFalse(params["includeTurns"])
            return {"thread":dict(id=params["threadId"],cwd=str(self.old))}
        client = SimpleNamespace(call=AsyncMock(side_effect=rpc),close=AsyncMock())
        session = Session(None,self.root,[self.path],None,None)
        with patch("companion.connect",AsyncMock(return_value=client)):
            await session.catalogue()
            self.assertEqual(set(session.choices),{"current","one","two"})
            await session.choose("one",0)
            self.assertTrue(session.state()["readOnly"])
            self.assertEqual([row["text"] for row in session.messages],["old","new"])
            self.assertIsNone(session.client)
            with self.assertRaises(Refused):
                await session.action(dict(op="send",epoch=session.epoch,thread="one",text="blocked"))
            self.state.write_text("{}")
            with self.assertRaises(Refused):
                await session.choose("two",0)
            self.assertEqual(session.thread,"one")
            await session.leave()
            self.assertFalse(session.read_only)
