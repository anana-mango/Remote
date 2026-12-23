"""Limits of the real mobile path. No notification is sent to an external service."""
import asyncio
import base64
import io
import json
import os
import secrets
import subprocess
import unittest
import ssl
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace

from PIL import Image
from companion import Session, Refused, image_input, public_history
from mobile_media import Media
from mobile_server import Mobile, Push, private_tls, EVENTS
from websockets.asyncio.client import connect as websocket
from windows_host import desktop_owners
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from py_vapid import Vapid
from cryptography.hazmat.primitives.serialization import Encoding,PublicFormat


def url64(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


class MobileBatch(unittest.TestCase):
    def test_cli_helper_without_launcher_environment(self):
        from mobile_start import build
        from mobile_trial import env
        from windows_host import package
        _, cli, _ = package()
        with tempfile.TemporaryDirectory(prefix="codex-check-shim-") as folder:
            root = Path(folder).resolve()
            home = root / "home"
            home.mkdir()
            bridge = build(root / "DesktopBridge.exe")
            clean = env(root, home)
            clean["CODEX_CLI_PATH"] = str(bridge)
            self.assertFalse(any(key.startswith("MOBILE_") for key in clean))
            def invoke(binary, *args):
                return subprocess.run([str(binary), *args], cwd=root, env=clean,
                                      input=b"", capture_output=True, timeout=15,
                                      creationflags=subprocess.CREATE_NO_WINDOW)
            real = invoke(cli,"--version")
            helper = invoke(bridge,"--version")
            self.assertEqual((real.returncode, helper.returncode), (0, 0))
            self.assertIn(b"codex-cli", real.stdout)
            self.assertEqual(helper.stdout, real.stdout)
            # An orphaned Desktop launch still cannot start a shared server.
            self.assertEqual(invoke(bridge,"app-server","--analytics-default-enabled").returncode,71)

    def test_cmd_preserves_windows_lines_and_runs_entry(self):
        source = Path(__file__).resolve().parents[1] / "Codex 모바일 실행.cmd"
        data = source.read_bytes()
        self.assertTrue(data.startswith(b"@echo off\r\n"))
        self.assertEqual(data, b"\r\n".join(data.splitlines()) + b"\r\n")
        # Never start Desktop in a test. Exercise the real batch bytes with a
        # stand-in at the same relative path, launched from another directory.
        with tempfile.TemporaryDirectory(prefix="codex-cmd-test-") as tmp:
            base = Path(tmp) / "한글 경로"
            (base / "launcher").mkdir(parents=True)
            batch = base / source.name
            batch.write_bytes(data)
            (base / "launcher" / "mobile_start.py").write_text(
                "print('PYTHON_ENTRY_OK')\nraise SystemExit(18)\n", encoding="utf-8")
            for cp in (949, 65001):
                with self.subTest(codepage=cp):
                    cmd = f'"{os.environ["ComSpec"]}" /d /q /c chcp {cp} >nul && call "{batch}"'
                    run = subprocess.run(cmd, cwd=tmp, input=b"\r\n", capture_output=True,
                                         timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
                    self.assertEqual(run.returncode, 18, run.stderr)
                    self.assertEqual(run.stderr, b"")
                    self.assertEqual(run.stdout.decode("utf-8").splitlines(),
                                     ["PYTHON_ENTRY_OK", "", "아무 키나 누르면 안내 창만 닫힙니다."])


class Bounds(unittest.TestCase):
    def test_https_is_tailnet_only_no_serve_and_no_key_left(self):
        host="test.example.ts.net"
        key=ec.generate_private_key(ec.SECP256R1())
        dn=x509.Name([x509.NameAttribute(x509.oid.NameOID.COMMON_NAME,host)])
        start=datetime.now(timezone.utc)
        cert=(x509.CertificateBuilder().issuer_name(dn).subject_name(dn).public_key(key.public_key())
              .serial_number(x509.random_serial_number()).not_valid_before(start-timedelta(minutes=1))
              .not_valid_after(start+timedelta(days=1)).sign(key,hashes.SHA256()))
        def cli(args,**kwargs):
            if args[1:]==["status","--json"]:
                return SimpleNamespace(returncode=0,stdout=b'{"Self":{"DNSName":"test.example.ts.net.","Online":true,"TailscaleIPs":["100.64.0.123"]},"CertDomains":["test.example.ts.net"]}')
            self.assertEqual(args[1],"cert")
            self.assertEqual(args[-1],host)
            Path(args[3]).write_bytes(cert.public_bytes(Encoding.PEM))
            Path(args[5]).write_bytes(key.private_bytes(Encoding.PEM,serialization.PrivateFormat.PKCS8,
                                                      serialization.NoEncryption()))
            return SimpleNamespace(returncode=0,stdout=b"")
        with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,{"LOCALAPPDATA":tmp}),\
                patch("mobile_server.subprocess.run",side_effect=cli) as mock:
            ip,name,context=private_tls()
            self.assertEqual((ip,name),("100.64.0.123",host))
            self.assertEqual(context.minimum_version,ssl.TLSVersion.TLSv1_2)
            self.assertEqual(mock.call_count,2)
            self.assertEqual(list(Path(tmp).iterdir()),[])

    def test_browser_child_exception_never_hides_unrelated_servers(self):
        with patch("windows_host.native_owners",return_value={1,2,3}),\
                patch("windows_host.system_ps",return_value="1\n2\n9") as probe:
            self.assertEqual(desktop_owners(1),{1,3})
            self.assertIn("stdio://",probe.call_args.args[0])
            self.assertIn("require-browser-access",probe.call_args.args[0])
            self.assertEqual(desktop_owners(5),{1,2,3})

    def test_image(self):
        buf=io.BytesIO()
        im=Image.new("RGB",(2010,1070),"teal")
        ex=Image.Exif()
        ex[270]="never send it"
        im.save(buf,format="JPEG",exif=ex)
        val=image_input("data:image/jpeg;base64,"+base64.b64encode(buf.getvalue()).decode())
        jpg=Image.open(io.BytesIO(base64.b64decode(val["url"].split(",")[1])))
        self.assertEqual(jpg.width,1920)
        self.assertFalse(jpg.getexif())
        for bad in ("file:///c:/local","https://example.com/image.png","data:image/png;base64,AAAA",
                    "data:image/svg+xml;base64,abc",["not-an-image"],"x"*3000001):
            self.assertRaises(Refused,image_input,bad)

    def test_pair_rate_expiry_and_reconnect(self):
        instance=Mobile(None,None,[])
        code=instance.code
        for _ in range(6):
            self.assertFalse(instance.authenticate({"code":"wrong"}))
        self.assertFalse(instance.authenticate({"code":code}))
        instance=Mobile(None,None,[])
        instance.code_until=0
        self.assertFalse(instance.authenticate({"code":instance.code}))
        instance=Mobile(None,None,[])
        code=instance.code
        self.assertTrue(instance.authenticate({"code":code}))
        self.assertFalse(instance.authenticate({"code":code}))
        self.assertTrue(instance.authenticate({"token":instance.token}))
        self.assertFalse(instance.authenticate({"token":"wrong"}))
        self.assertFalse(Mobile(None,None,[]).authenticate({"token":instance.token}))

    def test_push_endpoints(self):
        p=Push()
        for url in ("https://127.0.0.1/one","http://web.push.apple.com/one",
                    "https://fcm.googleapis.com.example.org/foo","https://fcm.googleapis.com@evil.com/x",
                    "https://web.push.apple.com:443/foo","https://web.push.apple.com\\@host/x"):
            self.assertRaises(Refused,p.register,{"endpoint":url,"keys":{"auth":"a"*22,"p256dh":"b"*87}})
        p.register(None)
        self.assertFalse(p.send("done","https://test.invalid"))

    def test_push_uses_webpush_encryption_with_no_network(self):
        p=Push()
        key=Vapid()
        key.generate_keys()
        pub=key.public_key.public_bytes(Encoding.X962,PublicFormat.UncompressedPoint)
        for endpoint in ("https://web.push.apple.com/test","https://fcm.googleapis.com/fcm/send/test"):
            p.register({"endpoint":endpoint,"keys":{"p256dh":url64(pub),"auth":url64(secrets.token_bytes(16))}})
            with patch("requests.sessions.Session.request",return_value=SimpleNamespace(
                    status_code=201,text="",headers={})) as post:
                for event in EVENTS:
                    self.assertTrue(p.send(event,"https://test.invalid"))
                    kwargs=post.call_args.kwargs
                    self.assertFalse(kwargs["allow_redirects"])
                    self.assertIsInstance(kwargs["data"],bytes)
                    self.assertNotIn(b'"event":',kwargs["data"])
                    self.assertGreater(len(kwargs["data"]),100)
                    headers={k.lower():v for k,v in kwargs["headers"].items()}
                    self.assertEqual(headers["content-encoding"],"aes128gcm")
                    self.assertIn("vapid",headers["authorization"].lower())

    def test_scope(self):
        session=Session(None,None,[Path.cwd()],None,lambda event:None)
        session.thread="a"
        session.turn="b"
        self.assertFalse(session.handle(dict(method="item/agentMessage/delta",params=dict(
            threadId="other",turnId="b",delta="private",itemId="x"))))
        self.assertFalse(session.handle(dict(method="item/agentMessage/delta",params=dict(
            threadId="a",turnId="expired",delta="private",itemId="x"))))
        self.assertEqual(session.messages,[])


class PairingLifetime(unittest.IsolatedAsyncioTestCase):
    async def test_mobile_release_before_code_deadline(self):
        phone=Mobile(None,None,[])
        origin=await phone.start()
        self.addAsyncCleanup(phone.close)
        async with websocket(origin.replace("http","ws",1)+"/channel",origin=origin,proxy=None) as ws:
            await ws.send(json.dumps({"code":phone.code}))
            token=json.loads(await ws.recv())["token"]
            await ws.recv()
            await ws.send(json.dumps(dict(op="leave",request="early-release-01")))
            await asyncio.wait_for(ws.wait_closed(),3)
            self.assertEqual(ws.close_code,4002)
        await asyncio.wait_for(phone.watchdog,3)
        self.assertFalse(phone.authenticate({"token":token}))
        self.assertFalse(phone.listener.is_serving())

    async def test_unused_code_closes_listener(self):
        phone=Mobile(None,None,[])
        phone.code_until=0
        await phone.start()
        self.addAsyncCleanup(phone.close)
        await asyncio.wait_for(phone.watchdog,3)
        self.assertTrue(phone.closed)
        self.assertFalse(phone.listener.is_serving())
        self.assertIsNone(phone.code)

    async def test_long_offline_reconnect_and_manual_release(self):
        # Mock the phone server's clock only, not the event loop or the PC.
        with patch("mobile_server.time") as clock:
            clock.monotonic.return_value=1000
            phone=Mobile(None,None,[])
            self.assertEqual(phone.code_until,1300)
            code=phone.code
            self.assertTrue(phone.authenticate({"code":code}))
            token=phone.token
            clock.monotonic.return_value=1000+8*3600+1
            origin=await phone.start()
            self.addAsyncCleanup(phone.close)
            endpoint=origin.replace("http","ws",1)+"/channel"
            for hours in (8,12,24,168):
                clock.monotonic.return_value=1000+hours*3600+1
                async with websocket(endpoint,origin=origin,proxy=None) as ws:
                    await ws.send(json.dumps({"token":token}))
                    self.assertEqual(json.loads(await ws.recv())["kind"],"welcome")
                    self.assertEqual(json.loads(await ws.recv())["kind"],"state")
                    self.assertFalse(phone.authenticate({"code":code}))
                    if hours==168:
                        phone.seen.update(str(i) for i in range(5000))
                        await ws.send(json.dumps({"request":"leave-after-7-days","op":"leave"}))
                        await asyncio.wait_for(ws.wait_closed(),3)
                        self.assertEqual(ws.close_code,4002)
            await asyncio.wait_for(phone.watchdog,3)
            self.assertFalse(phone.listener.is_serving())
            self.assertFalse(phone.authenticate({"token":token}))
            self.assertIsNone(phone.push.sub)

    async def test_pc_revoke_before_pairing_deadline(self):
        phone=Mobile(None,None,[])
        origin=await phone.start()
        self.addAsyncCleanup(phone.close)
        async with websocket(origin.replace("http","ws",1)+"/channel",origin=origin,proxy=None) as ws:
            await ws.send(json.dumps({"code":phone.code}))
            token=json.loads(await ws.recv())["token"]
            await ws.recv()
            await asyncio.wait_for(phone.close(),3)
            self.assertEqual(ws.close_code,4002)
            self.assertFalse(phone.authenticate({"token":token}))
            self.assertFalse(phone.listener.is_serving())


class DisplayScope(unittest.TestCase):
    def test_only_current_assistant_references(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp).resolve()
            root=folder/"project"
            root.mkdir()
            media=Media(folder/"private")
            media.project=root
            (root/"표 읽기.md").write_text("한글",encoding="utf8")
            (folder/"other.html").write_text("not shared",encoding="utf8")
            rows=media.messages([dict(who="pc",text="[읽기](표%20읽기.md)"),
                                 dict(who="me",text="[선택](표%20읽기.md)")],"A")
            key=rows[0]["assets"][0]["key"]
            self.assertNotIn("assets",rows[1])
            self.assertEqual(media.load(key,"A")["value"],"한글")
            self.assertRaises(ValueError,media.load,key,"B")
            self.assertRaises(ValueError,media.load,"표 읽기.md","A")
            other=(folder/"other.html").as_posix()
            rows=media.messages([dict(who="pc",text=f"[외부]({other})")],"A")
            self.assertRaises(ValueError,media.load,rows[0]["assets"][0]["key"],"A")
            self.assertRaises(ValueError,media.load,key,"A")
            for name in ("../other.html","%2e%2e/other.html","//other/share/x.png","file://other/x.md",
                         "unknown.txt","secret.json","a.md:other.md","https://example.org/a.jpg"):
                row=media.messages([dict(who="pc",text=f"[x]({name})")],"A")[0]
                self.assertNotIn("assets",row)

    def test_visualizations_bound_to_thread(self):
        with tempfile.TemporaryDirectory() as tmp:
            home=Path(tmp).resolve()
            media=Media(home)
            media.project=home/"allowed"
            viz=home/"visualizations"/"2026"/"12"/"22"/"A"/"panel.html"
            viz.parent.mkdir(parents=True)
            viz.write_text("hello",encoding="utf8")
            tag="\ue200visualize\ue202"+json.dumps({"path":str(viz)})+"\ue201"
            for thread in ("A","B"):
                key=media.messages([dict(who="pc",text=tag)],thread)[0]["assets"][0]["key"]
                if thread=="A":
                    self.assertEqual(media.load(key,thread)["value"],"hello")
                else:
                    self.assertRaises(ValueError,media.load,key,thread)
            media.clear()
            self.assertFalse(media.refs)

    def test_public_history_keeps_images_and_discards_private_tools(self):
        media=Media(None)
        picture="data:image/png;base64,AA=="
        items=[dict(type="userMessage",content=[dict(type="image",url=picture)]),
               dict(type="reasoning",text="private"),dict(type="commandExecution",aggregatedOutput="private"),
               dict(type="plan",text="### Plan"),dict(type="agentMessage",text="a"*17000),
               dict(type="imageGeneration",result=picture)]
        rows=media.messages(public_history({"turns":[{"items":items}]},media),"A")
        self.assertEqual(len(rows),4)
        self.assertNotIn("private",json.dumps(rows))
        self.assertNotIn(picture,json.dumps(rows))
        self.assertEqual(len(rows[2]["text"]),17000)
        for i in (0,3):
            key=rows[i]["assets"][0]["key"]
            self.assertEqual(media.load(key,"A")["value"],picture)
        media.clear()
        self.assertFalse(media.blobs)

    def test_completed_message_replaces_stream(self):
        s=Session(None,None,[],None,lambda event:None)
        s.thread,s.turn="A","working"
        fields=dict(threadId=s.thread,turnId=s.turn)
        self.assertTrue(s.handle(dict(method="item/agentMessage/delta",params=dict(fields,itemId="one",delta="partial"))))
        item=dict(type="agentMessage",id="one",text="### Final")
        self.assertTrue(s.handle(dict(method="item/completed",params=dict(fields,item=item))))
        self.assertEqual(s.messages,[dict(who="pc",text="### Final")])
        self.assertFalse(s.handle(dict(method="item/completed",params=dict(fields,threadId="B",item=item))))


class Inputs(unittest.IsolatedAsyncioTestCase):
    async def test_close_with_simultaneous_event_under_action_lock(self):
        s=Session(None,None,[Path.cwd()],AsyncMock(),lambda event:None)
        reader=asyncio.get_running_loop().create_future()
        c=SimpleNamespace(reader=reader,events=asyncio.Queue(),close=AsyncMock(
            side_effect=lambda:reader.set_result(None)))
        s.client=c
        s.worker=asyncio.create_task(s._events(c))
        async with s.lock:
            await asyncio.sleep(0)
            c.events.put_nowait({"method":"turn/completed"})
            await asyncio.wait_for(s.leave(),2)
        c.close.assert_awaited_once()
        s.publish.assert_not_awaited()
        self.assertIsNone(s.worker)

    async def test_closed_folder_never_masks_original_failure(self):
        from mobile_trial import remove_empty_trial_dir
        cwd=SimpleNamespace(rmdir=unittest.mock.Mock(side_effect=PermissionError()))
        with patch("mobile_trial.asyncio.sleep",new=AsyncMock()):
            self.assertEqual(await remove_empty_trial_dir(cwd),"retained")
            self.assertEqual(cwd.rmdir.call_count,4)

    async def test_trial_shell_allowlist_and_digest(self):
        from mobile_trial import fixture_shell
        system=Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0/powershell.exe"
        self.assertEqual(fixture_shell('"'+str(system)+'"'),"system")
        self.assertEqual(fixture_shell('"'+str(system).replace("\\","\\\\")+'"'),"system")
        for item in ('"pwsh.exe"', '"'+str(system)+'" -File "extra.ps1"', '"C:\\temp\\pwsh.exe"'):
            self.assertIsNone(fixture_shell(item))
        with tempfile.TemporaryDirectory() as tmp,patch("mobile_trial.Path.home",return_value=Path(tmp)):
            sample=Path(tmp)/".cache/codex-runtimes/codex-primary-runtime/dependencies/native/powershell/pwsh.exe"
            sample.parent.mkdir(parents=True)
            sample.write_bytes(b"dummy")
            self.assertIsNone(fixture_shell('"'+str(sample)+'"'))

    async def test_stale_and_replayed_input(self):
        s=Session(None,None,[Path.cwd()],None,lambda event:None)
        ws=SimpleNamespace(send=AsyncMock())
        c=SimpleNamespace(ws=ws,reader=SimpleNamespace(done=lambda:False),call=AsyncMock())
        s.client,s.thread,s.turn=c,"t","v"
        params=dict(threadId="t",turnId="v",questions=[dict(id="q",question="pick",options=[dict(label="yes")])])
        s.handle(dict(method="item/tool/requestUserInput",params=params,id=100))
        nonce=s.pending[100][0]["nonce"]
        reply=dict(op="answer",thread="t",turn="v",nonce=nonce,index=0,epoch=s.epoch)
        for invalid in ({"nonce":"expired"},{"index":True},{"thread":"wrong"},{"turn":"wrong"},{"epoch":"wrong"}):
            with self.assertRaises(Refused):
                await s.action({**reply,**invalid})
        await s.action(reply)
        with self.assertRaises(Refused):
            await s.action(reply)
        ws.send.assert_awaited_once()
        with self.assertRaises(Refused):
            await s.action({**reply,"op":"send","turn":"old","text":"stale"})
        c.call.assert_not_awaited()

    async def test_scope_rejects_unknown_thread_and_project(self):
        s=Session(None,None,[Path.cwd()],None,None)
        for data in [dict(op="new",project=-1),dict(op="open",id="abc",project=0),
                     dict(op="execute",text="not-allowed")]:
            with self.assertRaises(Refused):
                await s.action(dict(data,epoch=s.epoch))


if __name__=="__main__":
    unittest.main()
