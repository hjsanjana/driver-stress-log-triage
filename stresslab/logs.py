"""Log collection and parsing: Linux kernel ring buffer, systemd journal, Windows Event Log.

Every source is turned into the same record:
    LogEvent(source, ts, level, message, raw)
so classification and storage do not care where an event came from.
"""
from __future__ import annotations

import json
import platform
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

LEVELS = {0: "emerg", 1: "alert", 2: "crit", 3: "err", 4: "warning", 5: "notice", 6: "info", 7: "debug"}
WIN_LEVELS = {1: "crit", 2: "err", 3: "warning", 4: "info", 0: "info", 5: "debug"}


@dataclass
class LogEvent:
    source: str                    # kernel | journal | windows:<channel>
    ts: datetime
    level: str
    message: str
    raw: dict = field(default_factory=dict)


# ----------------------------------------------------------------------------- kernel ring buffer
_DMESG_RE = re.compile(r"^(?:<(?P<prio>\d)>)?\[\s*(?P<sec>\d+\.\d+)\]\s?(?P<msg>.*)$")
_DMESG_ISO = re.compile(r"^(?P<iso>\d{4}-\d\d-\d\dT[\d:,.]+[+-]\d\d:?\d\d)\s+(?P<msg>.*)$")


def guess_kernel_level(msg: str) -> str:
    m = msg.lower()
    if any(k in m for k in ("kernel panic", "bug:", "oops", "general protection")):
        return "crit"
    if any(k in m for k in ("error", "failed", "timed out", "timeout", "call trace")):
        return "err"
    if "warn" in m:
        return "warning"
    return "info"


def parse_dmesg(text: str, boot_time: datetime | None = None) -> list[LogEvent]:
    """Parse `dmesg` / `dmesg -r` / `dmesg --time-format=iso` / serial-console output."""
    boot = boot_time or datetime(1970, 1, 1, tzinfo=timezone.utc)
    out = []
    for line in text.splitlines():
        line = line.rstrip()
        m = _DMESG_RE.match(line)
        if m:
            prio = int(m.group("prio")) if m.group("prio") else None
            msg = m.group("msg")
            lvl = LEVELS.get(prio, guess_kernel_level(msg)) if prio is not None else guess_kernel_level(msg)
            out.append(LogEvent("kernel", boot + timedelta(seconds=float(m.group("sec"))), lvl, msg,
                                {"uptime_s": float(m.group("sec"))}))
            continue
        m = _DMESG_ISO.match(line)
        if m:
            ts = datetime.fromisoformat(m.group("iso").replace(",", "."))
            out.append(LogEvent("kernel", ts, guess_kernel_level(m.group("msg")), m.group("msg"), {}))
    return out


# ----------------------------------------------------------------------------- systemd journal
def parse_journal_json(text: str) -> list[LogEvent]:
    """Parse `journalctl -o json` (one JSON object per line)."""
    out = []
    for line in text.splitlines():
        if not line.strip():
            continue
        j = json.loads(line)
        ts = datetime.fromtimestamp(int(j["__REALTIME_TIMESTAMP"]) / 1e6, tz=timezone.utc)
        msg = j.get("MESSAGE", "")
        if isinstance(msg, list):                      # binary messages arrive as byte arrays
            msg = bytes(msg).decode(errors="replace")
        src = "kernel" if j.get("_TRANSPORT") == "kernel" else "journal"
        out.append(LogEvent(src, ts, LEVELS.get(int(j.get("PRIORITY", 6)), "info"), msg,
                            {k: j[k] for k in ("SYSLOG_IDENTIFIER", "_SYSTEMD_UNIT", "_BOOT_ID", "__CURSOR")
                             if k in j}))
    return out


# ----------------------------------------------------------------------------- Windows Event Log
_NS = {"e": "http://schemas.microsoft.com/win/2004/08/events/event"}


def parse_windows_xml(text: str) -> list[LogEvent]:
    """Parse `wevtutil qe <channel> /f:RenderedXml /e:Events` (or /f:xml) output."""
    text = text.strip()
    if not text.startswith("<Events"):
        text = f"<Events>{text}</Events>"
    root = ET.fromstring(text)
    out = []
    for ev in root.findall("e:Event", _NS):
        sysn = ev.find("e:System", _NS)
        prov = sysn.find("e:Provider", _NS).get("Name", "")
        eid = int(sysn.findtext("e:EventID", "0", _NS))
        level = WIN_LEVELS.get(int(sysn.findtext("e:Level", "4", _NS) or 4), "info")
        ts = datetime.fromisoformat(sysn.find("e:TimeCreated", _NS).get("SystemTime").replace("Z", "+00:00"))
        channel = sysn.findtext("e:Channel", "System", _NS)
        data = {d.get("Name") or f"Data{i}": (d.text or "") for i, d in enumerate(ev.findall("e:EventData/e:Data", _NS))}
        msg = ev.findtext("e:RenderingInfo/e:Message", None, _NS)
        if not msg:
            msg = " ".join(f"{k}={v}" for k, v in data.items())
        out.append(LogEvent(f"windows:{channel}", ts, level, f"{prov} {eid}: {msg}".strip(),
                            {"provider": prov, "event_id": eid, "data": data,
                             "record_id": int(sysn.findtext("e:EventRecordID", "0", _NS))}))
    return out


def parse_windows_json(text: str) -> list[LogEvent]:
    """Parse `Get-WinEvent ... | Select-Object ... | ConvertTo-Json` output."""
    items = json.loads(text)
    if isinstance(items, dict):
        items = [items]
    out = []
    for it in items:
        t = it["TimeCreated"]
        if isinstance(t, str) and t.startswith("/Date("):        # Windows PowerShell 5 serialisation
            ts = datetime.fromtimestamp(int(re.search(r"\d+", t).group()) / 1000, tz=timezone.utc)
        else:
            ts = datetime.fromisoformat(str(t).replace("Z", "+00:00"))
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
        prov, eid = it.get("ProviderName", ""), int(it.get("Id", 0))
        out.append(LogEvent(f"windows:{it.get('LogName', 'System')}", ts,
                            WIN_LEVELS.get(int(it.get("Level", 4)), "info"),
                            f"{prov} {eid}: {it.get('Message') or ''}".strip(),
                            {"provider": prov, "event_id": eid, "record_id": it.get("RecordId")}))
    return out


# ----------------------------------------------------------------------------- live collection
class Collector:
    """Captures the log events produced between mark() and collect()."""

    def __init__(self):
        self.system = platform.system()
        self.available: dict[str, bool] = {}
        self._mark_time = datetime.now(timezone.utc)
        self._dmesg_count = 0

    def _run(self, cmd: list[str]) -> str | None:
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            return r.stdout if r.returncode == 0 else None
        except (OSError, subprocess.TimeoutExpired):
            return None

    def mark(self) -> None:
        self._mark_time = datetime.now(timezone.utc)
        if self.system == "Linux" and shutil.which("dmesg"):
            text = self._run(["dmesg"])
            self.available["dmesg"] = text is not None
            self._dmesg_count = len(text.splitlines()) if text else 0

    def collect(self) -> list[LogEvent]:
        events: list[LogEvent] = []
        if self.system == "Linux":
            if self.available.get("dmesg"):
                text = self._run(["dmesg"]) or ""
                new = "\n".join(text.splitlines()[self._dmesg_count:])
                boot = datetime.now(timezone.utc) - timedelta(seconds=float(open("/proc/uptime").read().split()[0]))
                events += parse_dmesg(new, boot)
            if shutil.which("journalctl"):
                since = self._mark_time.strftime("%Y-%m-%d %H:%M:%S")
                text = self._run(["journalctl", "-o", "json", "--no-pager", "--utc", "--since", since, "-p", "warning"])
                self.available["journalctl"] = text is not None
                if text:
                    events += [e for e in parse_journal_json(text) if e.source != "kernel"]  # kernel already from dmesg
        elif self.system == "Windows":
            since = self._mark_time.strftime("%Y-%m-%dT%H:%M:%S.000Z")
            for ch in ("System", "Application"):
                q = f"*[System[TimeCreated[@SystemTime>='{since}'] and (Level=1 or Level=2 or Level=3)]]"
                text = self._run(["wevtutil", "qe", ch, f"/q:{q}", "/f:RenderedXml", "/e:Events"])
                self.available[f"wevtutil:{ch}"] = text is not None
                if text and "<Event" in text:
                    events += parse_windows_xml(text)
        return events
