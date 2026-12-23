"""Windows process identities and IPv4 loopback connections, without opening user data."""
import ctypes as ct
import json
import os
import socket
import subprocess
from ctypes import wintypes as w
from dataclasses import dataclass
from pathlib import Path

kernel = ct.WinDLL("kernel32", use_last_error=True)
iphlp = ct.WinDLL("iphlpapi")
kernel.CreateToolhelp32Snapshot.restype = w.HANDLE
kernel.OpenProcess.restype = w.HANDLE
kernel.CloseHandle.argtypes = [w.HANDLE]
kernel.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
kernel.WaitForSingleObject.restype = w.DWORD
kernel.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ct.POINTER(w.DWORD)]
kernel.GetProcessTimes.argtypes = [w.HANDLE] + [ct.POINTER(w.FILETIME)] * 4
kernel.Process32FirstW.argtypes = kernel.Process32NextW.argtypes = [w.HANDLE, ct.c_void_p]


class Proc(ct.Structure):
    _fields_ = [("size", w.DWORD), ("unused", w.DWORD), ("pid", w.DWORD),
                ("heap", ct.c_size_t), ("module", w.DWORD), ("threads", w.DWORD),
                ("parent", w.DWORD), ("priority", w.LONG), ("flags", w.DWORD),
                ("name", w.WCHAR * 260)]


def processes():
    handle = kernel.CreateToolhelp32Snapshot(2, 0)
    if handle == w.HANDLE(-1).value:
        raise ct.WinError(ct.get_last_error())
    try:
        entry = Proc()
        entry.size = ct.sizeof(entry)
        if not kernel.Process32FirstW(handle, ct.byref(entry)):
            raise ct.WinError(ct.get_last_error())
        rows = {}
        while True:
            rows[entry.pid] = (entry.name.lower(), entry.parent)
            if not kernel.Process32NextW(handle, ct.byref(entry)):
                if ct.get_last_error() != 18:
                    raise ct.WinError(ct.get_last_error())
                return rows
    finally:
        kernel.CloseHandle(handle)


def blockers(ignore=()):
    return [pid for pid, (name, _) in processes().items()
            if name in {"chatgpt.exe", "codex.exe"} and pid not in ignore]


@dataclass(frozen=True)
class Identity:
    pid: int
    born: int

    @classmethod
    def read(cls, pid, image=None):
        handle = kernel.OpenProcess(0x1000 | 0x100000, False, pid)
        if not handle:
            raise ct.WinError(ct.get_last_error())
        try:
            # A handle held by another process can keep an exited PID queryable.
            if kernel.WaitForSingleObject(handle, 0) != 0x102:  # WAIT_TIMEOUT = still running
                raise ProcessLookupError(pid)
            times = [w.FILETIME() for _ in range(4)]
            if not kernel.GetProcessTimes(handle, *(ct.byref(t) for t in times)):
                raise ct.WinError(ct.get_last_error())
            if image:
                name = ct.create_unicode_buffer(32768)
                n = w.DWORD(len(name))
                if not kernel.QueryFullProcessImageNameW(handle, 0, name, ct.byref(n)):
                    raise ct.WinError(ct.get_last_error())
                if Path(name.value) != image:
                    raise ValueError("image_mismatch")
            return cls(pid, (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime)
        finally:
            kernel.CloseHandle(handle)

    def alive(self):
        try:
            return self.read(self.pid) == self
        except OSError:
            return False


def descendant(pid, root, rows):
    seen = set()
    while pid in rows and pid != root:
        if pid in seen:
            return False
        seen.add(pid)
        parent = rows[pid][1]
        if not parent or parent == pid:
            return False
        pid = parent
    return pid == root


def tcp_rows():
    # MIB_TCPTABLE_OWNER_PID, IPv4, TCP_TABLE_OWNER_PID_ALL
    size = w.ULONG()
    buf = None
    for _ in range(5):
        err = iphlp.GetExtendedTcpTable(buf, ct.byref(size), False, socket.AF_INET, 5, 0)
        if err == 122:
            buf = ct.create_string_buffer(size.value + 2048)
            size.value = len(buf)
            continue
        if err:
            raise OSError(err)
        count = w.DWORD.from_buffer(buf).value
        table = ((w.DWORD * 6) * count).from_buffer(buf, 4)
        for state, addr, port, other, remote, pid in table:
            yield state, addr, socket.ntohs(port & 65535), other, socket.ntohs(remote & 65535), pid
        return
    raise OSError("TCP inventory unstable")


LOOPBACK = int.from_bytes(socket.inet_aton("127.0.0.1"), "little")


def owns_listener(port, pid, rows=None):
    listeners = [(ip, p) for state, ip, local, _, _, p in
                 (tcp_rows() if rows is None else rows) if local == port and state == 2]
    return listeners == [(LOOPBACK, pid)]


def peer_owner(source, destination, rows=None):
    hits = [p for state, ip, local, other, remote, p in
            (tcp_rows() if rows is None else rows) if state == 5 and ip == other == LOOPBACK
            and local == source and remote == destination]
    return hits[0] if len(hits) == 1 else None


def system_ps(script):
    exe = Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0/powershell.exe"
    run = subprocess.run([str(exe), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command",
                          "$ErrorActionPreference='Stop';"
                          "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);" + script],
                         stdin=subprocess.DEVNULL, capture_output=True, timeout=18,
                         creationflags=subprocess.CREATE_NO_WINDOW)
    if run.returncode != 0:
        raise RuntimeError("windows_inventory_unavailable")
    return run.stdout.decode("utf-8-sig").strip()


def package():
    data = json.loads(system_ps(
        "$p=Get-AppxPackage -Name OpenAI.Codex;"
        "if(@($p).Count -ne 1){exit 3};"
        "@{root=$p.InstallLocation;version=$p.Version.ToString()}|ConvertTo-Json -Compress"))
    root = Path(data["root"]).resolve(strict=True)
    if not root.name.startswith("OpenAI.Codex_") or not root.name.endswith("__2p2nqsd0c76g0"):
        raise RuntimeError("unexpected_package")
    desktop = root/"app/ChatGPT.exe"
    cli = root/"app/resources/codex.exe"
    if not desktop.is_file() or not cli.is_file():
        raise RuntimeError("missing_binaries")
    if b"CODEX_APP_SERVER_WS_URL" not in (root/"app/resources/app.asar").read_bytes():
        raise RuntimeError("unsupported_desktop")
    return desktop, cli, data["version"]


def native_owners():
    # Only numeric PIDs leave PowerShell. No command lines are logged.
    result = system_ps(
        """Get-CimInstance Win32_Process -Filter "Name = 'codex.exe'" | """
        r"Where-Object { -not $_.CommandLine -or $_.CommandLine -match '\sapp-server(\s|$)' } | "
        "ForEach-Object {$_.ProcessId}")
    return {int(line) for line in result.splitlines()}


def desktop_owners(server_pid):
    """Account for the Desktop browser's own stdio helper only in app-owned mode.

    No exception during preflight or for a standalone server, unknown command
    line, changed executable, external parent, or additional WS listener.
    """
    owners = native_owners()
    if server_pid not in owners or len(owners) == 1:
        return owners
    extra = owners - {server_pid}
    result = system_ps(
        "$serverPid=" + str(int(server_pid)) + ";"
        "$others=@(" + ",".join(str(int(pid)) for pid in extra) + ");" + r"""
        $base=Join-Path $env:LOCALAPPDATA 'OpenAI\Codex'
        foreach ($number in $others) {
            $proc=Get-CimInstance Win32_Process -Filter "ProcessId=$number"
            if (!$proc -or $proc.Name -ne 'codex.exe' -or
                $proc.ExecutablePath -notlike "$base\bin\*\codex.exe" -or
                $proc.CommandLine -notmatch '^\s*("[^"]+codex\.exe"|\S*codex\.exe)\s+app-server\s+--listen\s+stdio://\s*$') { continue }
            $parent=Get-CimInstance Win32_Process -Filter "ProcessId=$($proc.ParentProcessId)"
            if ($parent -and $parent.ParentProcessId -eq $serverPid -and
                $parent.ExecutablePath -like "$base\runtimes\cua_node\*\bin\node_repl.exe" -and
                $parent.CommandLine -match '\s--require-browser-access(\s|$)' -and
                $parent.CreationDate -lt $proc.CreationDate) { $proc.ProcessId }
        }
        """)
    return owners - (extra & {int(line) for line in result.splitlines()})


def elevated():
    return bool(ct.windll.shell32.IsUserAnAdmin())


class BasicLimits(ct.Structure):
    _fields_ = [("process_time", ct.c_int64), ("job_time", ct.c_int64),
                ("flags", w.DWORD), ("minimum", ct.c_size_t), ("maximum", ct.c_size_t),
                ("limit", w.DWORD), ("affinity", ct.c_size_t),
                ("priority", w.DWORD), ("scheduling", w.DWORD)]


class ExtendedLimits(ct.Structure):
    _fields_ = [("basic", BasicLimits), ("io", ct.c_uint64 * 6),
                ("memory", ct.c_size_t * 4)]


class ServerLease:
    """The only job member is the newly created server, never Desktop or other apps."""
    def __init__(self, child):
        kernel.CreateJobObjectW.restype = w.HANDLE
        kernel.SetInformationJobObject.argtypes = [w.HANDLE, ct.c_int, ct.c_void_p, w.DWORD]
        kernel.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
        self.handle = kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise ct.WinError(ct.get_last_error())
        try:
            limits = ExtendedLimits()
            # KILL_ON_JOB_CLOSE + SILENT_BREAKAWAY_OK for child applications.
            limits.basic.flags = 0x2000 | 0x1000
            if not kernel.SetInformationJobObject(self.handle, 9, ct.byref(limits), ct.sizeof(limits)):
                raise ct.WinError(ct.get_last_error())
            if not kernel.AssignProcessToJobObject(self.handle, int(child._handle)):
                raise ct.WinError(ct.get_last_error())
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.handle:
            kernel.CloseHandle(self.handle)
            self.handle = None
