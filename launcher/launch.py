"""One manual launch. The independent supervisor stays up for the new app's lifetime."""
import asyncio
import json
import msvcrt
import os
import secrets
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from transport import DesktopLink, Observer, OVERRIDE, Upstream, desktop_environment
from verify_desktop import REASONS, ROOT, STATE, Record, proof_alive, summary
from windows_host import Identity, blockers, elevated, native_owners, package, processes


def preflight(ignore=()):
    if blockers(ignore):
        raise RuntimeError("app_running")
    if elevated():
        raise RuntimeError("elevated")
    if OVERRIDE in os.environ or os.environ.get("CODEX_HOME"):
        raise RuntimeError("override_present")


@contextmanager
def ownership(directory):
    directory.mkdir(exist_ok=True)
    with (directory / "owner.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuntimeError("other_launcher") from exc
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def reason(exc):
    name = exc.args[0] if exc.args else None
    return name if isinstance(name, str) and name in REASONS else "safety_check"


def spawn_desktop(image, relay):
    # Only this child receives the override. No permanent registration or app restart.
    try:
        return subprocess.Popen([str(image)], executable=str(image), cwd=image.parent,
                                env=desktop_environment(relay.url), stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        raise RuntimeError("launch_failed") from exc


class Verifier:
    def __init__(self, link, observer, record, owner_query=native_owners):
        self.link, self.observer, self.record = link, observer, record
        self.owner_query = owner_query
        self.owner_snapshot = None
        self.last_check = 0
        self.conflict = True

    async def tick(self, handshake_due=False):
        link, data = self.link, self.record.data
        if not link.initialized or link.connected is None or not link.peer:
            if data["first_link"]:
                self.record.update("UNVERIFIED", "waiting_for_reconnect")
            elif handshake_due:
                cause = "no_desktop_handshake"
                if link.connected is not None:
                    cause = "no_followup" if link.acknowledged else "no_initialize_ack"
                self.record.update("UNVERIFIED", cause)
            else:
                self.record.update("WAITING")
            return
        generation = link.generation
        active = next(reversed(link.turns), None)
        selected = link.turns.get(active)
        ids = {pid for pid, (exe, _) in processes().items() if exe == "codex.exe"}
        if ids != self.owner_snapshot or time.monotonic() - self.last_check > 60:
            self.conflict = True
            self.conflict = await asyncio.to_thread(self.owner_query) != {link.upstream.identity.pid}
            self.owner_snapshot, self.last_check = ids, time.monotonic()
        if self.conflict:
            self.record.update("UNVERIFIED", "native_conflict")
            return
        matched = await self.observer.check(active, selected)
        if generation != link.generation or not link.initialized or not link.peer:
            self.record.update("UNVERIFIED", "waiting_for_reconnect")
            return
        evidence = dict(peer=asdict(link.peer), peer_port=link.origin_port, handshake=link.handshake)
        if not proof_alive({**data, **evidence}, check_native=False):
            self.record.update("UNVERIFIED", "server_owner_lost")
            return
        current = bool(active and selected and link.turns.get(active) == selected)
        self.record.update("LIVE" if current and matched else "LINKED",
                           "turn_unconfirmed" if current and not matched else None, **evidence)


async def monitor(child, verifier, timeout=90):
    link, record = verifier.link, verifier.record
    deadline = time.monotonic() + timeout
    while child.poll() is None:
        if link.upstream.child.poll() is not None:
            return "LOST", "server_exit"
        link.wakeup.clear()
        try:
            await verifier.tick(handshake_due=time.monotonic() >= deadline)
        except Exception as exc:
            # Failure to observe must not shut down an attached user's server.
            try:
                cause = reason(exc)
                record.update("UNVERIFIED", "observer_offline" if cause == "safety_check" else cause)
            except OSError:
                pass
        if not link.initialized and not record.data["first_link"] and time.monotonic() >= deadline:
            if link.connected is None:
                return "NOT_ATTACHED", "no_desktop_handshake"
        try:
            await asyncio.wait_for(link.wakeup.wait(), timeout=10 if link.turns else 5)
        except asyncio.TimeoutError:
            pass
    if record.data["first_link"]:
        return "CLOSED", None
    return "FAILED", "early_exit"


async def session(record):
    preflight()
    image, binary, version = package()
    home = Path.home()/".codex"
    if not home.is_dir():
        raise RuntimeError("home_mismatch")
    if not (Path.home()/"AppData").is_dir():
        raise RuntimeError("safety_check")
    preflight()
    upstream = Upstream(binary, Path.home(), os.environ.copy())
    observer = Observer(upstream, home)
    relay = DesktopLink(upstream, image)
    try:
        await upstream.wait()
        await observer.check()
        await relay.listen()
        record.update("STARTING", version=version, server=asdict(upstream.identity),
                      server_port=upstream.port, relay_port=relay.port)
        preflight(ignore={upstream.identity.pid})
        app = spawn_desktop(image, relay)
        # No blocking awaits between process creation and binding its identity.
        relay.root = Identity.read(app.pid, image)
        record.update("WAITING", desktop=asdict(relay.root))
        return await monitor(app, Verifier(relay, observer, record))
    finally:
        try:
            if hasattr(relay, "listener"):
                await relay.close()
            await observer.close()
        finally:
            upstream.stop()


def supervise(run_id):
    try:
        with ownership(STATE):
            record = Record(STATE, run_id)
            record.update("STARTING", runner=asdict(Identity.read(os.getpid())), verifier_version=2)
            try:
                status, why = asyncio.run(session(record))
            except Exception as e:
                why = reason(e)
                status = "BLOCKED" if why == "app_running" else "FAILED"
            record.update(status, why)
            return 0 if status == "CLOSED" else 1
    except Exception as e:
        return 3 if reason(e) == "other_launcher" else 1


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--supervise":
        key = sys.argv[2]
        if len(key) != 24 or any(c not in "0123456789abcdef" for c in key):
            return 1
        return supervise(key)
    if sys.argv[1:] not in ([], ["--check"]):
        return 1
    try:
        preflight()
        if sys.argv[1:]:
            print("시작 전 검사 통과 · 앱과 서버를 열지 않았습니다.")
            return 0
        stamp = datetime.now().strftime("%Y%m%d%H%M%S")
        key = stamp + secrets.token_hex(5)
        proc = subprocess.Popen([str(Path(sys.executable).with_name("pythonw.exe")),
                                 "-E", "-s", "-B", "-X", "utf8", str(Path(__file__).resolve()),
                                 "--supervise", key], cwd=ROOT, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        print("공유 서버 및 앱 연결을 확인합니다. 일반 아이콘을 함께 실행하지 마세요.", flush=True)
        archive = STATE / (key + ".json")
        previous = None
        for _ in range(150):
            if archive.exists():
                info = json.loads(archive.read_text(encoding="utf8"))
                status = info["status"]
                if status != previous:
                    print(summary(info), flush=True)
                    previous = status
                if status not in {"STARTING", "WAITING"}:
                    return 0 if status in {"LINKED", "LIVE"} else 2
            if proc.poll() is not None:
                print(summary({"status": "BUSY" if proc.returncode == 3 else "FAILED"}))
                return 2
            time.sleep(1)
        print("현재 상태가 불확실합니다. 연결 검증을 실행해 주세요.")
        return 2
    except Exception as exc:
        why = reason(exc)
        print(summary({"status": "BLOCKED" if why == "app_running" else "FAILED", "reason": why}))
        return 2


if __name__ == "__main__":
    sys.exit(main())
