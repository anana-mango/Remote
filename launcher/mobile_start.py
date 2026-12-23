"""Separate opt-in launcher. No action inside the already running Desktop."""
from pathlib import Path
from datetime import datetime
import os
import secrets
import subprocess
import sys
import tempfile
import time
import json
from launch import preflight, reason
from verify_desktop import ROOT, STATE, summary
from windows_host import package

FOLDER=Path(__file__).resolve().parent
SHIM=FOLDER/"DesktopBridge.exe"


def build(target=None):
    target=SHIM if target is None else Path(target)
    compiler=Path(os.environ["SystemRoot"])/"Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    src=FOLDER/"DesktopBridge.cs"
    if not compiler.is_file():
        raise RuntimeError("missing_binaries")
    if not target.is_file() or target.stat().st_mtime_ns < src.stat().st_mtime_ns:
        # Build beside the target. Leave the installed wrapper intact on a
        # compiler failure or if Windows still has the current binary open.
        with tempfile.TemporaryDirectory(dir=target.parent,prefix="codex-bridge-build-") as tmp:
            staged=Path(tmp)/target.name
            subprocess.run([str(compiler),"/nologo","/target:exe","/optimize+","/out:"+str(staged),str(src)],
                           cwd=FOLDER,check=True,creationflags=subprocess.CREATE_NO_WINDOW)
            os.replace(staged,target)
    return target


def environment(base,cli,run):
    return dict(base,CODEX_CLI_PATH=str(SHIM),MOBILE_CLI_EXE=str(cli),
                MOBILE_PYTHON=sys.executable,MOBILE_RUN=run)


def manual():
    try:
        preflight()
        if "CODEX_CLI_PATH" in os.environ:
            raise RuntimeError("override_present")
        image,cli,version=package()
        if b"CODEX_CLI_PATH" not in (image.parent/"resources/app.asar").read_bytes():
            print("설치된 앱의 CLI 경로 설정을 확인할 수 없습니다.")
            return 2
        build()
        if sys.argv[1:]==["--check"]:
            print("시작 조건 확인 완료")
            return 0
        if sys.argv[1:]:
            return 1
        run=datetime.now().strftime("%Y%m%d%H%M%S")+secrets.token_hex(5)
        env=environment(os.environ.copy(),cli,run)
        preflight()
        app=subprocess.Popen([str(image)],cwd=image.parent,env=env,
                             stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        print("Codex 앱이 직접 서버를 시작합니다. 모바일 접속은 PC 연결 창에서 켜세요.",flush=True)
        last=None
        for _ in range(120):
            path=STATE/(run+".json")
            if path.is_file():
                info=json.loads(path.read_text(encoding="utf8"))
                if info["status"]!=last:
                    print(summary(info),flush=True)
                    last=info["status"]
                if last in {"LINKED","LIVE"}:
                    print("모바일 연결 창의 '공유 서버 시험'으로 별도 시험 대화를 검증할 수 있습니다.")
                    return 0
                if last in {"FAILED","CLOSED","LOST"}:
                    return 2
            if app.poll() is not None:
                break
            time.sleep(1)
        print("모바일 모드 확인 실패 · 작업을 시작하지 말고 앱을 정상 종료한 뒤 일반 실행을 이용하세요.")
        return 2
    except Exception as exc:
        why=reason(exc)
        print(summary(dict(status="BLOCKED" if why=="app_running" else "FAILED",reason=why)))
        return 2


if __name__=="__main__":
    sys.exit(manual())
