"""Parsers and classification against recorded log formats."""
import platform
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from stresslab import logs, runner
from stresslab.classify import Classifier, signature

FIX = Path(__file__).parent / "fixtures"
RULES = Path(__file__).resolve().parent.parent / "config" / "rules.yaml"


@pytest.fixture(scope="module")
def clf():
    return Classifier(RULES)


def test_dmesg_raw_priorities_and_timestamps():
    boot = datetime(2026, 12, 3, 20, 0, tzinfo=timezone.utc)
    ev = logs.parse_dmesg((FIX / "dmesg_raw.txt").read_text(), boot)
    assert len(ev) == 12
    assert ev[0].level == "info" and ev[8].level == "emerg"
    assert (ev[3].ts - boot).total_seconds() == pytest.approx(131.554201)


def test_dmesg_classification(clf):
    ev = logs.parse_dmesg((FIX / "dmesg_raw.txt").read_text())
    hits = {c.rule for c in (clf.classify(e) for e in ev) if c}
    assert {"driver_irq_timeout", "pcie_aer_corrected", "hung_task", "soft_lockup",
            "kernel_warning", "kernel_oops", "module_taint"} <= hits
    assert clf.classify(ev[-1]) is None          # routine systemd message


def test_signatures_group_the_same_bug():
    a = "edu_pci 0000:00:03.0: edu0: timed out waiting for interrupt (wanted 0x100, saw 0)"
    b = "edu_pci 0000:00:04.0: edu1: timed out waiting for interrupt (wanted 0x1, saw 0)"
    assert signature(a) == signature(b)
    assert signature(a) != signature("nvme nvme0: I/O 123 QID 4 timeout, aborting")


def test_journal_json(clf):
    ev = logs.parse_journal_json((FIX / "journal.jsonl").read_text())
    assert [e.source for e in ev] == ["kernel", "journal", "journal", "journal"]
    assert ev[3].message.startswith("Out of memory")          # byte-array MESSAGE decoded
    assert ev[1].raw["_SYSTEMD_UNIT"] == "fwupd.service"
    rules = [clf.classify(e).rule if clf.classify(e) else None for e in ev]
    assert rules == ["nvme_timeout", "unclassified", None, "oom_kill"]


def test_windows_rendered_xml(clf):
    ev = logs.parse_windows_xml((FIX / "windows_system.xml").read_text())
    assert len(ev) == 5
    assert ev[0].raw["event_id"] == 41 and ev[0].level == "crit"
    assert ev[0].ts == datetime(2026, 12, 3, 21, 14, 7, 512334, tzinfo=timezone.utc)
    assert ev[1].raw["data"]["ErrorType"] == "Bus/Interconnect Error"
    rules = [c.rule if c else None for c in (clf.classify(e) for e in ev)]
    assert rules == ["unexpected_shutdown", "whea_corrected", "display_tdr", "disk_retry", None]


def test_windows_powershell_json(clf):
    ev = logs.parse_windows_json((FIX / "windows_getwinevent.json").read_text())
    assert ev[0].ts.year == 2025 or ev[0].ts.year == 2026
    assert [clf.classify(e).rule for e in ev] == ["bugcheck", "storport_reset"]


@pytest.mark.skipif(platform.system() != "Linux", reason="process-group semantics")
def test_runner_kills_the_whole_process_tree(tmp_path):
    marker = tmp_path / "child_alive"
    t0 = time.time()
    o = runner.run(f"(sleep 3; touch {marker}) & sleep 30", timeout_s=1.0)
    assert o.timed_out and o.exit_code is None and time.time() - t0 < 5
    time.sleep(3)
    assert not marker.exists(), "background child survived the timeout"
