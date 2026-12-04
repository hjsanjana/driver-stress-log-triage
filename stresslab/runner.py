"""Cross-platform workload execution with a hard timeout on the whole process tree."""
from __future__ import annotations

import os
import platform
import shlex
import signal
import subprocess
import time
from dataclasses import dataclass


@dataclass
class Outcome:
    exit_code: int | None      # None = killed by the watchdog
    timed_out: bool
    duration_s: float
    output: str


def run(cmd: str, timeout_s: float, cwd: str | None = None) -> Outcome:
    """Run a shell command; on timeout kill its entire process tree.

    Linux: new session + killpg. Windows: new process group + taskkill /T,
    because stress tools spawn workers and killing only the parent leaves
    them running and skews the next iteration.
    """
    t0 = time.time()
    windows = platform.system() == "Windows"
    kw = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if windows else {"start_new_session": True}
    args = cmd if windows else ["/bin/sh", "-c", cmd]
    p = subprocess.Popen(args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         errors="replace", shell=windows, **kw)
    try:
        out, _ = p.communicate(timeout=timeout_s)
        return Outcome(p.returncode, False, time.time() - t0, out)
    except subprocess.TimeoutExpired:
        if windows:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
        else:
            os.killpg(p.pid, signal.SIGKILL)
        out, _ = p.communicate()
        return Outcome(None, True, time.time() - t0, out)


def available(cmd: str) -> bool:
    """Is the first word of the command an executable on this host?"""
    import shutil
    first = shlex.split(cmd, posix=platform.system() != "Windows")[0]
    return shutil.which(first) is not None
