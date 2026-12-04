"""Classify log events with YAML rules and reduce messages to stable signatures."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from .logs import LogEvent

_NORMALIZE = [
    (re.compile(r"0x[0-9a-fA-F]+"), "<hex>"),
    (re.compile(r"\b[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]\b"), "<bdf>"),   # PCI address
    (re.compile(r"\b(edu|nvme|sd|eth|enp)\d+\w*"), lambda m: m.group(1) + "<n>"),
    (re.compile(r"\bpid \d+|\bPID: \d+", re.I), "PID <n>"),
    (re.compile(r"\b\d+(\.\d+)?\b"), "<n>"),
    (re.compile(r"\s+"), " "),
]


def signature(message: str) -> str:
    s = message
    for rx, repl in _NORMALIZE:
        s = rx.sub(repl, s)
    return s.strip()[:200]


@dataclass
class Classified:
    event: LogEvent
    rule: str
    category: str
    severity: str
    hang: bool
    signature: str


class Classifier:
    def __init__(self, rules_path: str | Path):
        cfg = yaml.safe_load(Path(rules_path).read_text())
        self.linux = [(r, re.compile(r["match"])) for r in cfg.get("linux", [])]
        self.windows = cfg.get("windows", [])

    def classify(self, e: LogEvent) -> Classified | None:
        """Return the matching rule, or None for events that need no attention."""
        if e.source.startswith("windows"):
            for r in self.windows:
                if e.raw.get("event_id") == r["event_id"] and e.raw.get("provider", "").lower() == r["provider"].lower():
                    if "match" in r and not re.search(r["match"], e.message):
                        continue
                    return Classified(e, r["name"], r["category"], r["severity"], r["hang"],
                                      f"{r['provider']}/{r['event_id']}: {r['name']}")
            if e.level in ("crit", "err"):
                return Classified(e, "unclassified", "other", e.level, False, signature(e.message))
            return None
        for r, rx in self.linux:
            if rx.search(e.message):
                return Classified(e, r["name"], r["category"], r["severity"], r["hang"], signature(e.message))
        if e.level in ("emerg", "alert", "crit", "err"):
            return Classified(e, "unclassified", "other", e.level, False, signature(e.message))
        return None
