"""An authenticated loopback App Server and a Desktop-only WebSocket adapter."""
import asyncio
import hashlib
import json
import logging
import os
import secrets
import subprocess
import socket
from pathlib import Path

from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed, WebSocketException

from windows_host import Identity, ServerLease, descendant, owns_listener, peer_owner, processes

# Do not allow library diagnostics to echo RPC payloads or the private endpoint.
LOG = logging.getLogger("shared.private")
LOG.propagate = False
LOG.addHandler(logging.NullHandler())
OPTIONS = dict(logger=LOG, max_size=64 * 1024 * 1024, close_timeout=2,
               compression=None, ping_timeout=40)
OVERRIDE = "CODEX_APP_SERVER_WS_URL"


def loopback_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def desktop_environment(url):
    env = os.environ.copy()
    if OVERRIDE in env:
        raise RuntimeError("override_present")
    env[OVERRIDE] = url
    return env


class Upstream:
    """Holds only an in-memory credential. Give the CLI its digest, never the token."""
    def __init__(self, exe, cwd, env, *, server_args=None):
        self.port = loopback_port()
        self.key = secrets.token_urlsafe(40)
        digest = hashlib.sha256(self.key.encode("ascii")).hexdigest()
        self.child = subprocess.Popen(
            [str(exe), *(server_args or ["app-server"]), "--listen", f"ws://127.0.0.1:{self.port}",
             "--ws-auth", "capability-token", "--ws-token-sha256", digest],
            cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        self.lease = None
        try:
            self.lease = ServerLease(self.child)
            self.identity = Identity.read(self.child.pid, exe)
        except BaseException:
            self.stop()
            raise

    async def wait(self):
        for _ in range(150):
            if self.child.poll() is not None:
                raise RuntimeError("server_exit")
            if owns_listener(self.port, self.identity.pid):
                return
            await asyncio.sleep(.14)
        raise RuntimeError("server_timeout")

    async def open(self):
        if self.child.poll() is not None or not owns_listener(self.port, self.identity.pid):
            raise RuntimeError("server_owner_lost")
        return await connect(f"ws://127.0.0.1:{self.port}",
                             additional_headers={"Authorization": "Bearer "+self.key},
                             open_timeout=5, proxy=None, **OPTIONS)

    def stop(self):
        # Use our Popen handle only. No PID-based termination of another process.
        try:
            if self.child.poll() is None:
                self.child.terminate()
            self.child.wait(timeout=8)
        finally:
            if self.lease:
                self.lease.close()


class Observer:
    """A second physical connection. It never subscribes or starts/resumes work."""
    def __init__(self, upstream, home):
        self.upstream, self.home = upstream, home
        self.ws = None
        self.counter = 0

    async def _request(self, method, params):
        self.counter += 1
        await self.ws.send(json.dumps(dict(method=method, params=params, id=self.counter)))
        while True:
            obj = json.loads(await self.ws.recv())
            if "method" not in obj and obj.get("id") == self.counter:
                if "error" in obj:
                    raise RuntimeError("probe_rpc_failed")
                return obj["result"]

    async def _loaded(self, target):
        if self.ws is None:
            self.ws = await self.upstream.open()
            init = await self._request("initialize", {
                "clientInfo": {"name": "local_link_verifier", "version": "1.0"},
                "capabilities": {"experimentalApi": True}})
            if Path(init["codexHome"]).resolve() != self.home.resolve():
                raise RuntimeError("home_mismatch")
            await self.ws.send(json.dumps({"method": "initialized", "params": {}}))
        cursor = None
        for _ in range(40):
            page = await self._request("thread/loaded/list", {"cursor": cursor, "limit": 100})
            if not isinstance(page["data"], list):
                raise RuntimeError("probe_invalid")
            if target is None or target in page["data"]:
                return True
            cursor = page.get("nextCursor")
            if not cursor:
                return False
        return False

    async def _check(self, target, turn):
        loaded = await self._loaded(target)
        if not loaded or not turn:
            return loaded
        # Compare only the newest turn's identity and state. Don't request any items.
        page = await self._request("thread/turns/list", {
            "threadId": target, "limit": 1, "sortDirection": "desc", "itemsView": "notLoaded"})
        rows = page["data"]
        return (len(rows) == 1 and rows[0].get("id") == turn
                and rows[0].get("status") == "inProgress")

    async def check(self, target=None, turn=None):
        try:
            return await asyncio.wait_for(self._check_connected(target, turn), 12)
        except Exception:
            await self.close()
            raise

    async def _check_connected(self, target, turn):
        reused = self.ws is not None
        try:
            return await self._check(target, turn)
        except ConnectionClosed:
            if not reused:
                raise
            # One retry, only for this read-only observer. Never reconnect
            # Desktop or replay any user request.
            await self.close()
            return await self._check(target, turn)

    async def close(self):
        if self.ws is not None:
            ws, self.ws = self.ws, None
            await ws.close()


class DesktopLink:
    """Proxy only the one launched Desktop process tree. No browser-facing routes."""
    def __init__(self, upstream, image):
        self.upstream, self.image = upstream, image
        self.root = None
        self.path = "/" + secrets.token_urlsafe(40)
        self.connected = None
        self.generation = 0
        self.wakeup = asyncio.Event()
        self.last_error = None
        self.reset()

    def reset(self):
        self.initializing = None
        self.acknowledged = self.initialized = False
        self.handshake = None
        self.pending = {}
        self.turns = {}
        self.origin_port = self.peer = None
        self.generation += 1
        self.wakeup.set()

    async def listen(self):
        self.listener = await serve(self.handle, "127.0.0.1", 0, **OPTIONS)
        self.port = self.listener.sockets[0].getsockname()[1]
        self.url = f"ws://127.0.0.1:{self.port}{self.path}"

    async def close(self):
        self.listener.close()
        await self.listener.wait_closed()

    def allowed(self, ws):
        h = ws.request.headers
        if (not self.root or not self.root.alive() or self.connected is not None
                or ws.remote_address[0] != "127.0.0.1"
                or h.get("Host") != f"127.0.0.1:{self.port}"
                or h.get("Origin") not in (None, "app://-")
                or not secrets.compare_digest(ws.request.path.encode(), self.path.encode())):
            return False
        source = ws.remote_address[1]
        owner = peer_owner(source, self.port)
        if not owner or not descendant(owner, self.root.pid, processes()):
            return False
        self.peer = Identity.read(owner, self.image)
        self.origin_port = source
        return True

    def ready(self, proof):
        self.initialized = True
        self.handshake = proof
        self.pending.clear()
        self.wakeup.set()

    def observe(self, raw, outbound):
        # Only compare protocol IDs in memory. Never persist paths, messages or IDs.
        obj = json.loads(raw)
        if not isinstance(obj, dict):
            return
        method = obj.get("method")
        rpc_id = obj.get("id")
        has_id = type(rpc_id) in (int, str)
        if outbound:
            if self.initialized:
                return
            if method == "initialize" and has_id and not self.acknowledged:
                self.initializing = rpc_id
            elif self.acknowledged and method == "initialized" and "id" not in obj:
                self.ready("notification")
            elif (self.acknowledged and has_id and isinstance(method, str)
                  and method and method not in {"initialize", "initialized"}):
                # Some Desktop builds proceed straight to regular RPCs. Only
                # accept a response to a request *sent after* the initialize ACK.
                if len(self.pending) >= 128:
                    self.pending.pop(next(iter(self.pending)))
                self.pending[rpc_id] = True
            return
        if not self.initialized and "method" not in obj and has_id:
            if self.initializing == rpc_id:
                self.acknowledged = "error" not in obj and isinstance(obj.get("result"), dict)
                self.initializing = None
                self.wakeup.set()
            elif (self.pending.pop(rpc_id, False) and "result" in obj
                  and "error" not in obj and self.acknowledged):
                self.ready("post_init_rpc")
        # A turn notification can arrive before a request's response. Buffer
        # its IDs, but never use the notification alone as proof of readiness.
        if self.acknowledged and method in ("turn/started", "turn/completed"):
            params = obj.get("params") or {}
            thread, turn = params.get("threadId"), (params.get("turn") or {}).get("id")
            if isinstance(thread, str) and thread and isinstance(turn, str) and turn:
                if method == "turn/started":
                    self.turns[thread] = turn
                elif self.turns.get(thread) == turn:
                    del self.turns[thread]
                self.wakeup.set()

    async def forward(self, src, dest, outbound):
        async for raw in src:
            try:
                self.observe(raw, outbound)
            except (ValueError, TypeError, AttributeError):
                # A diagnostic parse must never change or suppress a Desktop frame.
                self.last_error = "metadata_unrecognized"
            await dest.send(raw)

    async def handle(self, ws):
        tasks, server = [], None
        try:
            if not self.allowed(ws):
                await ws.close(1008)
                return
            self.connected = ws
            server = await self.upstream.open()
            tasks = [asyncio.create_task(self.forward(ws, server, True)),
                     asyncio.create_task(self.forward(server, ws, False))]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        except (OSError, RuntimeError, ValueError, WebSocketException):
            self.last_error = "relay_unavailable"
        finally:
            if self.connected is ws:
                self.connected = None
                self.reset()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if server:
                await server.close()
