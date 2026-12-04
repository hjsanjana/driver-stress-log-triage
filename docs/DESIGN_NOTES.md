# Design notes and interview walkthrough

## One record shape for every log source

dmesg, the systemd journal and the Windows Event Log look nothing alike, but
triage only needs the same five things from each: source, timestamp, level,
message and the raw fields. Each parser produces that `LogEvent`, so
classification, storage and SQL never branch on the operating system.
Windows rules match **provider + event ID** (stable across locales and
releases). Linux rules match message text, because the kernel has no event
IDs.

## Signatures

The same bug on two devices produces
`edu0: timed out waiting for interrupt (wanted 0x100, saw 0)` and
`edu1: timed out waiting for interrupt (wanted 0x1, saw 0)`. The signature
replaces PCI addresses, device indices, PIDs, hex values and numbers with
placeholders, so these collapse into one row. A failure dashboard should
count distinct bugs, not lines of log.

## HANG vs FAIL vs CRASH

* **CRASH**: the iteration never completed (the VM or host went away), or the
  log shows a panic, oops or bugcheck.
* **HANG**: the workload hit the watchdog timeout, *or* it failed and the log
  for that iteration contains a hang-class event (lost interrupt, soft
  lockup, hung task, GPU or storage reset).
* **FAIL**: a functional failure with no sign that anything stopped
  progressing.

The distinction matters because hangs are the ones that make it out of the
lab as "the machine froze once last week".

## Why window functions?

"Is this driver flaky?" is a question about *sequences*, which plain
aggregates cannot answer:

* `lag(bad)` counts status flips. A test that fails 8 times in a row is
  broken; one that fails 8 times scattered over 30 runs is intermittent.
* **Gaps and islands**: `n - row_number() OVER (PARTITION BY ..., bad)` gives
  every run of identical outcomes its own id. The longest failure island is
  the longest failure streak.
* `lag(n)` over the failing rows gives iterations between failures (a
  per-iteration MTBF).
* `avg(bad) OVER (ROWS BETWEEN 9 PRECEDING AND CURRENT ROW)` is the rolling
  failure rate that the report plots.

## Why Wilson intervals for regressions?

Comparing raw failure rates (0/30 vs 8/30) invites the question "could that
be luck?". The Wilson score interval behaves well at 0 failures, where the
normal approximation collapses to [0, 0]. A version is called a
**regression** only when its lower bound is above the previous version's
upper bound. That is conservative, so a "REGRESSION" verdict means it.

## Coverage from the plan, not the results

A results-only coverage view cannot show what never ran: a missing GPU or an
offline Windows runner simply leaves no rows. The coverage view starts from
the planned catalog and LEFT JOINs results onto it, so unrun cells show up as
**NOT COVERED**. Workloads whose tool is missing are recorded as SKIPPED with
the reason.

## Killing the whole process tree

Stress tools fork workers. Killing only the parent on a timeout leaves
workers burning CPU through the next iteration and skews its result. Linux
starts each workload in a new session and kills the process group. Windows
uses a new process group and `taskkill /T /F`. A test checks that a
backgrounded grandchild does not survive.

## Questions to expect

* *How would you scale this to a lab?* Each host writes JSONL (or straight to
  PostgreSQL); `stresslab ingest` merges them, and `hosts` keeps per-machine
  results apart. Partition `iterations` by month once it gets large.
* *How do you avoid blaming the driver for a bad host?* Group by host as well
  as version. A signature that appears on one machine across all driver
  versions is the machine.
* *Why PostgreSQL and not a log platform?* The questions here are relational
  and sequential (versions, iterations, windows, joins to the plan). SQL
  answers them directly and reproducibly, and the report is just queries.
