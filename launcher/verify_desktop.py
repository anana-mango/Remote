"""Read-only independent verification. This entry point never starts or stops Codex."""
import json
import os
import sys
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from windows_host import LOOPBACK, Identity, descendant, desktop_owners, native_owners, owns_listener, peer_owner, processes, tcp_rows

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "launcher_state"
LABELS = {
    "WAITING": "앱의 연결을 기다리고 있습니다.",
    "STARTING": "공유 서버를 준비 중입니다.",
    "LINKED": "앱과 검증기가 같은 서버에 연결됐습니다.",
    "LIVE": "PC 앱과 독립 조회에서 대화 ID와 작업 ID가 일치하고, 작업이 진행 중입니다.",
    "DESKTOP_CONNECTED": "PC 앱의 초기화 성공 기록과 현재 공유 서버 연결을 확인했습니다.",
    "UNVERIFIED": "현재 앱과 서버의 연결을 확인하지 못했습니다.",
    "NOT_ATTACHED": "앱이 공유 서버에 연결되지 않았습니다. 일반 모드로 열렸을 수 있습니다.",
    "LOST": "공유 서버 연결이 끊겼습니다. 새 작업을 시작하지 마세요.",
    "CLOSED": "시험 앱이 종료됐고 전용 서버도 정리됐습니다.",
    "FAILED": "실행 또는 확인에 실패했습니다.",
    "NO_RECORD": "실행 기록이 없습니다. 이 검사는 앱을 시작하지 않습니다.",
    "STALE": "이전 기록만 있습니다. 현재 연결은 확인되지 않습니다.",
    "BLOCKED": "Codex 또는 ChatGPT가 이미 실행 중입니다. 기존 작업을 유지하고 시작을 건너뛰었습니다.",
    "BUSY": "전용 실행기가 이미 실행 중입니다. 별도 연결 검증을 사용하세요.",
}
REASONS = {
    "app_running": "기존 프로세스가 있습니다. 진행 중인 작업은 정상적으로 마쳐 주세요.",
    "override_present": "기존 연결 환경 설정이 감지되어 중단했습니다.",
    "elevated": "관리자 권한 없이 일반 탐색기에서 열어 주세요.",
    "unsupported_desktop": "설치된 앱에서 공유 실행 설정을 확인할 수 없습니다.",
    "missing_binaries": "설치된 패키지에서 실행 파일을 찾지 못했습니다.",
    "unexpected_package": "공식 설치 경로를 확인하지 못했습니다.",
    "windows_inventory_unavailable": "Windows 설치 또는 프로세스 정보를 확인할 수 없습니다.",
    "home_mismatch": "서버와 사용자의 Codex 홈이 다릅니다.",
    "native_conflict": "별도 Codex 서버도 감지됐습니다. 공유 성공으로 판정하지 않았습니다.",
    "turn_unconfirmed": "진행 중인 작업 ID의 일치는 아직 확인하지 못했습니다.",
    "launch_failed": "앱을 열지 못했습니다. 일반 아이콘으로 복귀할 수 있습니다.",
    "server_exit": "전용 서버가 종료됐습니다.",
    "server_timeout": "전용 서버 준비 시간이 초과됐습니다.",
    "server_owner_lost": "전용 서버의 프로세스와 포트를 확인하지 못했습니다.",
    "probe_failed": "독립 조회에 실패했습니다.",
    "probe_rpc_failed": "독립 조회를 서버가 거절했습니다.",
    "probe_invalid": "조회 응답 형식이 예상과 다릅니다.",
    "no_desktop_handshake": "지정한 앱의 초기 연결이 확인되지 않았습니다.",
    "no_initialize_ack": "앱이 연결됐지만 초기화 성공 응답을 확인하지 못했습니다.",
    "no_followup": "초기화 응답 후 완료 알림이나 후속 요청 성공을 기다리고 있습니다.",
    "legacy_supervisor": "이전 검증기가 실행 중입니다. 독립 조회와 작업 ID 일치는 다음 공유 실행에서 확인합니다.",
    "waiting_for_reconnect": "앱 재연결을 기다립니다.",
    "safety_check": "시작 조건 또는 프로그램 버전을 확인해 주세요.",
    "stale_or_invalid": "기록의 시각, 프로세스 또는 실제 TCP 연결을 다시 확인할 수 없습니다.",
    "other_launcher": "중복 실행을 차단했습니다.",
    "observer_offline": "검증기 재연결 중입니다. 앱은 종료하지 않습니다.",
    "early_exit": "새 앱이 초기 연결 전에 종료됐습니다.",
}


def now():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def summary(record):
    status = record["status"]
    text = f"[{status}] {LABELS[status]}"
    reason = REASONS.get(record.get("reason"))
    if reason:
        text += "\n" + reason
    if status == "DESKTOP_CONNECTED":
        text += "\n앱의 로컬 연결 시각  " + record["desktop_connected_at"]
        if record["server_connections"] == 1:
            text += "\n현재 서버 연결은 한 개입니다. 별도 조회 연결은 확인되지 않습니다."
    if record.get("updated"):
        text += "\n확인 시각  " + record["updated"]
    if record.get("first_live"):
        text += "\n이 실행에서 첫 작업 일치  " + record["first_live"]
    elif status == "LINKED" and not reason:
        text += "\nPC에서 작업을 시작하면 대화 ID와 작업 ID의 일치 여부를 확인합니다."
    if status in {"LINKED", "LIVE", "DESKTOP_CONNECTED"}:
        text += "\n추가 지시, 승인, 질문 응답과 실제 모바일 접속은 별도 검증 대상입니다."
    return text


def write_json(path, data):
    temp = path.with_suffix(".writing")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    for i in range(5):
        try:
            os.replace(temp, path)
            return
        except PermissionError:
            if i == 4:
                raise
            time.sleep(.03)


class Record:
    """No raw RPC identifiers, URLs, launch credentials or account data on disk."""
    def __init__(self, directory, run_id):
        directory.mkdir(exist_ok=True)
        self.archive = directory / (run_id + ".json")
        self.latest = directory / "latest.json"
        self.data = {"run": run_id, "created": now(), "first_live": None,
                     "first_link": None, "last_link": None, "last_live": None}

    def update(self, status, reason=None, **fields):
        timestamp = now()
        if status in ("LINKED", "LIVE"):
            self.data["first_link"] = self.data["first_link"] or timestamp
            self.data["last_link"] = timestamp
        if status == "LIVE":
            self.data["first_live"] = self.data["first_live"] or timestamp
            self.data["last_live"] = timestamp
        self.data.update(fields, status=status, updated=timestamp, reason=reason)
        write_json(self.archive, self.data)
        write_json(self.latest, self.data)


def proof_alive(data, check_native=True):
    """Check OS evidence independently of the supervisor's latest verdict."""
    runner, server, root, peer = [
        Identity(**data[k]) for k in ("runner", "server", "desktop", "peer")]
    if not all(p.alive() for p in (runner, server, root, peer)):
        return False
    procs = processes()
    if not descendant(peer.pid, root.pid, procs):
        return False
    rows = list(tcp_rows())
    if data.get("transport") == "desktop_stdio":
        # Desktop owns the stdio entry point. Its child owns both the bridge
        # and the observer connections, and is the parent of the chosen server.
        port = data["server_port"]
        pairs = {src for state, ip, src, other, dst, pid in rows
                 if state == 5 and ip == other == LOOPBACK and dst == port and pid == runner.pid
                 and peer_owner(port, src, rows) == server.pid}
        if (procs.get(runner.pid, ("", 0))[1] != peer.pid
                or procs.get(server.pid, ("", 0))[1] != runner.pid
                or not owns_listener(port, server.pid, rows) or len(pairs) < 2):
            return False
        return not check_native or desktop_owners(server.pid) == {server.pid}
    if not (owns_listener(data["server_port"], server.pid, rows)
            and owns_listener(data["relay_port"], runner.pid, rows)
            and peer_owner(data["peer_port"], data["relay_port"], rows) == peer.pid):
        return False
    return not check_native or native_owners() == {server.pid}


def read_status(directory=STATE, check_native=True):
    try:
        path = directory / "latest.json"
        if not path.is_file():
            return {"status": "NO_RECORD"}
        info = json.loads(path.read_text(encoding="utf8"))
        status = info["status"]
        if status not in LABELS:
            raise ValueError("unknown status")
        if status in {"FAILED", "CLOSED", "NOT_ATTACHED", "BLOCKED"}:
            return info
        age = time.time() - datetime.fromisoformat(info["updated"]).timestamp()
        if (not 0 <= age < 40 or not Identity(**info["runner"]).alive()
                or (status in {"LINKED", "LIVE"} and not proof_alive(info, check_native))):
            raise ValueError("stale")
        return info
    except Exception:
        return {"status": "STALE", "reason": "stale_or_invalid"}


def local_connection_time(peer, log_root):
    """Use only local connection transitions for this peer since process birth."""
    start = peer.born / 10_000_000 - 11644473600  # Windows FILETIME to Unix seconds
    end = time.time()
    latest, connected = 0, False
    for day in {datetime.fromtimestamp(t).strftime("%Y/%m/%d") for t in (start, end)}:
        for path in (log_root / day).glob(f"codex-desktop-*-{peer.pid}-t*.log"):
            with path.open(encoding="utf8", errors="replace") as stream:
                for line in stream:
                    if " [AppServerConnection] app_server_connection.state_changed " not in line:
                        continue
                    flags = line.split()
                    if "hostId=local" not in flags:
                        continue
                    stamp = datetime.fromisoformat(flags[0].replace("Z", "+00:00")).timestamp()
                    if start <= stamp <= end and stamp >= latest:
                        latest = stamp
                        connected = {"initialized=true", "next=connected", "transport=websocket",
                                     "hasConnection=true"}.issubset(flags)
    return datetime.fromtimestamp(latest).astimezone().isoformat(timespec="milliseconds") if connected else None


def legacy_diagnostic(info):
    # Already running supervisors cannot reload the handshake observer. Never
    # infer LINKED or LIVE from an OS snapshot or an application log.
    try:
        runner, server = info["runner"]["pid"], info["server"]["pid"]
        relay_port, server_port = info["relay_port"], info["server_port"]
        rows = list(tcp_rows())
        def clients(port, owner):
            return [(pid, src) for state, ip, src, other, dst, pid in rows
                    if state == 5 and ip == other == LOOPBACK and dst == port
                    and peer_owner(port, src, rows) == owner]
        peers = clients(relay_port, runner)
        # The old observer can close while waiting for the missing notification.
        # Count actual sockets. Even two sockets cannot prove an RPC succeeded.
        upstream = {port for pid, port in clients(server_port, server) if pid == runner}
        if len(peers) != 1 or len(upstream) not in (1, 2):
            return info
        pid, port = peers[0]
        if processes()[pid][0] != "chatgpt.exe":
            return info
        peer = Identity.read(pid)
        evidence = dict(info, peer=asdict(peer), peer_port=port)
        if not proof_alive(evidence):
            return info
        stamp = local_connection_time(peer, Path(os.environ["LOCALAPPDATA"]) / "Codex/Logs")
        if stamp and proof_alive(evidence, check_native=False):
            return dict(evidence, status="DESKTOP_CONNECTED", reason="legacy_supervisor",
                        desktop_connected_at=stamp, server_connections=len(upstream), updated=now())
    except (OSError, KeyError, RuntimeError, ValueError, TypeError, OverflowError):
        pass
    return info


def check_now(directory=STATE, timeout=26):
    # Wait for a *new* probe from this specific launch, then independently
    # re-check the live socket owners. Never accept an old successful report.
    first = read_status(directory, check_native=False)
    if first["status"] not in {"LINKED", "LIVE", "WAITING", "STARTING", "UNVERIFIED"}:
        return first
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(.25)
        info = read_status(directory, check_native=False)
        if info.get("run") != first.get("run"):
            break
        if info["status"] not in {"LINKED", "LIVE", "WAITING", "STARTING", "UNVERIFIED"}:
            return info
        if (info["status"] == "UNVERIFIED" and info.get("reason") == "no_desktop_handshake"
                and "verifier_version" not in info):
            if info.get("updated") == first.get("updated"):
                continue
            return legacy_diagnostic(info)
        if info["status"] == "UNVERIFIED" and info.get("reason") in {
                "native_conflict", "no_desktop_handshake", "no_initialize_ack", "no_followup"}:
            return info
        if (info.get("last_link") and info.get("last_link") != first.get("last_link")
                and info["status"] in {"LINKED", "LIVE"}):
            verified = read_status(directory, check_native=True)
            if verified.get("run") == first["run"]:
                return verified
            break
    return {"status": "UNVERIFIED", "reason": "probe_failed"}


if __name__ == "__main__":
    print("현재 프로세스와 이번 실행의 연결 상태를 확인합니다.", flush=True)
    result = check_now()
    print(summary(result))
    if result["status"] in {"LINKED", "LIVE", "DESKTOP_CONNECTED"}:
        try:
            write_json(STATE/"last_check.json", {
                "checked": now(), "run": result["run"], "status": result["status"],
                "last_link": result.get("last_link"), "first_live": result.get("first_live"),
                "desktop_connected_at": result.get("desktop_connected_at"),
                "server_connections": result.get("server_connections"),
                "handshake": result.get("handshake")})
        except OSError:
            print("확인 결과 파일을 저장하지 못했습니다.")
    sys.exit(0 if result["status"] in {"LINKED", "LIVE"} else 2)
