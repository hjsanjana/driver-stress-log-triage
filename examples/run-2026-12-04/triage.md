# Stress campaign triage

77 iterations, 9 failing.


## Driver-version regression (Wilson 95 % intervals)

| workload | platform | driver_version | runs | failures | fail_rate | ci_lo | ci_hi | prev_version | verdict |
|---|---|---|---|---|---|---|---|---|---|
| cpu_matrix | linux | n/a | 8 | 0 | 0.000 | 0.000 | 0.324 |  | baseline |
| memory_verify | linux | n/a | 8 | 0 | 0.000 | 0.000 | 0.324 |  | baseline |
| pcie_edu_diag | linux-vm | 1.0 | 30 | 0 | 0.000 | 0.000 | 0.114 |  | baseline |
| pcie_edu_diag | linux-vm | 1.1-rc1 | 30 | 9 | 0.300 | 0.167 | 0.479 | 1.0 | REGRESSION |


## Series behaviour (intermittency)

| workload | platform | driver_version | runs | failures | hangs | fail_rate | flips | longest_fail_streak | mean_iters_between_failures | worst_rolling10 | verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|
| cpu_matrix | linux | n/a | 8 | 0 | 0 | 0.000 | 0 | 0 |  | 0.00 | stable |
| memory_verify | linux | n/a | 8 | 0 | 0 | 0.000 | 0 | 0 |  | 0.00 | stable |
| pcie_edu_diag | linux-vm | 1.0 | 30 | 0 | 0 | 0.000 | 0 | 0 |  | 0.00 | stable |
| pcie_edu_diag | linux-vm | 1.1-rc1 | 30 | 9 | 9 | 0.300 | 12 | 3 | 2.6 | 0.60 | INTERMITTENT HANG |


## Failure signatures

| rank | signature | rule | category | iterations | events | workloads | driver_versions |
|---|---|---|---|---|---|---|---|
| 1 | edu_pci <bdf>: edu<n>: timed out waiting for interrupt (wanted <hex>, saw <hex>) | driver_irq_timeout | driver_timeout | 9 | 11 | pcie_edu_diag | 1.1-rc1 |


## Crash recovery

| workload | platform | driver_version | failures | recovered | not_recovered |
|---|---|---|---|---|---|
| pcie_edu_diag | linux-vm | 1.1-rc1 | 9 | 9 | 0 |


## Coverage

| category | workload | platform | driver_version | executed | passed | failed | skipped | coverage |
|---|---|---|---|---|---|---|---|---|
| cpu | cpu_matrix | linux | n/a | 8 | 8 | 0 | 0 | COVERED |
| cpu | cpu_matrix | windows | n/a | 0 | 0 | 0 | 0 | NOT COVERED |
| gpu | gpu_compute | linux | n/a | 0 | 0 | 0 | 1 | NOT COVERED |
| gpu | gpu_compute | windows | n/a | 0 | 0 | 0 | 0 | NOT COVERED |
| memory | memory_verify | linux | n/a | 8 | 8 | 0 | 0 | COVERED |
| memory | memory_verify | windows | n/a | 0 | 0 | 0 | 0 | NOT COVERED |
| pcie | pcie_edu_diag | linux-vm | 1.0 | 30 | 30 | 0 | 0 | COVERED |
| pcie | pcie_edu_diag | linux-vm | 1.1-rc1 | 30 | 21 | 9 | 0 | FAILING |
