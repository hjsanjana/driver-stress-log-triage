# stresslab: driver stress testing with PostgreSQL log triage

[![ci](https://github.com/hjsanjana/driver-stress-log-triage/actions/workflows/ci.yml/badge.svg)](https://github.com/hjsanjana/driver-stress-log-triage/actions/workflows/ci.yml)
![python](https://img.shields.io/badge/python-3.10%2B-blue)
![db](https://img.shields.io/badge/PostgreSQL-13%2B-336791)

A cross-platform Python harness that runs repeatable stress workloads (CPU,
memory, GPU, and a PCIe driver inside a VM). It collects the kernel and
system logs from each iteration (**dmesg, `journalctl`, Windows Event Log**),
classifies them, and stores everything in **PostgreSQL**. SQL views built
on window functions then answer the triage questions: what is flaky, what
regressed, which signatures matter, what was never covered, and did the
system recover.

## A real run

The PCIe workload boots the [edu driver](https://github.com/hjsanjana/linux-pcie-driver-diagnostics)
in QEMU and runs its diagnostics 30 times per driver version. "1.1-rc1" is
the same driver with its fault-injection knob losing 0.3 % of completion
interrupts: a controlled stand-in for an intermittent driver regression.

```
$ stresslab run config/plan.yaml --db postgresql://stress:stress@127.0.0.1/stresslab --reset
cpu_matrix         {'PASS': 8}
memory_verify      {'PASS': 8}
gpu_compute        SKIPPED ('gpu_burn' not available on this host)
pcie_edu_diag      driver 1.0      {'PASS': 30}
pcie_edu_diag      driver 1.1-rc1  {'PASS': 21, 'HANG': 9}
```

What the database concluded (from [`examples/run-2026-12-04/triage.md`](examples/run-2026-12-04/triage.md)):

| | driver 1.0 | driver 1.1-rc1 |
|---|---|---|
| failure rate (Wilson 95 % CI) | 0/30 [0.000, 0.114] | 9/30 [0.167, 0.479] → **REGRESSION** |
| verdict from the sequence | stable | **INTERMITTENT HANG**: 12 pass/fail flips, longest streak 3, a failure every 2.6 iterations on average |
| crash recovery (driver reload + re-test) | - | 9/9 recovered |

* **One root cause, four symptoms.** The 9 hangs surfaced in four different
  checks (factorial, DMA, interrupts, concurrency). Grouped by the failing
  check they look like four bugs. Grouped by the kernel-log signature
  (`edu_pci <bdf>: edu<n>: timed out waiting for interrupt (wanted <hex>, saw <hex>)`)
  they are one.
* **What was never tested.** The coverage view starts from the *plan*, so the
  Windows workloads and the GPU workload (no GPU on this host) show up as
  **NOT COVERED** instead of quietly missing.

## Architecture

```
config/plan.yaml ──► harness ──► runner (timeout kills the whole process tree, Linux + Windows)
                        │            └─ workloads: stress-ng / portable self-checking kernels /
                        │               edu PCIe driver in QEMU (guest/stress_init)
                        ├──► logs: dmesg (raw, priorities) · journalctl -o json ·
                        │          wevtutil RenderedXml · Get-WinEvent JSON  ──► LogEvent
                        ├──► classify: config/rules.yaml → rule, category, severity, hang?, signature
                        └──► store: PostgreSQL (hosts, campaigns, workloads, iterations, log_events)
                                 and/or JSONL (Windows / offline runners → `stresslab ingest`)
                                          │
                     SQL views: v_coverage · v_signatures · v_series · v_regression · v_recovery
                                          │
                                 report: triage.md + triage.html (rolling failure-rate chart)
```

### The SQL (`stresslab/sql/analytics.sql`)

| View | Technique |
|---|---|
| `v_series` | `lag()` for pass/fail flips; **gaps-and-islands** (`n - row_number() OVER (PARTITION BY ..., bad)`) for the longest failure streak; `lag()` over failing rows for iterations between failures; `avg() OVER (ROWS BETWEEN 9 PRECEDING AND CURRENT ROW)` rolling failure rate |
| `v_regression` | per-version failure rate with **Wilson score 95 % intervals**; `lag()` over versions in first-seen order; a regression only when the new lower bound clears the previous upper bound |
| `v_signatures` | `rank() OVER (ORDER BY iterations DESC)`, with affected workloads and versions via `array_agg(DISTINCT ...)` |
| `v_coverage` | planned workload × platform × version, `LEFT JOIN` results, `count() FILTER (WHERE ...)` |
| `v_recovery` | failures vs successful recovery checks |

### Classification (`config/rules.yaml`)

Linux: panic, oops, kernel WARNING, soft lockup, hung task, RCU stall,
driver interrupt timeouts, NVMe timeouts, GPU hangs, PCIe AER
corrected/uncorrected, link down, MCE, EDAC, OOM kills, probe failures.
Windows (provider + event ID): Kernel-Power 41, bugcheck 1001, display TDR
4101, nvlddmkm 13, WHEA 17/18/19, disk 153, storahci 129, SCM 7026,
application crashes. Hang-class rules turn a failing iteration into a HANG.

## Running it

```bash
pip install -e .[test]
# PostgreSQL: any 13+ server, e.g.
#   docker run -e POSTGRES_USER=stress -e POSTGRES_PASSWORD=stress -e POSTGRES_DB=stresslab -p 5432:5432 postgres:16
export DSN=postgresql://stress:stress@127.0.0.1/stresslab

STRESSLAB_TEST_DSN=$DSN pytest -q          # 11 tests: parsers, rules, runner, SQL on a known campaign
stresslab run config/plan.yaml --db $DSN --reset --only cpu_matrix,memory_verify,gpu_compute
stresslab run config/plan.yaml --db $DSN --reset   # + PCIe series (needs ../linux-pcie-driver-diagnostics built; ~6 min without KVM)
stresslab report --db $DSN --out results
stresslab parse --windows-xml System.xml   # triage a single log export
```

On Windows: `stresslab run config/plan.yaml --jsonl win.jsonl`, then
`stresslab ingest win.jsonl --db $DSN` on any machine with database access.

## Status of each platform path

| Path | Status |
|---|---|
| Linux host workloads, dmesg + journal collection, PostgreSQL, SQL views | run in this repo's results and in CI |
| PCIe driver workload in QEMU | the results above |
| Windows Event Log parsing (`wevtutil` XML, `Get-WinEvent` JSON) | unit-tested against recorded-format fixtures |
| Live Windows execution (process-group kill, `wevtutil` collection) | runs in a `windows-latest` CI job marked experimental; not yet exercised on a Windows lab machine |

## License

MIT
