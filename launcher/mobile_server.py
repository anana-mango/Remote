"""One in-memory pairing until explicit release or host shutdown."""
import asyncio
import base64
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import ssl
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed
from companion import ROOT, Session, Refused, MAX_PHOTO_DATA
from transport import LOG

sys.path.insert(0, str(ROOT / ".mobile-deps"))
from pywebpush import webpush
from py_vapid import Vapid
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
import requests

ASSETS = ROOT/"mobile"
MIME = {"/":("index.html","text/html; charset=utf-8"),"/app.js":("app.js","text/javascript; charset=utf-8"),
        "/app.css":("app.css","text/css; charset=utf-8"),"/sw.js":("sw.js","text/javascript; charset=utf-8"),
        "/manifest.webmanifest":("manifest.webmanifest","application/manifest+json"),
        "/icon.png":("icon.png","image/png")}
MIME["/viewer.html"]=("viewer.html","text/html; charset=utf-8")
MIME["/reader.css"]=("reader.css","text/css; charset=utf-8")
for name in ("reader.js","viewer.js","vendor/marked.js","vendor/highlight.js","vendor/katex.js","vendor/purify.js",
             "vendor/mermaid.js","vendor/chart.js"):
    MIME["/"+name]=(name,"text/javascript; charset=utf-8")
EVENTS = {"ask":"질문에 답변이 필요합니다.", "approve":"명령 승인 요청이 도착했습니다.",
          "done":"작업이 끝났습니다.", "pc":"PC에서 확인할 요청이 있습니다.", "test":"알림이 연결됐습니다."}


def private_tls():
    """Only called on explicit PC pairing. Require an already-enabled tailnet DNS cert name."""
    cli = Path(os.environ["ProgramFiles"])/"Tailscale/tailscale.exe"
    def tailscale(*args):
        r = subprocess.run([str(cli),*args], stdin=subprocess.DEVNULL, capture_output=True,
                           timeout=40, creationflags=subprocess.CREATE_NO_WINDOW)
        if r.returncode:
            raise RuntimeError("tailscale")
        return r.stdout
    status=json.loads(tailscale("status","--json"))
    me=status["Self"]
    hostname=me["DNSName"].rstrip(".").lower()
    if (not me.get("Online") or hostname not in status.get("CertDomains",[])
            or not re.fullmatch(r"[a-z0-9.-]+\.ts\.net",hostname)):
        raise RuntimeError("https_unavailable")
    ip=next(x for x in me["TailscaleIPs"] if ipaddress.ip_address(x) in ipaddress.ip_network("100.64.0.0/10"))
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version=ssl.TLSVersion.TLSv1_2
    with tempfile.TemporaryDirectory(dir=os.environ["LOCALAPPDATA"], prefix="codex-mobile-tls-") as folder:
        crt, key = Path(folder)/"node.crt", Path(folder)/"node.key"
        tailscale("cert","--cert-file",str(crt),"--key-file",str(key),hostname)
        ctx.load_cert_chain(crt,key)
    return ip, hostname, ctx


class NoRedirect(requests.Session):
    def request(self, *args, **kwargs):
        kwargs["allow_redirects"]=False
        return super().request(*args,**kwargs)


class Push:
    def __init__(self):
        self.key = Vapid()
        self.key.generate_keys()
        raw=self.key.public_key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
        self.public = base64.urlsafe_b64encode(raw).decode().rstrip("=")
        self.sub = None

    def register(self, sub):
        if sub is None:
            self.sub = None
            return
        try:
            endpoint = sub["endpoint"]
            parts = urlsplit(endpoint)
            if (parts.scheme!="https" or parts.netloc not in
                    ("web.push.apple.com","fcm.googleapis.com","updates.push.services.mozilla.com")
                    or not parts.path.startswith("/") or len(endpoint)>3000
                    or not endpoint.isascii() or "\\" in endpoint or parts.fragment):
                raise ValueError()
            keys = {k:sub["keys"][k] for k in ("auth","p256dh")}
            if not all(re.fullmatch("[A-Za-z0-9_-]{16,120}={0,2}",v) for v in keys.values()):
                raise ValueError()
            self.sub = {"endpoint":endpoint,"keys":keys}
        except (KeyError,ValueError,TypeError,AttributeError):
            raise Refused("지원하지 않는 알림 구독입니다.") from None

    def send(self, event, origin):
        if not self.sub:
            return False
        with NoRedirect() as http:
            http.trust_env=False
            res=webpush(subscription_info=self.sub,data=json.dumps(dict(event=event,body=EVENTS[event])),
                        vapid_private_key=self.key, vapid_claims={"sub":"https://"+urlsplit(origin).hostname}, ttl=120,
                        timeout=6, requests_session=http)
            return 200<=res.status_code<300


class Mobile:
    def __init__(self, upstream, home, projects):
        self.session=Session(upstream,home,projects,self.publish,self.notify)
        self.push=Push()
        self.code=f"{secrets.randbelow(10**12):012d}"
        self.code_until=time.monotonic()+300
        self._release=asyncio.Event()
        self.token=None
        self.failures=0
        self.socket=None
        self.jobs=set()
        self.seen=set()
        self.listener=None
        self.closed=False

    async def start(self, *, private=False):
        if private:
            ip,host,tls=await asyncio.to_thread(private_tls)
            port=18443
        else:
            ip=host="127.0.0.1"
            tls,port=None,0
        self.listener=await serve(self.handle,ip,port,ssl=tls,process_request=self.route,
            logger=LOG, max_size=MAX_PHOTO_DATA+100_000, max_queue=4,
            compression=None, close_timeout=2, ping_timeout=40)
        self.host=f"{host}:{self.listener.sockets[0].getsockname()[1]}"
        self.origin=("https://" if private else "http://")+self.host
        self.watchdog=asyncio.create_task(self._watch_pairing())
        return self.origin

    async def _watch_pairing(self):
        # Only the unused code expires. A paired phone may be offline all day.
        try:
            await asyncio.wait_for(self._release.wait(), max(0, self.code_until-time.monotonic()))
        except asyncio.TimeoutError:
            if self.token is not None:
                await self._release.wait()
        # The listener waits for its handlers, so close it outside handle().
        await self.close()

    async def close(self):
        if self.closed:
            return
        self.closed=True
        self.push.sub=self.code=self.token=None
        if self.socket:
            await self.socket.close(4002)
        if self.listener:
            if asyncio.current_task()!=self.watchdog:
                self.watchdog.cancel()
            self.listener.close()
            await self.listener.wait_closed()
        for j in list(self.jobs):
            j.cancel()
        await self.session.leave()

    def route(self, conn, request):
        if request.headers.get("Host") != getattr(self,"host",None):
            return conn.respond(403,"Forbidden")
        if request.path=="/channel":
            if request.headers.get("Origin")!=self.origin:
                return conn.respond(403,"Forbidden")
            return None
        if request.path not in MIME:
            return conn.respond(404,"Unavailable")
        name,mime=MIME[request.path]
        res=conn.respond(200,"")
        res.body=(ASSETS/name).read_bytes()
        del res.headers["Content-Length"]
        del res.headers["Content-Type"]
        res.headers["Content-Length"]=str(len(res.body))
        res.headers["Content-Type"]=mime
        res.headers["Cache-Control"]="no-store"
        res.headers["Referrer-Policy"]="no-referrer"
        res.headers["X-Content-Type-Options"]="nosniff"
        res.headers["Content-Security-Policy"]=("default-src 'self'; connect-src 'self' "+
            self.origin.replace("http","ws",1)+"; img-src 'self' data: blob:; object-src 'none'; "
            "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        if name=="viewer.html":
            del res.headers["Content-Security-Policy"]
            res.headers["Content-Security-Policy"]=(
                "sandbox allow-scripts; default-src 'none'; frame-ancestors 'self'; base-uri 'none'; "
                "form-action 'none'; connect-src 'none'; object-src 'none'; frame-src 'none'; "
                "img-src data: blob:; font-src data:; style-src 'unsafe-inline'; script-src 'unsafe-inline' "
                +self.origin+"/viewer.js "+self.origin+"/vendor/purify.js "+self.origin+"/vendor/chart.js "+self.origin+"/vendor/mermaid.js")
            res.headers["Permissions-Policy"]="camera=(), microphone=(), geolocation=(), clipboard-write=()"
        return res

    async def publish(self, msg):
        if self.socket:
            try:
                await asyncio.wait_for(self.socket.send(json.dumps(msg,ensure_ascii=False)),3)
            except (ConnectionClosed,asyncio.TimeoutError):
                pass

    def notify(self,event):
        async def send():
            delivered=False
            if self.push.sub:
                try:
                    delivered=await asyncio.to_thread(self.push.send,event,self.origin)
                except Exception:
                    pass
            await self.publish(dict(kind="alert",event=event,body=EVENTS[event],pushed=delivered))
        task=asyncio.create_task(send())
        self.jobs.add(task)
        task.add_done_callback(self.jobs.discard)

    def authenticate(self, msg):
        if self.closed or self._release.is_set():
            return False
        token=msg.get("token")
        if self.token and isinstance(token,str) and token.isascii() and secrets.compare_digest(token,self.token):
            return True
        code=msg.get("code")
        if self.token or not code or time.monotonic()>=self.code_until or self.failures>=6:
            return False
        if not isinstance(code,str) or not code.isascii() or not secrets.compare_digest(self.code,code):
            self.failures+=1
            return False
        self.code=None
        self.token=secrets.token_urlsafe(40)
        return True

    async def handle(self, ws):
        try:
            if ws.request.path!="/channel" or ws.request.headers.get("Origin")!=self.origin:
                return
            raw=await asyncio.wait_for(ws.recv(), 8)
            msg=json.loads(raw) if len(raw)<512 else {}
            if not isinstance(msg,dict) or not self.authenticate(msg):
                await ws.send('{"kind":"denied"}')
                return
            previous,self.socket=self.socket,ws
            if previous and previous is not ws:
                await previous.close(4001)
            await self.publish(dict(kind="welcome",token=self.token,vapid=self.push.public,
                                    subscribed=bool(self.push.sub)))
            await self.publish(self.session.state())
            async for data in ws:
                if self.socket is not ws or self.closed:
                    return
                msg=json.loads(data)
                if not isinstance(msg,dict):
                    return
                rid=msg.get("request")
                if not isinstance(rid,str) or not re.fullmatch("[a-zA-Z0-9-]{12,65}",rid):
                    return
                if msg.get("op")=="preview":
                    result=dict(kind="preview",request=rid,epoch=self.session.epoch)
                    try:
                        if msg.get("epoch")!=self.session.epoch or msg.get("thread")!=self.session.thread:
                            raise ValueError("wrong selection")
                        result.update(await asyncio.to_thread(self.session.media.load,
                                                              msg.get("key"),self.session.thread))
                    except (OSError,ValueError,KeyError,RuntimeError):
                        result["error"]="선택한 프로젝트에서 파일을 열 수 없습니다. 위치와 크기를 확인하세요."
                    if self.socket is ws and result["epoch"]==self.session.epoch and not self.closed:
                        await self.publish(result)
                    continue
                try:
                    if rid in self.seen:
                        raise Refused("중복 요청입니다.")
                    if msg.get("op")=="leave":
                        self.token=self.code=None
                        self.push.sub=None
                        self._release.set()
                        await ws.close(4002)
                        return
                    if len(self.seen)>=5000:
                        raise Refused("요청 한도에 도달했습니다. PC에서 연결을 해제한 뒤 다시 연결하세요.")
                    self.seen.add(rid)
                    if msg.get("op")=="push":
                        self.push.register(msg.get("subscription"))
                        if self.push.sub:
                            self.notify("test")
                    else:
                        await self.session.action(msg)
                    await self.publish(self.session.state())
                    await self.publish(dict(kind="ack",request=rid))
                except Refused as exc:
                    await self.publish(self.session.state())
                    await self.publish(dict(kind="error",request=rid,text=str(exc)))
                except Exception:
                    await self.publish(dict(kind="error",request=rid,text="결과 미확인 · PC에서 확인하세요. 자동 재전송하지 않습니다."))
        except (ConnectionClosed, asyncio.TimeoutError, ValueError, TypeError):
            pass
        finally:
            if self.socket is ws:
                self.socket=None
