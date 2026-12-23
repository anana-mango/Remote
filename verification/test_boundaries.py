"""Boundary checks. No Codex process, personal files or network required."""
import asyncio
import unittest
from unittest.mock import AsyncMock

from bridge import APPROVAL, QUESTION, SingleTurn, card
from watch_current import public_text


class Visibility(unittest.TestCase):
    def test_public_only(self):
        good = {"type": "message", "role": "assistant", "phase": "commentary",
                "content": [{"type": "output_text", "text": "public"}]}
        def project(**changes):
            return public_text({"type": "response_item", "payload": {**good, **changes}})
        self.assertEqual(project(), "public")
        self.assertEqual(project(phase="final_answer"), "public")
        for changes in ({"role": "user"}, {"role": "developer"}, {"type": "reasoning"},
                        {"type": "custom_tool_call_output"}, {"phase": None}):
            self.assertIsNone(project(**changes))

    def test_no_implicit_approval(self):
        params = dict(kind="command", command="sample")
        self.assertIsNone(card(APPROVAL, params))
        params["availableDecisions"] = ["acceptForSession", {"acceptWithExecpolicyAmendment": {}},
                                        "cancel"]
        self.assertEqual(card(APPROVAL, params)[3], [{"decision": "cancel"}])
        self.assertIsNone(card("unknown", params))

    def test_sensitive_question_hidden(self):
        q = dict(isSecret=True, options=[{"label": "private"}])
        self.assertIsNone(card(QUESTION, {"questions": [q]}))
        self.assertIsNone(card(QUESTION, {"questions": [q, q]}))


class Actions(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = AsyncMock()
        self.client.reader = asyncio.get_running_loop().create_future()
        self.bridge = SingleTurn(self.client, "one", "active")
        self.bridge.publish = AsyncMock()
        self.req = dict(method=APPROVAL, id=0,
                        params=dict(threadId="one", turnId="active", kind="command",
                                    command="sample", availableDecisions=["accept", "cancel"]))

    async def test_unknown_rpc_and_mismatched_ids(self):
        for field in ("threadId", "turnId"):
            request = {**self.req, "params": {**self.req["params"], field: "other"}}
            self.assertFalse(self.bridge.handle_event(request))
        await self.bridge.input({"op": "thread/start"})
        await self.bridge.input({"op": "steer", "turn": "wrong", "text": "hello"})
        await self.bridge.input({"op": "steer", "turn": "active", "text": " "})
        self.client.call.assert_not_awaited()
        self.assertFalse(self.bridge.pending)

    async def test_replay_and_invalid_index(self):
        self.bridge.handle_event(self.req)
        nonce = self.bridge.pending[0][0]["nonce"]
        for i in (True, -1, 2, "0"):
            await self.bridge.input({"op": "answer", "nonce": nonce, "index": i})
        self.client.respond.assert_not_awaited()
        for _ in range(2):
            await self.bridge.input({"op": "answer", "nonce": nonce, "index": 1})
        self.client.respond.assert_awaited_once_with(0, {"decision": "cancel"})

    async def test_disconnect_blocks_input(self):
        self.client.reader.set_result(None)
        await self.bridge.input({"op": "steer", "turn": "active", "text": "ignored"})
        self.client.call.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
