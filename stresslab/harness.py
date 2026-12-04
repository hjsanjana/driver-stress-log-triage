"""Run a stress plan: host workloads (CPU, memory, GPU) and VM workloads (PCIe driver).

Results go to PostgreSQL and/or a JSONL file. JSONL is what a Windows (or
air-gapped) runner produces; `stresslab ingest` loads it into the same
database, so every platform lands in one store.
"""
from __future__ import annotations

import json
import platform
import socket
from datetime import datetime, timezone
from pathlib import Path

from . import pcie_vm, runner
from .classify import Classified, Classifier
from .logs import Collector, LogEvent


def host_platform() -> str:
    return {"Linux": "linux", "Windows": "windows"}.get(platform.system(), platform.system().lower())


def host_info() -> dict:
    cpu = platform.processor() or platform.machine()
    try:
        for line in open("/proc/cpuinfo"):
            if line.startswith("model name"):
                cpu = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    return {"hostname": socket.gethostname(), "platform": host_platform(),
            "os_release": f"{platform.system()} {platform.release()}", "cpu": cpu}


def status_of(exit_code: int | None, timed_out: bool, classified: list[Classified], complete: bool = True) -> str:
    if not complete:
        return "CRASH"
    if any(c.category == "crash" for c in classified):
        return "CRASH"
    if timed_out:
        return "HANG"
    if exit_code == 0:
        return "PASS"
    return "HANG" if any(c.hang for c in classified) else "FAIL"


class Recorder:
    """Writes iterations to the database and/or a JSONL file."""

    def __init__(self, store=None, jsonl: Path | None = None):
        self.store = store
        self.fh = open(jsonl, "a") if jsonl else None
        self.campaign_id = self.host_id = None

    def begin(self, name: str, plan: dict, host: dict, catalog: list[tuple]) -> None:
        if self.store:
            self.host_id = self.store.host(**host)
            self.campaign_id = self.store.campaign(name, plan)
            self.store.workloads(catalog)
        if self.fh:
            self.fh.write(json.dumps({"type": "campaign", "name": name, "plan": plan, "host": host,
                                      "catalog": catalog}) + "\n")

    def iteration(self, row: dict, classified: list[Classified]) -> None:
        if self.store:
            self.store.iteration({**row, "campaign_id": self.campaign_id, "host_id": self.host_id}, classified)
        if self.fh:
            self.fh.write(json.dumps({"type": "iteration", **row, "started_at": row["started_at"].isoformat(),
                                      "events": [{"source": c.event.source, "ts": c.event.ts.isoformat(),
                                                  "level": c.event.level, "message": c.event.message,
                                                  "raw": c.event.raw} for c in classified]}, default=str) + "\n")
            self.fh.flush()

    def close(self) -> None:
        if self.fh:
            self.fh.close()


def catalog_rows(plan: dict) -> list[tuple]:
    rows = []
    for name, w in plan.get("host_workloads", {}).items():
        for plat in ("linux", "windows"):
            if plat in w:
                rows.append((name, plat, w["category"]))
    for name, w in plan.get("vm_workloads", {}).items():
        rows.append((name, "linux-vm", w["category"]))
    return rows


def run_plan(plan: dict, rec: Recorder, classifier: Classifier, out_dir: Path,
             only: set[str] | None = None, progress=print) -> None:
    host = host_info()
    plat = host["platform"]
    rec.begin(plan.get("campaign", "stress"), plan, host, catalog_rows(plan))
    collector = Collector()

    # ---------------------------------------------------------------- host workloads
    for name, w in plan.get("host_workloads", {}).items():
        if only and name not in only:
            continue
        cmd = w.get(plat)
        base = {"workload": name, "platform": plat, "driver_version": w.get("driver_version", "n/a"),
                "firmware_version": w.get("firmware_version", "n/a")}
        if not cmd or not runner.available(cmd):
            why = f"no command for {plat}" if not cmd else f"'{cmd.split()[0]}' not available on this host"
            rec.iteration({**base, "seq": 1, "started_at": datetime.now(timezone.utc), "duration_s": 0.0,
                           "status": "SKIPPED", "exit_code": None, "recovered": None, "detail": why}, [])
            progress(f"{name:18s} SKIPPED ({why})")
            continue
        counts: dict[str, int] = {}
        for seq in range(1, w.get("iterations", 5) + 1):
            collector.mark()
            started = datetime.now(timezone.utc)
            o = runner.run(cmd, w.get("timeout_s", 120))
            events: list[LogEvent] = collector.collect()
            cl = [c for c in (classifier.classify(e) for e in events) if c]
            st = status_of(o.exit_code, o.timed_out, cl)
            counts[st] = counts.get(st, 0) + 1
            detail = None if st == "PASS" else (o.output.strip().splitlines() or [""])[-1][:300]
            rec.iteration({**base, "seq": seq, "started_at": started, "duration_s": o.duration_s, "status": st,
                           "exit_code": o.exit_code, "recovered": None, "detail": detail}, cl)
        progress(f"{name:18s} {counts}")
    if collector.available:
        progress(f"host log sources: {collector.available}")

    # ---------------------------------------------------------------- VM workloads
    for name, w in plan.get("vm_workloads", {}).items():
        if only and name not in only:
            continue
        repo = (Path(plan["_plan_dir"]) / w["driver_repo"]).resolve()
        initrd = pcie_vm.build_initramfs(repo, out_dir / "stress-initramfs.cpio.gz")
        for version, params in w["driver_versions"].items():
            results = pcie_vm.run(repo, initrd, w.get("iterations", 10), params.get("drop_irq_ppm", 0),
                                  w.get("seed", 1), out_dir / f"{name}-{version}.serial.log")
            counts = {}
            for r in results:
                cl = [c for c in (classifier.classify(e) for e in r["events"]) if c]
                st = status_of(r["exit_code"], False, cl, r["complete"])
                counts[st] = counts.get(st, 0) + 1
                rec.iteration({"workload": name, "platform": "linux-vm", "driver_version": version,
                               "firmware_version": w.get("firmware_version", "n/a"), "seq": r["seq"],
                               "started_at": r["started_at"], "duration_s": r["duration_s"], "status": st,
                               "exit_code": r["exit_code"], "recovered": r["recovered"],
                               "detail": r["detail"]}, cl)
            progress(f"{name:18s} driver {version:8s} {counts}")


def ingest_jsonl(path: Path, store, classifier: Classifier) -> int:
    """Load a JSONL results file (e.g. from a Windows runner) into the database."""
    rec = Recorder(store)
    n = 0
    for line in open(path):
        obj = json.loads(line)
        if obj["type"] == "campaign":
            rec.begin(obj["name"], obj["plan"], obj["host"], [tuple(r) for r in obj["catalog"]])
        else:
            events = [LogEvent(e["source"], datetime.fromisoformat(e["ts"]), e["level"], e["message"], e["raw"])
                      for e in obj.pop("events")]
            cl = [c for c in (classifier.classify(e) for e in events) if c]
            row = {k: obj[k] for k in ("workload", "platform", "driver_version", "firmware_version", "seq",
                                       "duration_s", "status", "exit_code", "recovered", "detail")}
            row["started_at"] = datetime.fromisoformat(obj["started_at"])
            rec.iteration(row, cl)
            n += 1
    return n
