"""End-to-end test with the installed Codex binary and two isolated protocol clients."""
import asyncio
import json
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from bridge import APPROVAL, QUESTION, RESOLVED, SingleTurn
from lab import isolated, message, function
from mobile import browser_channel


MARKER = "REMOTE_FIXTURE_OK"
COMMAND = "Write-Output 'REMOTE_FIXTURE_OK'"
STEER = "작은 표본의 결과도 확인해 줘."
DELTA = "검증용 응답을 전송 중입니다."


def question():
    return function("request_user_input", questions=[{
        "id": "sample", "header": "표본", "question": "어떤 표본을 사용할까요?",
        "options": [{"label": "작은 표본", "description": "2개"},
                    {"label": "큰 표본", "description": "10개"}]}])


def command():
    return function("exec_command", cmd=COMMAND, login=False,
                    sandbox_permissions="require_escalated",
                    justification="검증용 문구 한 줄을 출력합니다.")


def check(value, label):
    if not value:
        raise AssertionError(label)


def tool_output(items, call):
    matches = [item["output"] for item in items if item.get("type") == "function_call_output"
               and item.get("call_id") == call["call_id"]]
    check(len(matches) == 1, "tool result must be present exactly once")
    return matches[0]


@asynccontextmanager
async def mobile_session(lab, tid, turn, width):
    client = await lab.client("mobile_verifier")
    check(tid in (await client.call("thread/loaded/list"))["data"], "thread was not loaded")
    thread = (await client.call("thread/resume", threadId=tid))["thread"]
    check(thread["id"] == tid and thread["status"]["type"] == "active", "active thread mismatch")
    check(any(t["id"] == turn for t in thread["turns"]), "active turn mismatch")
    bridge = SingleTurn(client, tid, turn)
    async with browser_channel(bridge.input, width) as (page, send):
        job = asyncio.create_task(bridge.relay(send))
        try:
            await page.locator("#steer").wait_for()
            yield page, bridge
        finally:
            job.cancel()
            try:
                await job
            except asyncio.CancelledError:
                pass


async def shared_request(pc, bridge, method, call):
    expected = lambda p: p["itemId"] == call["call_id"]
    a = await pc.wait(method, expected)
    b = await bridge.client.wait(method, expected)
    check(a["id"] == b["id"], "request ID mismatch")
    for event in [a, b]:
        params = event["params"]
        check(params["threadId"] == bridge.thread and params["turnId"] == bridge.turn,
              "request belongs to another turn")
    return a


async def resolved(pc, bridge, rid):
    for client in [pc, bridge.client]:
        await client.wait(RESOLVED, lambda p: p["requestId"] == rid and p["threadId"] == bridge.thread)


async def start(pc):
    tid = (await pc.call("thread/start"))["thread"]["id"]
    turn = await pc.call("turn/start", threadId=tid, input=[dict(type="text", text="fixture")])
    return tid, turn["turn"]["id"]


async def interactive(width):
    async with isolated() as (lab, model):
        pc = await lab.client("pc_verifier")
        q, cmd = question(), command()
        release = model.reply(message("PC가 시작한 작업입니다."), pause=True)
        model.reply(message(DELTA), q)
        model.reply(cmd)
        model.reply(message("검증 완료"))
        tid, turn = await start(pc)
        await model.receive()
        await pc.wait("item/completed", lambda p: p["item"]["type"] == "agentMessage")
        async with mobile_session(lab, tid, turn, width) as (page, bridge):
            await page.evaluate("submit({op:'steer',turn:'stale',text:'ignored'})")
            await page.get_by_text("만료되었거나 허용되지 않은 요청입니다.").wait_for()
            check(bridge.rejected == 1 and not bridge.steer_receipt, "stale steer")
            await page.fill("#message", STEER)
            await page.tap("#steer")
            await page.get_by_text("작업 중 · 추가 지시 접수").wait_for()
            check(bridge.steer_receipt == turn, "steer receipt mismatch")
            release.set()
            next_input = await model.receive()
            check(STEER in json.dumps(next_input, ensure_ascii=False), "steer not in model input")
            req = await shared_request(pc, bridge, QUESTION, q)
            await page.get_by_text(DELTA, exact=False).wait_for()
            deltas = [m["params"]["delta"] for m in bridge.client.events
                      if m["method"] == "item/agentMessage/delta" and m["params"]["turnId"] == turn]
            check(len(deltas) >= 2 and DELTA in "".join(deltas), "stream not received")
            await page.get_by_text("어떤 표본을 사용할까요?").wait_for()
            nonce = bridge.pending[req["id"]][0]["nonce"]
            await page.get_by_role("button", name="작은 표본").tap()
            await resolved(pc, bridge, req["id"])
            check("작은 표본" in tool_output(await model.receive(), q), "answer missing")
            approval = await shared_request(pc, bridge, APPROVAL, cmd)
            # This script only taps accept for our fixed benign command in our fresh workspace.
            raw = approval["params"]["command"]
            check(raw.endswith(' -NoProfile -Command "' + COMMAND + '"'), "unexpected command")
            check(approval["params"]["cwd"] == str(lab.cwd), "unexpected working directory")
            await page.get_by_text(COMMAND, exact=False).wait_for()
            await page.evaluate("nonce=>submit({op:'answer',nonce,index:0})", nonce)
            await page.get_by_text("만료되었거나 허용되지 않은 요청입니다.").wait_for()
            check(bridge.rejected == 2 and approval["id"] in bridge.pending, "stale reply not rejected")
            await page.get_by_role("button", name="한 번 허용").tap()
            await resolved(pc, bridge, approval["id"])
            output = tool_output(await model.receive(), cmd)
            check("code 0" in output and output.rstrip().endswith(MARKER), "marker didn't execute")
            for client in [pc, bridge.client]:
                done = await client.wait("turn/completed", lambda p: p["turn"]["id"] == turn)
                check(done["params"]["turn"]["status"] == "completed", "turn failed")
                check(len([m for m in client.events if m["method"] == RESOLVED
                           and m["params"]["requestId"] == approval["id"]]) == 1, "duplicate resolution")
            await page.get_by_text("종료 · completed").wait_for()
            check(not await page.locator("#request").is_visible(), "approval still visible")
            check(len([e for e in pc.events if e["method"] == "turn/started"]) == 1, "unexpected new turn")
            check(not list(lab.home.rglob("plugins-clone-*")), "unexpected marketplace clone")
            return dict(width=width, same_active_turn=True, mobile_delta_count=len(deltas),
                        steer_in_model_input=True, question_answer_in_tool_output=True,
                        same_request_ids=True, pc_and_mobile_resolved=True, command_exit=0,
                        marker_seen=True, blocked_stale_inputs=bridge.rejected, turns_started=1)


async def late_join():
    async with isolated() as (lab, model):
        pc = await lab.client("pc_verifier")
        cmd = command()
        model.reply(cmd)
        model.reply(message("end"))
        tid, turn = await start(pc)
        await model.receive()
        approval = await pc.wait(APPROVAL)
        async with mobile_session(lab, tid, turn, 820) as (page, bridge):
            await shared_request(pc, bridge, APPROVAL, cmd)
            await page.get_by_role("button", name="한 번 허용").wait_for()
            rid = approval["id"]
            nonce = bridge.pending[rid][0]["nonce"]
            check("cancel" in approval["params"]["availableDecisions"], "missing cancel")
            await pc.respond(rid, {"decision": "cancel"})
            await resolved(pc, bridge, rid)
            await page.locator("#request").wait_for(state="hidden")
            await page.evaluate("nonce=>submit({op:'answer',nonce,index:0})", nonce)
            await page.get_by_text("만료되었거나 허용되지 않은 요청입니다.").wait_for()
            check(bridge.rejected == 1 and not bridge.submitted, "late approval forwarded")
            await pc.wait("turn/completed")
            check(not any(MARKER in m["params"].get("delta", "") for m in pc.events
                          if m["method"] == "item/commandExecution/outputDelta"), "unexpected execution")
            return dict(width=820, replayed_pending_approval=True, pc_cancel_closed_mobile_card=True,
                        stale_accept_blocked=True)


async def control():
    async with isolated() as (lab, model):
        pc = await lab.client("control_pc")
        gate = model.reply(message("control"), pause=True)
        tid, turn = await start(pc)
        await model.receive()
        await pc.wait("item/completed", lambda p: p["item"]["type"] == "agentMessage")
        async with lab.separate_process() as other:
            loaded = tid in (await other.call("thread/loaded/list"))["data"]
            stored = (await other.call("thread/read", threadId=tid))["thread"]
            owner = (await pc.call("thread/read", threadId=tid))["thread"]
            check(stored["id"] == owner["id"] == tid, "control ID mismatch")
            check(not loaded and stored["status"]["type"] == "notLoaded", "unexpected sharing")
            check(owner["status"]["type"] == "active", "owner lost turn")
        gate.set()
        result = await pc.wait("turn/completed", lambda p: p["turn"]["id"] == turn)
        check(result["params"]["turn"]["status"] == "completed", "control interrupted")
        return dict(same_home_same_thread=True, owner_status=owner["status"]["type"],
                    second_server_status=stored["status"]["type"], owner_completed=True)


async def run():
    print(json.dumps({"started_utc": datetime.now(timezone.utc).isoformat()}), flush=True)
    print(json.dumps(await control()), flush=True)
    for width in [390, 820]:
        print(json.dumps(await interactive(width)), flush=True)
    print(json.dumps(await late_join()), flush=True)


if __name__ == "__main__":
    asyncio.run(run())
