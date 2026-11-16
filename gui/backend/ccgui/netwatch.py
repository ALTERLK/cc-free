"""Which outside addresses do the engine's processes connect to? (DESIGN 9r) Used by the engine compatibility check next to
the egress guard's record: the guard sees every connection that goes through HTTPS_PROXY, this sees the ones that do not
(a client that ignores the proxy would connect straight out).

Every `interval` seconds `netstat -ano -p TCP` (and TCPv6) is read; a connection whose remote end is not loopback and
whose process' program file lies inside the engine's folder is recorded. Short connections between two samples can be
missed: the guard's record is the precise part, this is the safety net. Standard library only.

macOS / Linux: `lsof -nP -iTCP` gives the connections (turned into the same rows as netstat's, so one parser serves
both), and a process counts as the engine's when its command line (`ps -o command=`) names a file inside the engine's
folder (the engine may run as a native program or as node + a script)."""
import os
import re
import subprocess
import threading
import time

ROW = re.compile(r"^\s*TCP\s+(\S+)\s+(\S+)\s+(\S+)\s+(\d+)\s*$", re.I)
LOOPBACK = re.compile(r"^(127\.|\[::1\]|\[::\]|0\.0\.0\.0|\*)")


WINDOWS = os.name == "nt"


def image_path(pid):
    """The program file of a process (POSIX: its command line), or None (gone, or not ours to ask)."""
    if not WINDOWS:
        try:
            r = subprocess.run(["ps", "-p", str(int(pid)), "-o", "command="], capture_output=True, text=True,
                               errors="replace", timeout=10)
            return (r.stdout or "").strip() or None
        except (OSError, ValueError, subprocess.SubprocessError):
            return None
    try:
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, int(pid))              # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return None
        try:
            buf = ctypes.create_unicode_buffer(1024)
            n = ctypes.c_ulong(len(buf))
            if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
                return buf.value
            return None
        finally:
            k.CloseHandle(h)
    except Exception:            # noqa: BLE001
        return None


def outside_rows(text):
    """netstat -ano text -> [(remote, state, pid)] for connections whose remote end is not loopback."""
    out = []
    for line in (text or "").splitlines():
        m = ROW.match(line)
        if not m:
            continue
        _local, remote, state, pid = m.groups()
        if LOOPBACK.match(remote) or state.upper() == "LISTENING":
            continue
        out.append((remote, state.upper(), int(pid)))
    return out


def lsof_rows(text):
    """`lsof -nP -iTCP -FpnT` (one field per line: p<pid>, n<local>-><remote>, TST=<state>) -> netstat-style rows
    ("TCP <local> <remote> <STATE> <pid>"), so outside_rows() reads both."""
    rows, pid, name, state = [], None, None, None

    def flush():
        if pid is not None and name:
            local, _, remote = name.partition("->")
            st = state or ("LISTENING" if not remote else "UNKNOWN")
            rows.append("  TCP    %s    %s    %s    %d" % (local, remote or "*:*", "LISTENING" if st == "LISTEN" else st, pid))

    for line in (text or "").splitlines():
        if not line:
            continue
        tag, val = line[0], line[1:]
        if tag == "p":
            flush()
            name, state = None, None
            try:
                pid = int(val)
            except ValueError:
                pid = None
        elif tag == "f":
            flush()
            name, state = None, None
        elif tag == "n":
            name = val
        elif tag == "T" and val.startswith("ST="):
            state = val[3:]
    flush()
    return "\n".join(rows)


def _lsof():
    try:
        r = subprocess.run(["lsof", "-nP", "-iTCP", "-FpnT"], capture_output=True, text=True, timeout=20, errors="replace")
        return lsof_rows(r.stdout)
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _netstat():
    if not WINDOWS:
        return _lsof()
    try:
        r = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, timeout=20,
                           errors="replace", creationflags=0x08000000)
        r6 = subprocess.run(["netstat", "-ano", "-p", "TCPv6"], capture_output=True, text=True, timeout=20,
                            errors="replace", creationflags=0x08000000)
        return (r.stdout or "") + "\n" + (r6.stdout or "")
    except (OSError, subprocess.TimeoutExpired):
        return ""


class Watch:
    """Samples in a thread until stop(). seen: {remote: {"first", "last", "n", "state", "program"}}."""

    def __init__(self, folder, interval=0.5, sample=_netstat, image=image_path):
        self.folder = os.path.normcase(os.path.abspath(folder)) + os.sep
        self.interval = interval
        self.sample = sample
        self.image = image
        self.seen = {}
        self.samples = 0
        self._pids = {}             # pid -> program file (or "" when not ours / gone)
        self._stop = threading.Event()
        self.thread = None

    def _ours(self, pid):
        if pid not in self._pids:
            p = self.image(pid) or ""
            ours = os.path.normcase(p).startswith(self.folder) if WINDOWS else self.folder in p
            self._pids[pid] = p if ours else ""
        return self._pids[pid]

    def once(self):
        now = time.time()
        if self.samples % 20 == 0:
            self._pids.clear()                  # process ids are reused: ask again now and then
        for remote, state, pid in outside_rows(self.sample()):
            prog = self._ours(pid)
            if not prog:
                continue
            r = self.seen.setdefault(remote, {"first": now, "n": 0, "program": os.path.basename(prog.split(" ")[0]) if not WINDOWS else os.path.basename(prog)})
            r["last"], r["state"] = now, state
            r["n"] += 1
        self.samples += 1

    def _run(self):
        while not self._stop.is_set():
            self.once()
            self._stop.wait(self.interval)

    def start(self):
        self.thread = threading.Thread(target=self._run, daemon=True, name="netwatch")
        self.thread.start()
        return self

    def stop(self):
        self._stop.set()
        if self.thread:
            self.thread.join(30)
        return self.seen
