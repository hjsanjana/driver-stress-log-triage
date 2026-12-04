"""SQL analytics on a known synthetic campaign (needs PostgreSQL: set STRESSLAB_TEST_DSN)."""
import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from stresslab import harness
from stresslab.classify import Classifier
from stresslab.logs import LogEvent

DSN = os.environ.get("STRESSLAB_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="set STRESSLAB_TEST_DSN to a PostgreSQL database")
RULES = Path(__file__).resolve().parent.parent / "config" / "rules.yaml"

# v1.1-rc1 fails at these iterations (1-based); v1.0 never fails
FAILS = {3, 4, 10, 15, 16, 17, 22, 28}


@pytest.fixture()
def store():
    from stresslab.store import Store
    s = Store(DSN)
    schema = "t_" + uuid.uuid4().hex[:10]
    with s.conn, s.conn.cursor() as c:
        c.execute(f"CREATE SCHEMA {schema}")
        c.execute(f"SET search_path TO {schema}")
    s.init()
    yield s
    with s.conn, s.conn.cursor() as c:
        c.execute(f"DROP SCHEMA {schema} CASCADE")
    s.close()


def populate(store):
    clf = Classifier(RULES)
    rec = harness.Recorder(store)
    rec.begin("synthetic", {"x": 1}, {"hostname": "h", "platform": "linux", "os_release": "Linux 6.8", "cpu": "c"},
              [("cpu_matrix", "linux", "cpu"), ("cpu_matrix", "windows", "cpu"), ("pcie_edu_diag", "linux-vm", "pcie")])
    t = datetime(2026, 12, 1, tzinfo=timezone.utc)
    for seq in range(1, 6):
        rec.iteration({"workload": "cpu_matrix", "platform": "linux", "driver_version": "n/a",
                       "firmware_version": "n/a", "seq": seq, "started_at": t, "duration_s": 4.0,
                       "status": "PASS", "exit_code": 0, "recovered": None, "detail": None}, [])
        t += timedelta(seconds=5)
    for ver in ("1.0", "1.1-rc1"):
        for seq in range(1, 31):
            bad = ver == "1.1-rc1" and seq in FAILS
            ev = [LogEvent("kernel", t, "warning",
                           f"edu_pci 0000:00:03.0: edu0: timed out waiting for interrupt (wanted 0x{seq:x}, saw 0)")]
            cl = [clf.classify(e) for e in ev] if bad else []
            rec.iteration({"workload": "pcie_edu_diag", "platform": "linux-vm", "driver_version": ver,
                           "firmware_version": "n/a", "seq": seq, "started_at": t, "duration_s": 3.0,
                           "status": harness.status_of(1 if bad else 0, False, cl), "exit_code": 1 if bad else 0,
                           "recovered": (seq != 28) if bad else None, "detail": None}, cl)
            t += timedelta(seconds=4)


def test_series_window_functions(store):
    populate(store)
    rows = {r["driver_version"]: r for r in store.query("SELECT * FROM v_series WHERE workload = 'pcie_edu_diag'")}
    rc = rows["1.1-rc1"]
    assert (rc["runs"], rc["failures"], rc["hangs"]) == (30, 8, 8)
    assert rc["flips"] == 10                      # P->F and F->P transitions
    assert rc["longest_fail_streak"] == 3         # iterations 15-17 (gaps and islands)
    assert float(rc["mean_iters_between_failures"]) == pytest.approx(25 / 7, abs=0.05)
    assert rc["verdict"] == "INTERMITTENT HANG"
    assert rows["1.0"]["verdict"] == "stable"


def test_regression_is_statistically_significant(store):
    populate(store)
    rows = {r["driver_version"]: r for r in store.query("SELECT * FROM v_regression WHERE workload = 'pcie_edu_diag'")}
    assert rows["1.0"]["verdict"] == "baseline"
    assert float(rows["1.0"]["ci_hi"]) == pytest.approx(0.114, abs=0.002)
    assert float(rows["1.1-rc1"]["ci_lo"]) == pytest.approx(0.142, abs=0.002)
    assert rows["1.1-rc1"]["verdict"] == "REGRESSION"


def test_signatures_coverage_recovery(store):
    populate(store)
    sig = store.query("SELECT * FROM v_signatures")
    assert len(sig) == 1 and sig[0]["iterations"] == 8 and sig[0]["rule"] == "driver_irq_timeout"
    cov = {(r["workload"], r["platform"]): r["coverage"] for r in store.query("SELECT * FROM v_coverage")}
    assert cov[("cpu_matrix", "windows")] == "NOT COVERED"
    assert cov[("cpu_matrix", "linux")] == "COVERED"
    rec = store.query("SELECT * FROM v_recovery WHERE driver_version = '1.1-rc1'")[0]
    assert (rec["failures"], rec["recovered"], rec["not_recovered"]) == (8, 7, 1)


def test_jsonl_roundtrip(store, tmp_path):
    jl = tmp_path / "r.jsonl"
    rec = harness.Recorder(None, jl)
    rec.begin("win", {}, {"hostname": "w", "platform": "windows", "os_release": "Windows 11", "cpu": "x"},
              [("cpu_matrix", "windows", "cpu")])
    ev = LogEvent("windows:System", datetime(2026, 12, 3, tzinfo=timezone.utc), "warning", "Display 4101: stopped",
                  {"provider": "Display", "event_id": 4101})
    cl = [Classifier(RULES).classify(ev)]
    rec.iteration({"workload": "cpu_matrix", "platform": "windows", "driver_version": "n/a", "firmware_version": "n/a",
                   "seq": 1, "started_at": datetime(2026, 12, 3, tzinfo=timezone.utc), "duration_s": 4.0,
                   "status": "HANG", "exit_code": 1, "recovered": True, "detail": "x"}, cl)
    rec.close()
    assert harness.ingest_jsonl(jl, store, Classifier(RULES)) == 1
    r = store.query("SELECT rule FROM log_events")[0]
    assert r["rule"] == "display_tdr"
