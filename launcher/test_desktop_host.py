"""Exercise the compiled stdio launch and the normal mobile browser against one real App Server."""
import asyncio
import json
from pathlib import Path
import os
import secrets
import subprocess
import tempfile
import threading
import time
from mobile_start import environment, build
from mobile_trial import env
from windows_host import Identity, package
from verify_desktop import read_status, ROOT


class TrialPipe:
    """Only the disposable test: let the fixture drive the external stdin writer.
    Each file is one complete message under the temporary profile. No account
    credentials, real sessions or server access tokens enter this channel.
    """
    def __init__(self,home):
        self.home=home
        self.incoming=0
        self.outgoing=0

    async def send(self,raw):
        self.outgoing+=1
        item=json.loads(raw)
        item["id"]="trial-"+str(item["id"])
        stage=self.home/"request-writing"
        stage.write_bytes(json.dumps(item).encode())
        stage.replace(self.home/f"request-{self.outgoing}")

    def __aiter__(self):
        return self

    async def __anext__(self):
        self.incoming+=1
        path=self.home/f"event-{self.incoming}"
        while not path.exists():
            await asyncio.sleep(.025)
        item=json.loads(path.read_bytes())
        if "method" not in item:
            item["id"]=int(item["id"].split("-")[1])
        return json.dumps(item)


def main():
    _,cli,_=package()
    shim=build()
    key=secrets.token_hex(12)
    with tempfile.TemporaryDirectory(prefix="codex-v3-test-") as tmp:
        folder=Path(tmp).resolve()
        home=folder/"home"
        home.mkdir()
        (home/"temporary-test-only").touch()
        (home/"config.toml").write_text('[analytics]\nenabled=false\n[features]\nplugins=false\nremote_plugin=false\nplugin_sharing=false\n')
        launch_env=environment(env(folder,home),cli,key)
        launch_env["MOBILE_LAB"]="1"
        # USERPROFILE is disposable. Keep only the original install location for
        # the same pinned shell check used by the Desktop trial.
        launch_env["MOBILE_LAB_PROFILE"]=str(Path.home())
        launch_env["PLAYWRIGHT_BROWSERS_PATH"]=str(Path(os.environ["LOCALAPPDATA"])/"ms-playwright")
        core=subprocess.Popen([str(shim),"-c","features.code_mode_host=true","app-server","--analytics-default-enabled"],
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
            cwd=folder,env=launch_env,creationflags=subprocess.CREATE_NO_WINDOW)
        print("Host trial",key,flush=True)
        received={}
        def read():
            seq=0
            for line in core.stdout:
                item=json.loads(line)
                if "method" in item or str(item.get("id","")).startswith("trial-"):
                    seq+=1
                    stage=home/"event-writing"
                    stage.write_bytes(line)
                    stage.replace(home/f"event-{seq}")
                    continue
                if "id" in item and "method" not in item:
                    received[item["id"]]=item
        threading.Thread(target=read,daemon=True).start()
        def request(method,params,n):
            core.stdin.write((json.dumps(dict(method=method,id=n,params=params))+"\n").encode())
            core.stdin.flush()
            for _ in range(200):
                if n in received:
                    if "result" not in received[n]:
                        raise RuntimeError("RPC rejected "+method)
                    return received[n]["result"]
                if core.poll() is not None:
                    break
                time.sleep(.1)
            raise RuntimeError("RPC timeout "+method)
        try:
            init=request("initialize",{"clientInfo":{"name":"desktop_stdio_check","version":"3"},
                                       "capabilities":{"experimentalApi":True}},"__codex_initialize__")
            assert Path(init["codexHome"]).resolve()==home
            request("thread/loaded/list",{"limit":10},2)
            number=1
            for _ in range(2000):
                task=home/f"request-{number}"
                if task.exists():
                    data=task.read_bytes()
                    item=json.loads(data)
                    assert item["method"] in ("thread/start","turn/start")
                    assert item["id"]=="trial-"+str(number)
                    core.stdin.write(data+b"\n")
                    core.stdin.flush()
                    number+=1
                if (home/"error").exists():
                    raise RuntimeError((home/"error").read_text(encoding="utf8")[-1300:])
                if (home/"passed").exists():
                    break
                if core.poll() is not None:
                    break
                time.sleep(.05)
            assert (home/"passed").exists()
            status=read_status(folder/"state",check_native=False)
            assert status["status"]=="LINKED" and status["handshake"]=="post_init_rpc",status["status"]
            assert status["first_live"] and number==3
            result_file=ROOT/"output"/("host-"+key)/"result.json"
            result=json.loads(result_file.read_text(encoding="utf8"))
            assert status["server"]["pid"]==result["server_pid"]
            request("thread/loaded/list",{"limit":10},3)
            print("same server, stdio before and after browser test, checks",len(result["checks"]))
        finally:
            core.stdin.close()
            try:
                core.wait(timeout=12)
            except subprocess.TimeoutExpired:
                core.terminate()
                core.wait(timeout=4)
            print("shim exit",core.returncode)
            if core.returncode:
                print(core.stderr.read().decode("utf8","replace")[-400:])
            core.stdout.close()
            core.stderr.close()
            time.sleep(1)
        assert core.returncode==0
        state=json.loads((folder/"state"/"latest.json").read_text(encoding="utf8"))
        assert state["status"]=="CLOSED" and not Identity(**state["server"]).alive()
        result.update(stdio_before_and_after=True,pc_started_turn_over_stdio=True,
                      first_live=state["first_live"],same_server_pid=True,shutdown="CLOSED",
                      child_exited=True,source="simulated desktop over compiled Windows stdio entry point")
        result_file.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf8")
        print("Pass",result_file)


if __name__=="__main__":
    main()
