"""Ephemeral loopback page + restricted, one-browser WebSocket channel."""
import asyncio
import json
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from playwright.async_api import async_playwright
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed


@asynccontextmanager
async def browser_channel(on_input, width=390):
    # Neither the launch key nor Codex's WS credential is part of a URL.
    key = secrets.token_urlsafe(32)
    html = Path(__file__).with_name("mobile.html").read_text(encoding="utf8")
    current = None
    ready = asyncio.Event()

    async def handler(ws):
        nonlocal current
        try:
            if ws.request.headers.get("Origin") != origin or current is not None:
                return
            hello = await asyncio.wait_for(ws.recv(), 3)
            if not isinstance(hello, str) or not secrets.compare_digest(hello.encode(), key.encode()):
                return
            if current is not None:
                return
            current = ws
            ready.set()
            async for data in ws:
                command = json.loads(data)
                if not isinstance(command, dict) or on_input is None:
                    await ws.send(json.dumps({"blocked": True}))
                    continue
                await on_input(command)
        except (TimeoutError, asyncio.TimeoutError, ConnectionClosed, ValueError):
            pass
        finally:
            if current is ws:
                current = None
                ready.clear()

    def route(connection, request):
        if request.headers.get("Host") != origin.removeprefix("http://"):
            return connection.respond(403, "Access denied")
        if request.path == "/live" and request.headers.get("Upgrade", "").lower() == "websocket":
            return None
        if request.path != "/":
            return connection.respond(404, "Unavailable")
        page = connection.respond(200, html)
        del page.headers["Content-Type"]
        page.headers["Content-Type"] = "text/html; charset=utf-8"
        page.headers["Cache-Control"] = "no-store"
        page.headers["Content-Security-Policy"] = (
            "default-src 'none'; connect-src " + origin.replace("http:", "ws:") +
            "; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; "
            "frame-ancestors 'none'; form-action 'none'"
        )
        return page

    async def send(state):
        await asyncio.wait_for(ready.wait(), 5)
        await current.send(json.dumps(state, ensure_ascii=False))

    async with serve(handler, "127.0.0.1", 0, process_request=route, max_size=8192) as server:
        origin = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                page = await browser.new_page(viewport={"width": width, "height": 844},
                                              is_mobile=True, has_touch=True)
                page.set_default_timeout(7000)
                await page.add_init_script("window.launchKey=" + json.dumps(key))
                await page.goto(origin)
                await asyncio.wait_for(ready.wait(), 5)
                yield page, send
            finally:
                await browser.close()
