"""Child processes on Windows and on macOS / Linux (standard library only).

    spawn_kw(new_group=False) -> keyword arguments for subprocess.Popen / run:
        Windows  creationflags = CREATE_NO_WINDOW (+ CREATE_NEW_PROCESS_GROUP), as cc-free always did
        POSIX    start_new_session=True: the child leads a process group of its own, so kill_tree() can end it and
                 everything it started without touching the backend's own group
    kill_tree(pid)  end a process and everything it started: taskkill /T /F on Windows; on POSIX the child's own process
                    group (SIGTERM, then SIGKILL after `grace` seconds). Only a group the child leads is signalled, never
                    ours: a pid that does not lead its own group gets the signals alone.
    pid_alive(pid)  True while the process exists.

Used by the backend (engine.py, gateway_sup.py, manager.py, engines.py, netwatch.py), gui/launcher.py, gui/testkit and
gui/tools, so all of them stop only what cc-free itself started."""
import os
import signal
import subprocess
import time

WINDOWS = os.name == "nt"
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200


def spawn_kw(new_group=False):
    if WINDOWS:
        return {"creationflags": CREATE_NO_WINDOW | (CREATE_NEW_PROCESS_GROUP if new_group else 0)}
    return {"start_new_session": True}


def run_kw():
    """For short helper commands (subprocess.run): no console window on Windows, nothing special elsewhere."""
    return {"creationflags": CREATE_NO_WINDOW} if WINDOWS else {}


def pid_alive(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if WINDOWS:
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, pid)              # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = ctypes.c_ulong()
            if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                return False
            return code.value == 259                          # STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True                                           # exists, but not ours to signal
    except OSError:
        return False
    return True                                               # (an unreaped child of ours still counts: Popen reaps it)


def _group_alive(pgid):
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def kill_tree(pid, grace=2.0):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return
    if pid <= 0:
        return
    if WINDOWS:
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=15, creationflags=CREATE_NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            pass
        return
    try:
        pgid = os.getpgid(pid)
    except OSError:
        return                                                # already gone
    own = pgid == pid and pgid != os.getpgrp()                # a group the child leads (spawn_kw), never ours

    def send(sig):
        try:
            if own:
                os.killpg(pgid, sig)
            else:
                os.kill(pid, sig)
        except OSError:
            pass

    send(signal.SIGTERM)
    end = time.time() + max(0.0, grace)
    while time.time() < end:
        if not (_group_alive(pgid) if own else pid_alive(pid)):
            return
        time.sleep(0.05)
    send(signal.SIGKILL)
