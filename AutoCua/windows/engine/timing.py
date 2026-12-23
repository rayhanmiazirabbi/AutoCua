"""Latency samples on the monotonic high resolution clock (perf_counter_ns)."""
import contextlib
import math
import time


def percentile(values, share):
    """The value at `share` (0..1), interpolated between the two nearest."""
    if not values:
        raise ValueError("no samples")
    ordered = sorted(values)
    at = (len(ordered) - 1) * share
    low, high = math.floor(at), math.ceil(at)
    return ordered[low] + (ordered[high] - ordered[low]) * (at - low)


class Recorder:
    """Named latencies in milliseconds. The first sample of a name is its cold one."""

    def __init__(self):
        self.samples = {}

    def add(self, name, milliseconds):
        self.samples.setdefault(name, []).append(milliseconds)

    @contextlib.contextmanager
    def measure(self, name):
        start = time.perf_counter_ns()
        try:
            yield
        finally:
            self.add(name, (time.perf_counter_ns() - start) / 1e6)

    def summary(self):
        out = {}
        for name, values in self.samples.items():
            warm = values[1:]
            row = {"cold_ms": round(values[0], 3), "warm_samples": len(warm)}
            if warm:
                row.update({f"p{int(s * 100)}_ms": round(percentile(warm, s), 3) for s in (0.5, 0.95, 0.99)})
            out[name] = row
        return out
