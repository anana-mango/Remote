"""Test-only Codex home and scripted Responses server. No account or external model."""
import asyncio
import json
import os
import secrets
import shutil
import socket
import subprocess
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed


def local_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def message(text):
    return {"type": "message", "role": "assistant", "id": "msg_" + secrets.token_hex(4),
            "content": [{"type": "output_text", "text": text}]}


def function(name, **arguments):
    return {"type": "function_call", "name": name, "arguments": json.dumps(arguments),
            "call_id": "call_" + secrets.token_hex(4)}


def event(kind, **values):
    data = json.dumps(dict(type=kind, **values))
    return f"event: {kind}\ndata: {data}\n\n".encode()


class Model:
    def __init__(self):
        self.incoming = asyncio.Queue()
        self.plans = asyncio.Queue()

    def reply(self, *items, pause=False):
        gate = asyncio.Event()
        if not pause:
            gate.set()
        self.plans.put_nowait((items, gate))
        return gate

    async def receive(self, timeout=12):
        return await asyncio.wait_for(self.incoming.get(), timeout)

    async def handle(self, reader, writer):
        try:
            header = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
            first, *fields = header.decode("latin-1").split("\r\n")
            headers = {k.lower(): v.strip() for k, v in
                       (line.split(":", 1) for line in fields if ":" in line)}
            if first.split()[:2] != ["POST", "/v1/responses"] or "authorization" in headers:
                writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
                return
            length = int(headers.get("content-length", 0))
            if not 0 < length < 8000000:
                raise ValueError("Unexpected request length")
            body = json.loads(await reader.readexactly(length))
            self.incoming.put_nowait(body.get("input", []))
            items, gate = await asyncio.wait_for(self.plans.get(), 10)
            rid = "resp_" + secrets.token_hex(5)
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n")
            writer.write(event("response.created", response={"id": rid}))
            for item in items:
                if item["type"] == "message":
                    start = message("")
                    start["id"] = item["id"]
                    writer.write(event("response.output_item.added", item=start))
                    text = item["content"][0]["text"]
                    for part in (text[:4], text[4:]):
                        writer.write(event("response.output_text.delta", delta=part))
                        await writer.drain()
                        await asyncio.sleep(.1)
                writer.write(event("response.output_item.done", item=item))
            await writer.drain()
            await asyncio.wait_for(gate.wait(), 30)
            writer.write(event("response.completed", response={"id": rid, "usage": {
                "input_tokens": 0, "output_tokens": 0, "total_tokens": 0}}))
            await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError, asyncio.TimeoutError):
            pass
        finally:
            writer.close()


class Client:
    """Route replies separately from turn notifications and server initiated requests."""
    def __init__(self, ws):
        self.ws = ws
        self.calls = {}
        self.next_id = 0
        self.events = []
        self.changed = asyncio.Event()
        self.reader = asyncio.create_task(self._read())

    async def _read(self):
        try:
            async for frame in self.ws:
                msg = json.loads(frame)
                if "method" in msg:
                    self.events.append(msg)
                    self.changed.set()
                else:
                    f = self.calls.pop(msg.get("id"), None)
                    if f and not f.done():
                        f.set_result(msg)
        except ConnectionClosed:
            pass
        finally:
            for f in self.calls.values():
                if not f.done():
                    f.set_exception(ConnectionError("App Server closed"))
            self.changed.set()

    async def call(self, method, **params):
        self.next_id += 1
        fut = asyncio.get_running_loop().create_future()
        self.calls[self.next_id] = fut
        await self.ws.send(json.dumps({"method": method, "id": self.next_id, "params": params}))
        result = await asyncio.wait_for(fut, 20)
        if "error" in result:
            raise RuntimeError(f"{method}: {result['error']['message'][:330]}")
        return result["result"]

    async def wait(self, method, check=lambda p: True, timeout=12):
        async def find():
            while True:
                self.changed.clear()
                for m in self.events:
                    if m["method"] == method and check(m.get("params", {})):
                        return m
                if self.reader.done():
                    raise ConnectionError("Server disconnected")
                await self.changed.wait()
        try:
            return await asyncio.wait_for(find(), timeout)
        except asyncio.TimeoutError:
            print("Last events:", [m["method"] for m in self.events[-12:]])
            for m in self.events[-12:]:
                if m["method"] == "error":
                    print("Codex error:", str(m["params"]["error"].get("message"))[:320])
            raise TimeoutError("Waiting for " + method) from None

    async def respond(self, request_id, result):
        await self.ws.send(json.dumps({"id": request_id, "result": result}))

    async def close(self):
        await self.ws.close()
        await self.reader


class Lab:
    def __init__(self, root, provider_port, *, secondary=False):
        self.provider_port = provider_port
        self.cwd = root / "workspace"
        self.home = root / "codex"
        if secondary:
            root = root / "control"
            root.mkdir()
        else:
            self.cwd.mkdir()
            self.home.mkdir()
            self._configure(provider_port)
        self.clients = []
        self.secret = secrets.token_urlsafe(36)
        token_file = root / "ws-token"
        token_file.write_text(self.secret, encoding="ascii")
        self.url = f"ws://127.0.0.1:{local_port()}"
        self._start(root, token_file)

    def _configure(self, provider_port):
        (self.home/"config.toml").write_text(f'''
model = "mock-model"
model_provider = "local_fixture"
approval_policy = "on-request"
sandbox_mode = "read-only"
check_for_update_on_startup = false
[analytics]
enabled = false
[feedback]
enabled = false
[features]
plugins = false
remote_plugin = false
plugin_sharing = false
default_mode_request_user_input = true
request_permissions_tool = true
[model_providers.local_fixture]
name = "Loopback fixture"
base_url = "http://127.0.0.1:{provider_port}/v1"
wire_api = "responses"
request_max_retries = 0
stream_max_retries = 0
''', encoding="utf8")
    def _start(self, root, token_file):
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "COMSPEC", "WINDIR",
            "USERNAME", "USERDOMAIN", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA",
            "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS", "PSMODULEPATH"}}
        env.update(CODEX_HOME=str(self.home), HOME=str(root), USERPROFILE=str(root),
                   TEMP=str(root), TMP=str(root), LOCALAPPDATA=str(root), APPDATA=str(root),
                   NO_PROXY="localhost,127.0.0.1", GIT_ALLOW_PROTOCOL="file",
                   GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1",
                   HTTPS_PROXY="http://127.0.0.1:1", HTTP_PROXY="http://127.0.0.1:1")
        binary = shutil.which("codex.exe")
        if not binary:
            raise RuntimeError("Need the Windows Codex CLI on PATH")
        self.process = subprocess.Popen(
            [binary, "app-server", "--listen", self.url, "--ws-auth", "capability-token",
             "--ws-token-file", str(token_file)], env=env, cwd=self.cwd,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW)

    @asynccontextmanager
    async def separate_process(self):
        # Negative control. Only share the disposable test home, never a desktop profile.
        second = Lab(self.home.parent, self.provider_port, secondary=True)
        try:
            yield await second.client("separate_process_control")
        finally:
            await second.shutdown()

    async def client(self, name):
        for _ in range(80):
            if self.process.poll() is not None:
                raise RuntimeError("Isolated startup failed: " + self.process.stderr.read().decode(
                    "utf8", "replace")[-580:].replace(self.secret, "[redacted]"))
            try:
                ws = await connect(self.url, additional_headers={"Authorization": "Bearer "+self.secret},
                                   proxy=None, max_size=16777216, close_timeout=1)
                break
            except OSError:
                await asyncio.sleep(.15)
        else:
            raise TimeoutError("No local App Server listener")
        client = Client(ws)
        self.clients.append(client)
        result = await client.call("initialize", clientInfo={"name": name, "version": "0.1.0"},
                                   capabilities={"experimentalApi": True})
        if Path(result["codexHome"]).resolve() != self.home.resolve():
            raise RuntimeError("The App Server didn't use the test CODEX_HOME")
        await ws.send(json.dumps({"method": "initialized", "params": {}}))
        return client

    async def shutdown(self):
        try:
            for client in self.clients:
                await client.close()
        finally:
            if self.process.poll() is None:
                self.process.terminate()
            self.process.wait(timeout=10)
            self.process.stderr.close()


@asynccontextmanager
async def isolated():
    root = Path(__file__).resolve().parent
    tmp = Path(tempfile.mkdtemp(prefix="run-", dir=root))
    try:
        model = Model()
        async with await asyncio.start_server(model.handle, "127.0.0.1", 0) as server:
            lab = Lab(tmp, server.sockets[0].getsockname()[1])
            try:
                yield lab, model
            finally:
                await lab.shutdown()
    finally:
        # Windows shell helpers can hold the test cwd briefly after Codex exits.
        for attempt in range(20):
            if not tmp.exists():
                break
            if tmp.resolve() != tmp or tmp.parent != root or not tmp.name.startswith("run-"):
                raise RuntimeError("Refusing cleanup outside the disposable lab")
            try:
                shutil.rmtree(tmp)
                break
            except OSError:
                if attempt == 19:
                    raise
                await asyncio.sleep(.3)
