"""Read only public messages written *after* the current thread test starts."""
import asyncio
import json
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from mobile import browser_channel


def public_text(entry):
    if entry.get("type") != "response_item":
        return None
    item = entry.get("payload", {})
    if (item.get("type") != "message" or item.get("role") != "assistant"
            or item.get("phase") not in {"commentary", "final_answer"}):
        return None
    return "".join(c["text"] for c in item["content"]
                   if c.get("type") == "output_text" and isinstance(c.get("text"), str))


def current_file():
    tid = str(uuid.UUID(os.environ["CODEX_THREAD_ID"]))
    root = (Path(os.environ.get("CODEX_HOME", Path.home()/".codex"))/"sessions").resolve(strict=True)
    matches = list(root.glob(f"*/*/*/rollout-*-{tid}.jsonl"))
    if len(matches) != 1:
        raise RuntimeError("No unique current rollout")
    path = matches[0].resolve(strict=True)
    if not path.is_relative_to(root) or not path.name.endswith(tid + ".jsonl"):
        raise RuntimeError("Unexpected rollout")
    return path


async def observe(timeout=150):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    # No historical replay or logging of message content.
    async with browser_channel(None) as (page, send):
        await send({"readonly": True, "status": "새 공개 메시지 대기", "text": ""})
        await page.wait_for_selector("#composer", state="hidden")
        await page.evaluate("submit({op:'steer', text:'probe'})")
        await page.get_by_text("허용되지 않은 작업").wait_for()
        with current_file().open("rb") as stream:
            stream.seek(0, 2)
            print("READY: current thread, local browser, write rejected", flush=True)
            while loop.time() < deadline:
                pos = stream.tell()
                line = stream.readline()
                if not line.endswith(b"\n"):
                    stream.seek(pos)
                    await asyncio.sleep(.12)
                    continue
                record = json.loads(line)
                text = public_text(record)
                if not text:
                    continue
                seen = time.monotonic()
                await send({"readonly": True, "status": "새 진행 메시지", "text": text})
                await page.locator("#feed").wait_for()
                if await page.locator("#feed").text_content() != text:
                    raise AssertionError("Displayed message mismatch")
                now = datetime.now(timezone.utc)
                ts = datetime.fromisoformat(record["timestamp"].replace("Z", "+00:00"))
                print(json.dumps({"public_message_matches": True, "chars": len(text),
                                  "phase": record["payload"]["phase"],
                                  "event_utc": ts.isoformat(), "display_utc": now.isoformat(),
                                  "event_to_check_ms": round((now-ts).total_seconds()*1000),
                                  "read_to_check_ms": round((time.monotonic()-seen)*1000),
                                  "width": page.viewport_size["width"], "write_rejected": True}))
                return
        raise TimeoutError("No new public event after attaching")


if __name__ == "__main__":
    asyncio.run(observe())
