"""Model selection never modifies global settings or an already running turn."""
import asyncio
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from companion import Session, Refused
from session_models import available_models, saved_settings


def models():
    def item(name, efforts, images):
        return dict(model=name, supportedReasoningEfforts=[dict(reasoningEffort=e) for e in efforts],
                    defaultReasoningEffort=efforts[0], inputModalities=["text","image"] if images else ["text"])
    return [item("gpt-6.3-astra",["high","xhigh"],True), item("gpt-6.1-sol",["medium","high"],False),
            dict(item("hidden",["low"],True), hidden=True)]


class Models(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.session = s = Session(None,None,[Path.cwd()],AsyncMock(),lambda _:None)
        self.client = c = SimpleNamespace(reader=SimpleNamespace(done=lambda:False),
                                         events=asyncio.Queue(),close=AsyncMock(),call=AsyncMock())
        c.call.return_value = {"data":models()}
        s.client,s.thread = c,"a"
        s.config = dict(model="gpt-6.3-astra",effort="xhigh",source="server")
        self.choice = dict(model="gpt-6.1-sol",effort="medium")

    async def request(self,op,**kwargs):
        s = self.session
        return await s.action(dict(op=op,epoch=s.epoch,thread=s.thread,turn=s.turn,**kwargs))

    async def test_paging_and_filter(self):
        self.client.call.side_effect=[dict(data=models()[:1],nextCursor="next"),dict(data=models()[1:])]
        options=await available_models(self.client,"provider")
        self.assertEqual(list(options),["gpt-6.3-astra","gpt-6.1-sol"])
        self.assertEqual(self.client.call.call_args.kwargs["modelProvider"],"provider")
        self.assertEqual(self.client.call.call_args.kwargs["cursor"],"next")
        self.assertEqual(saved_settings(None,["a"]),{})

    async def test_only_advertised_pairs(self):
        with self.assertRaises(Refused):
            await self.request("send",text="test",selection=self.choice)
        await self.request("models")
        for bad in (dict(self.choice,effort="xhigh"),dict(self.choice,model="hidden"),
                    dict(self.choice,serviceTier="fast"),{},None):
            with self.assertRaises(Refused):
                await self.request("send",text="test",selection=bad)
        with self.assertRaises(Refused):
            await self.request("send",text="test",selection=self.choice,image="not-sent")
        self.assertEqual(self.client.call.await_count,1)
        self.client.call.return_value={"turn":{"id":"new"}}
        await self.request("send",text="test",selection=self.choice)
        self.client.call.assert_awaited_with("turn/start",threadId="a",input=[dict(type="text",text="test")],**self.choice)
        self.assertEqual(self.session.config["model"],self.choice["model"])
        self.assertEqual(self.session.state()["modelOptions"],[])

    async def test_active_and_reroute(self):
        s=self.session
        s.turn="one"
        for op in ["models","send"]:
            with self.assertRaises(Refused):
                await self.request(op,selection=self.choice,text="blocked")
        self.client.call.assert_not_awaited()
        def reroute(tid,turn):
            return s.handle(dict(method="model/rerouted",params=dict(threadId=tid,turnId=turn,toModel="running")))
        self.assertFalse(reroute("b","one"))
        self.assertFalse(reroute("a","old"))
        self.assertTrue(reroute("a","one"))
        self.assertEqual(s.state()["routedModel"],"running")
        self.assertEqual(s.state()["settings"]["model"],"gpt-6.3-astra")
        s.handle(dict(method="turn/completed",params=dict(threadId="a",turn=dict(id="one",status="completed"))))
        self.assertIsNone(s.routed_model)
        s.read_only=True
        with self.assertRaises(Refused):
            await self.request("models")

    async def test_no_override_or_leak(self):
        self.client.call.return_value={"turn":{"id":"new"}}
        await self.request("send",text="unchanged")
        self.assertEqual(set(self.client.call.call_args.kwargs),{"threadId","input"})
        await self.session.leave()
        self.assertEqual(self.session.state()["settings"],{})
        self.assertEqual(self.session.models,{})

    async def test_opened_and_recorded(self):
        s=self.session
        row=dict(id="a",cwd=str(Path.cwd()),model="old",reasoningEffort="medium",turns=[dict(id="t",status="completed")])
        async def rpc(method,**kw):
            if method=="thread/list": return {"data":[row]}
            if method=="thread/read": return {"thread":row}
            if method=="thread/resume":
                return dict(thread=row,model="actual",reasoningEffort="high",modelProvider="test")
            raise AssertionError(method)
        self.client.call.side_effect=rpc
        with patch("companion.connect",AsyncMock(return_value=self.client)):
            await s.catalogue()
            self.assertEqual(s.index[0]["settings"]["model"],"old")
            await s.choose("a",0)
            self.assertEqual(s.state()["settings"],dict(model="actual",effort="high",source="server"))
            self.assertEqual(s.provider,"test")
            await s.leave()
