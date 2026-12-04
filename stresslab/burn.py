"""Portable self-checking stress kernels (used where native tools are absent, e.g. Windows CI).

  python -m stresslab.burn cpu --seconds 5
  python -m stresslab.burn memory --mb 256 --seconds 5

Both verify their own results: a stress test that cannot detect a wrong
answer only measures heat.
"""
import argparse
import sys
import time

import numpy as np


def cpu(seconds: float) -> int:
    rng = np.random.default_rng(1)
    a = rng.integers(-8, 8, (256, 256)).astype(np.int64)
    b = rng.integers(-8, 8, (256, 256)).astype(np.int64)
    ref = a @ b
    n, end = 0, time.time() + seconds
    while time.time() < end:
        if not np.array_equal(a @ b, ref):
            print(f"cpu: matrix product mismatch after {n} iterations")
            return 1
        n += 1
    print(f"cpu: {n} verified 256x256 int64 matrix products")
    return 0


def memory(mb: int, seconds: float) -> int:
    buf = np.empty(mb * (1 << 20) // 8, dtype=np.uint64)
    idx = np.arange(len(buf), dtype=np.uint64)
    n, end = 0, time.time() + seconds
    while time.time() < end:
        pattern = np.uint64(0x5A5A5A5A5A5A5A5A) ^ np.uint64(n)
        buf[:] = idx ^ pattern                          # address-dependent pattern
        bad = np.flatnonzero(buf != (idx ^ pattern))
        if len(bad):
            print(f"memory: {len(bad)} words wrong in pass {n}, first at index {bad[0]}")
            return 1
        n += 1
    print(f"memory: {n} write/verify passes over {mb} MiB")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("kind", choices=["cpu", "memory"])
    ap.add_argument("--seconds", type=float, default=5)
    ap.add_argument("--mb", type=int, default=128)
    a = ap.parse_args()
    return cpu(a.seconds) if a.kind == "cpu" else memory(a.mb, a.seconds)


if __name__ == "__main__":
    sys.exit(main())
