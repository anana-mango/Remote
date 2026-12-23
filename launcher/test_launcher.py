"""All launches here use a Python actor and an isolated CLI. Never invoke ChatGPT.exe."""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

import launch
from launch import Verifier, ownership, preflight
from transport import DesktopLink, Observer, OVERRIDE, Upstream, desktop_environment
from verify_desktop import Record, check_now, legacy_diagnostic, local_connection_time, read_status
from windows_host import LOOPBACK, Identity, descendant, package

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "verification"))
from lab import Client, Model, message

CANARY = "local-private-message-must-not-be-persisted"


async def actor(desktop_style):
    async with connect(os.environ[OVERRIDE], proxy=None) as ws:
        params = dict(clientInfo={"name": "test_desktop", "version": "1.0"},
                      capabilities={"experimentalApi": True})
        if desktop_style:
            # Exercise the special string ID with no initialized notification.
            request_id = "__codex_initialize__"
            await ws.send(json.dumps(dict(method="initialize", id=request_id, params=params)))
            while True:
                reply = json.loads(await asyncio.wait_for(ws.recv(), timeout=6))
                if reply.get("id") == request_id and "method" not in reply:
                    if "result" not in reply:
                        raise RuntimeError("test initialization rejected")
                    break
        pc = Client(ws)
        try:
            if desktop_style:
                await pc.call("thread/loaded/list", limit=1)
            else:
                await pc.call("initialize", **params)
                await ws.send(json.dumps({"method": "initialized", "params": {}}))
            thread = (await pc.call("thread/start"))["thread"]
            await pc.call("turn/start", threadId=thread["id"],
                          input=[{"type": "text", "text": CANARY}])
            await pc.wait("turn/completed", timeout=30)
        finally:
            await pc.close()


def environment(root, home):
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "PATH", "PATHEXT", "COMSPEC", "SYSTEMROOT", "WINDIR", "USERNAME",
        "PROGRAMFILES", "SYSTEMDRIVE", "USERDOMAIN", "NUMBER_OF_PROCESSORS"}}
    env.update(CODEX_HOME=str(home), USERPROFILE=str(root), HOME=str(root),
               LOCALAPPDATA=str(root), APPDATA=str(root), TEMP=str(root), TMP=str(root),
               GIT_ALLOW_PROTOCOL="file", NO_PROXY="127.0.0.1,localhost",
               HTTP_PROXY="http://127.0.0.1:1", HTTPS_PROXY="http://127.0.0.1:1")
    return env


class GuardTests(unittest.TestCase):
    def test_legacy_connection_counts_paired_upstreams_without_claiming_rpc(self):
        info = dict(runner={"pid":1}, server={"pid":2}, relay_port=10,
                    server_port=20, status="UNVERIFIED", reason="no_desktop_handshake")
        def pair(client, server, source, port):
            return [(5, LOOPBACK, source, LOOPBACK, port, client),
                    (5, LOOPBACK, port, LOOPBACK, source, server)]
        rows = pair(3, 1, 30, 10)
        with patch("verify_desktop.tcp_rows", return_value=rows), \
                patch("verify_desktop.processes", return_value={3: ("chatgpt.exe", 4)}), \
                patch.object(Identity, "read", return_value=Identity(3, 111)), \
                patch("verify_desktop.proof_alive", return_value=True) as proof, \
                patch("verify_desktop.local_connection_time", return_value="sample") as log:
            self.assertEqual(legacy_diagnostic(info)["status"], "UNVERIFIED")
            rows.append(pair(1, 2, 31, 20)[0])
            self.assertEqual(legacy_diagnostic(info)["status"], "UNVERIFIED")
            rows.append(pair(1, 2, 31, 20)[1])
            snapshot = legacy_diagnostic(info)
            self.assertEqual(snapshot["status"], "DESKTOP_CONNECTED")
            self.assertEqual(snapshot["server_connections"], 1)
            rows.extend(pair(1, 2, 32, 20))
            snapshot = legacy_diagnostic(info)
            self.assertEqual(snapshot["status"], "DESKTOP_CONNECTED")
            self.assertEqual(snapshot["server_connections"], 2)
            log.return_value = None
            self.assertEqual(legacy_diagnostic(info)["status"], "UNVERIFIED")
            log.return_value = "sample"
            proof.return_value = False
            self.assertEqual(legacy_diagnostic(info)["status"], "UNVERIFIED")

    def test_local_app_log_must_match_current_peer_and_last_state(self):
        me = Identity.read(os.getpid())
        with tempfile.TemporaryDirectory(prefix="codex-link-test-") as tmp:
            root = Path(tmp)
            folder = root / datetime.now().strftime("%Y/%m/%d")
            folder.mkdir(parents=True)
            path = folder / f"codex-desktop-session-{me.pid}-t0-i1-0.log"
            stamp = datetime.now(timezone.utc).isoformat()
            entry = (f"{stamp} info [AppServerConnection] app_server_connection.state_changed "
                     "hasConnection=true hostId=local initialized=true next=connected transport=websocket\n")
            for content in (entry.replace("=local", "=remote"), entry.replace("=websocket", "=stdio"),
                            entry.replace(stamp, "2001-01-01T10:22:26.460Z")):
                path.write_text(content, encoding="utf8")
                self.assertIsNone(local_connection_time(me, root))
            path.write_text(entry, encoding="utf8")
            self.assertTrue(local_connection_time(me, root))
            self.assertIsNone(local_connection_time(Identity(me.pid+1, me.born), root))
            path.write_text(entry + entry.replace("next=connected", "next=closed"), encoding="utf8")
            self.assertIsNone(local_connection_time(me, root))

    def test_legacy_diagnostic_needs_fresh_record_and_never_overrides_v2(self):
        old = dict(status="UNVERIFIED", reason="no_desktop_handshake", run="a", updated="a")
        new = dict(old, updated="b")
        with patch("verify_desktop.legacy_diagnostic", return_value={"status":"DESKTOP_CONNECTED"}) as diag:
            with patch("verify_desktop.read_status", side_effect=[old, old, new]):
                self.assertEqual(check_now()["status"], "DESKTOP_CONNECTED")
            diag.assert_called_once_with(new)
            with patch("verify_desktop.read_status", return_value=dict(new, verifier_version=2)):
                self.assertEqual(check_now()["status"], "UNVERIFIED")
            diag.assert_called_once()

    def test_no_start_when_open(self):
        with patch("launch.blockers", return_value=[1]), patch("launch.subprocess.Popen") as create:
            with patch.object(sys, "argv", ["launch.py"]):
                self.assertEqual(launch.main(), 2)
            create.assert_not_called()

    def test_unknown_owners_stop_start(self):
        with patch("launch.blockers", side_effect=OSError), patch("launch.subprocess.Popen") as create:
            with patch.object(sys, "argv", ["launch.py"]):
                self.assertEqual(launch.main(), 2)
            create.assert_not_called()

    def test_admin_and_override_stop_start(self):
        with patch("launch.blockers", return_value=[]):
            with patch("launch.elevated", return_value=True):
                self.assertRaisesRegex(RuntimeError, "elevated", preflight)
            with patch("launch.elevated", return_value=False), patch.dict(os.environ, {OVERRIDE: "x"}):
                self.assertRaisesRegex(RuntimeError, "override_present", preflight)

    def test_process_only_environment(self):
        self.assertNotIn(OVERRIDE, os.environ)
        self.assertEqual(desktop_environment("sample")[OVERRIDE], "sample")
        self.assertNotIn(OVERRIDE, os.environ)

    def test_record_and_lock(self):
        with tempfile.TemporaryDirectory(prefix="codex-worker-test-") as tmp:
            root = Path(tmp)
            self.assertEqual(read_status(root)["status"], "NO_RECORD")
            with ownership(root):
                with self.assertRaisesRegex(RuntimeError, "other_launcher"):
                    with ownership(root):
                        self.fail("double owner")
            with ownership(root):
                pass
            log = Record(root, "sample")
            log.update("LINKED", runner=dict(pid=os.getpid(), born=0))
            self.assertEqual(read_status(root)["status"], "STALE")
            log.update("FAILED", "safety_check")
            self.assertEqual(read_status(root)["status"], "FAILED")
            log.latest.write_text("{", encoding="utf-8")
            self.assertEqual(read_status(root)["status"], "STALE")

    def test_port_and_process_reuse_not_enough(self):
        item = Identity.read(os.getpid())
        self.assertFalse(Identity(item.pid, item.born+1).alive())
        self.assertFalse(descendant(3, 1, {3: ("x", 4), 4: ("x", 3)}))

    def test_old_pass_or_different_run_cannot_satisfy_manual_check(self):
        old = dict(status="LIVE", last_link="old", run="first")
        with patch("verify_desktop.read_status", return_value=old):
            self.assertEqual(check_now(timeout=0)["status"], "UNVERIFIED")
        with patch("verify_desktop.read_status", side_effect=[old, {**old, "run": "second"}]):
            self.assertEqual(check_now()["status"], "UNVERIFIED")

    def test_exited_process_with_open_handle(self):
        child = subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(.3)"],
                                 creationflags=subprocess.CREATE_NO_WINDOW)
        identity = Identity.read(child.pid)
        child.wait(timeout=15)
        self.assertFalse(identity.alive())

    def test_hidden_worker_outlives_bootstrap_and_lease_closes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Use the same pythonw flags as the launcher. No installed app is invoked.
            worker = root / "worker.py"
            worker.write_text(
                "import os, sys, subprocess, time, pathlib\n"
                f"sys.path.insert(0,{str(Path(__file__).resolve().parent)!r})\n"
                "from windows_host import ServerLease, Identity\n"
                "child=subprocess.Popen([sys.executable,'-c','import time;time.sleep(15)'])\n"
                "lease=ServerLease(child)\n"
                "folder=pathlib.Path(__file__).parent\n"
                "(folder/'child').write_text(str(child.pid))\n"
                "for _ in range(100):\n"
                "    if (folder/'exit').exists(): break\n"
                "    time.sleep(.08)\n"
                "os._exit(5)\n", encoding="utf8")
            bootstrap = subprocess.run(
                [sys.executable, "-B", "-c",
                 "import subprocess,sys,pathlib;"
                 "p=subprocess.Popen([str(pathlib.Path(sys.executable).with_name('pythonw.exe')),"
                 "'-E','-s','-B','-X','utf8',sys.argv[1]], creationflags=subprocess.CREATE_NO_WINDOW,"
                 "stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);print(p.pid)",
                 str(worker)], cwd=Path(__file__).resolve().parent, capture_output=True, check=True, timeout=30)
            parent = Identity.read(int(bootstrap.stdout))
            for _ in range(600):
                if (root / "child").exists() and (root / "child").stat().st_size:
                    break
                if not parent.alive():
                    self.fail("independent worker exited before signaling readiness")
                time.sleep(.05)
            self.assertTrue((root / "child").exists(), "worker readiness timed out")
            self.assertTrue(parent.alive())
            child = Identity.read(int((root/"child").read_text()))
            self.assertTrue(child.alive())
            (root / "exit").touch()
            for _ in range(180):
                if not parent.alive() and not child.alive():
                    break
                time.sleep(.08)
            self.assertFalse(parent.alive())
            self.assertFalse(child.alive())

    def test_wrong_path_does_not_launch(self):
        with patch.object(sys, "argv", ["launch.py", "--supervise", "../invalid"]), \
                patch("launch.subprocess.Popen") as create:
            self.assertEqual(launch.main(), 1)
            create.assert_not_called()


class ProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def test_post_init_requires_matching_success_on_same_connection(self):
        link = DesktopLink(None, Path(sys.executable))
        def send(**fields):
            link.observe(json.dumps(fields), True)
        def receive(**fields):
            link.observe(json.dumps(fields), False)
        send(method="initialize", id="init")
        send(method="thread/list", id=15)
        receive(id="other", result={})
        send(method="initialized")
        self.assertFalse(link.acknowledged or link.initialized)
        receive(id="init", result={})
        self.assertTrue(link.acknowledged)
        receive(id=15, result={})
        send(method="model/list", id=3)
        receive(id=3, error={"code": -1})
        receive(id=3, result={})
        receive(method="turn/started", params={"threadId":"t", "turn":{"id":"u"}})
        self.assertFalse(link.initialized)
        send(method="thread/list", id="abc")
        receive(id="abc", method="request", params={})
        self.assertFalse(link.initialized)
        receive(id="abc", result={})
        self.assertTrue(link.initialized)
        self.assertEqual(link.handshake, "post_init_rpc")
        self.assertEqual(link.turns, {"t":"u"})
        link.reset()
        receive(id="abc", result={})
        self.assertFalse(link.initialized or link.acknowledged or link.turns or link.pending)
        send(method="initialize", id=0)
        receive(id=0, error={"code": -1})
        send(method="initialized")
        self.assertFalse(link.initialized)

    async def test_turn_must_be_current_without_items(self):
        probe = Observer(None, None)
        probe._loaded = AsyncMock(return_value=True)
        probe._request = AsyncMock(return_value={"data": [{"id": "T", "status": "completed"}]})
        self.assertFalse(await probe.check("A", "T"))
        probe._request.assert_awaited_once_with("thread/turns/list", {
            "threadId": "A", "limit": 1, "sortDirection": "desc", "itemsView": "notLoaded"})
        probe._request.return_value = {"data": []}
        self.assertFalse(await probe.check("A", "T"))
        probe._request.return_value = {"data": [{"id": "T", "status": "inProgress"}]}
        self.assertTrue(await probe.check("A", "T"))
        probe._loaded.return_value = False
        self.assertFalse(await probe.check("A", "T"))

    async def test_missing_and_half_open_handshake(self):
        with tempfile.TemporaryDirectory(prefix="codex-link-test-") as tmp:
            record = Record(Path(tmp), "handshake")
            running = SimpleNamespace(poll=lambda: None)
            link = DesktopLink(SimpleNamespace(child=running), Path(sys.executable))
            test = Verifier(link, None, record)
            await test.tick()
            self.assertEqual(record.data["status"], "WAITING")
            link.connected = object()
            await test.tick(handshake_due=True)
            self.assertEqual(record.data["status"], "UNVERIFIED")
            self.assertEqual(record.data["reason"], "no_initialize_ack")
            link.acknowledged = True
            await test.tick(handshake_due=True)
            self.assertEqual(record.data["reason"], "no_followup")
            link.connected = None
            self.assertEqual(await launch.monitor(running, test, timeout=0),
                             ("NOT_ATTACHED", "no_desktop_handshake"))

    async def test_executable_actor(self):
        await self.exercise_actor(False)

    async def test_executable_actor_without_notification(self):
        await self.exercise_actor(True)

    async def exercise_actor(self, desktop_style):
        asyncio.get_running_loop().slow_callback_duration = 2
        _, binary, _ = await asyncio.to_thread(package)
        model = Model()
        with tempfile.TemporaryDirectory(prefix="codex-link-test-") as tmp:
            root = Path(tmp).resolve()
            home = root / "home"
            home.mkdir()
            async with await asyncio.start_server(model.handle, "127.0.0.1", 0) as http:
                port = http.sockets[0].getsockname()[1]
                (home/"config.toml").write_text(f'''
model = "mock-model"
model_provider = "test_source"
approval_policy = "on-request"
sandbox_mode = "read-only"
check_for_update_on_startup = false
[analytics]
enabled = false
[features]
plugins = false
remote_plugin = false
[model_providers.test_source]
name = "Loopback"
base_url = "http://127.0.0.1:{port}/v1"
wire_api = "responses"
request_max_retries = 0
stream_max_retries = 0
''', encoding="utf8")
                upstream = Upstream(binary, root, environment(root, home))
                link = DesktopLink(upstream, Path(sys.executable))
                observer = Observer(upstream, home)
                gate = model.reply(message("local test"), pause=True)
                child = None
                try:
                    await upstream.wait()
                    self.assertTrue(await observer.check())
                    previous = observer.ws
                    await previous.close()
                    self.assertTrue(await observer.check())
                    self.assertIsNot(observer.ws, previous)
                    self.assertFalse(await observer.check("absent"))
                    with self.assertRaises(InvalidStatus):
                        async with connect(f"ws://127.0.0.1:{upstream.port}", proxy=None):
                            self.fail("upstream allowed a missing credential")
                    await link.listen()
                    link.root = Identity.read(os.getpid())
                    for uri, origin in [(link.url + "x", None), (link.url, "https://invalid.example")]:
                        async with connect(uri, origin=origin, proxy=None) as sock:
                            with self.assertRaises(ConnectionClosed):
                                await sock.recv()
                            self.assertEqual(sock.close_code, 1008)
                    child = subprocess.Popen([sys.executable, "-B", "-E", "-s", str(Path(__file__).resolve()),
                                              "--test-actor", "desktop" if desktop_style else "standard"],
                                             cwd=root, env=desktop_environment(link.url),
                                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
                    link.root = Identity.read(child.pid, Path(sys.executable))
                    records = root/"logs"
                    record = Record(records, "isolated")
                    record.update("WAITING", runner=asdict(Identity.read(os.getpid())),
                                  server=asdict(upstream.identity), server_port=upstream.port,
                                  desktop=asdict(link.root), relay_port=link.port)
                    await model.receive(timeout=18)
                    self.assertTrue(link.initialized and link.turns)
                    thread, turn = next(iter(link.turns.items()))
                    self.assertFalse(await observer.check(thread, "different-turn"))
                    # Ignore real running clients only for the disposable test. Production
                    # requires that the launched server be the sole App Server.
                    owners = lambda: {upstream.child.pid}
                    test = Verifier(link, observer, record, owners)
                    await test.tick()
                    self.assertEqual(read_status(records, check_native=False)["status"], "LIVE")
                    self.assertEqual(record.data["handshake"],
                                     "post_init_rpc" if desktop_style else "notification")
                    self.assertTrue(record.data["first_live"])
                    with patch("verify_desktop.native_owners", side_effect=owners):
                        refresh = asyncio.create_task(asyncio.to_thread(check_now, records, 6))
                        await asyncio.sleep(.4)
                        await test.tick()
                        self.assertEqual((await refresh)["status"], "LIVE")
                    with patch("verify_desktop.native_owners", return_value={upstream.child.pid, 7}):
                        self.assertEqual(read_status(records)["status"], "STALE")
                    clash = Verifier(link, observer, record, lambda: {7})
                    await clash.tick()
                    self.assertEqual(record.data["status"], "UNVERIFIED")
                    self.assertEqual(record.data["reason"], "native_conflict")
                    await test.tick()
                    with patch.dict(link.turns, {}, clear=True):
                        await test.tick()
                        self.assertEqual(record.data["status"], "LINKED")
                    for path in records.glob("*.json"):
                        payload = path.read_text("utf8")
                        for secret in [link.path, upstream.key, CANARY, thread, turn]:
                            self.assertNotIn(secret, payload)
                    gate.set()
                    self.assertEqual(await asyncio.to_thread(child.wait, 12), 0)
                    self.assertEqual(read_status(records, check_native=False)["status"], "STALE")
                    self.assertEqual(await launch.monitor(child, test), ("CLOSED", None))
                    print("Isolated actor: authenticated relay, live ID, stale and native-conflict checks passed")
                finally:
                    gate.set()
                    if child and child.poll() is None:
                        child.terminate()
                        child.wait(timeout=6)
                    if hasattr(link, "listener"):
                        await link.close()
                    await observer.close()
                    upstream.stop()
                    await asyncio.sleep(1)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--test-actor"]:
        asyncio.run(actor(sys.argv[2:] == ["desktop"]))
    else:
        unittest.main()
