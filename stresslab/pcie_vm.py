"""PCIe stress workload: the edu driver from linux-pcie-driver-diagnostics, in QEMU.

The driver repository provides the kernel, the module, the static diagnostic
binary and the initramfs builder; this module boots them with
guest/stress_init and turns the serial console into per-iteration results
(status, duration, recovery, and the kernel log of that iteration).
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .logs import LogEvent, parse_dmesg

ROOT = Path(__file__).resolve().parent.parent


def build_initramfs(driver_repo: Path, out: Path) -> Path:
    for f in ("build/kernel/vmlinuz", "build/edu_diag", "driver/edu_pci.ko"):
        if not (driver_repo / f).exists():
            raise FileNotFoundError(f"{driver_repo / f} missing - run 'make' in {driver_repo}")
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["python3", str(driver_repo / "scripts" / "mkinitramfs.py"), str(out),
                    "--init", str(ROOT / "guest" / "stress_init"),
                    "--file", f"/bin/busybox={shutil.which('busybox')}",
                    "--file", f"/bin/edu_diag={driver_repo / 'build' / 'edu_diag'}",
                    "--file", f"/lib/edu_pci.ko={driver_repo / 'driver' / 'edu_pci.ko'}"],
                   check=True, capture_output=True)
    return out


def run(driver_repo: Path, initrd: Path, iterations: int, drop_irq_ppm: int, seed: int,
        log_path: Path, timeout_s: float | None = None) -> list[dict]:
    """Boot the VM once and return one dict per guest iteration."""
    accel = "kvm" if os.access("/dev/kvm", os.R_OK | os.W_OK) else "tcg"
    cmd = ["qemu-system-x86_64", "-machine", "q35", "-accel", accel, "-cpu", "max", "-m", "512M",
           "-smp", "2", "-nographic", "-no-reboot", "-serial", "mon:stdio",
           "-kernel", str(driver_repo / "build" / "kernel" / "vmlinuz"), "-initrd", str(initrd),
           "-append", f"console=ttyS0 loglevel=3 panic=-1 stress_iters={iterations} "
                      f"stress_ppm={drop_irq_ppm} stress_seed={seed}",
           "-device", "edu"]
    timeout_s = timeout_s or 60 + 40 * iterations
    boot_wall = datetime.now(timezone.utc)
    iters: dict[int, dict] = {}
    current = None
    log_path.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    with open(log_path, "w") as log, subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                                      stdin=subprocess.DEVNULL, text=True, errors="replace") as p:
        for line in p.stdout:
            log.write(line)
            line = line.rstrip("\r\n")
            parts = line.split(" ", 2)
            tag = parts[0]
            if tag == "STRESS-BEGIN":
                i = int(parts[1])
                current = iters[i] = {"seq": i, "t_begin": float(parts[2]), "dmesg": [], "fail_detail": None,
                                      "exit_code": None, "recovered": None, "complete": False}
            elif tag == "STRESS-FAILDETAIL" and current:
                current["fail_detail"] = parts[2] if len(parts) > 2 else ""
            elif tag == "STRESS-DMESG" and current:
                current["dmesg"].append(parts[2] if len(parts) > 2 else "")
            elif tag == "STRESS-END" and current:
                f = line.split()
                current.update(exit_code=int(f[2]), t_end=float(f[3]), complete=True,
                               recovered=(None if len(f) < 5 else f[4] == "1"))
                current = None
            elif re.search(r"Kernel panic|BUG: unable|general protection fault", line) and current:
                current["dmesg"].append(line)                 # crash output lands on the console
            if time.time() - t0 > timeout_s:
                p.kill()
                break
        if p.poll() is None:
            p.kill()

    out = []
    for i in sorted(iters):
        it = iters[i]
        events: list[LogEvent] = parse_dmesg("\n".join(it["dmesg"]), boot_wall)
        out.append({
            "seq": i,
            "started_at": boot_wall + timedelta(seconds=it["t_begin"]),
            "duration_s": (it.get("t_end", it["t_begin"]) - it["t_begin"]),
            "exit_code": it["exit_code"],
            "complete": it["complete"],
            "recovered": it["recovered"],
            "detail": it["fail_detail"],
            "events": events,
        })
    return out
