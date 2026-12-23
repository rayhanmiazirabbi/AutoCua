"""Whether an action did what it was meant to, apart from whether its input was sent.

Three verdicts:
    "verified"     the expected result was observed
    "not_verified" it was not observed in time
    "unknown"      nothing could be observed (no check was possible)
A changed screen alone is evidence that something happened, not that the task
succeeded, so it is reported as "changed", never as "verified".
"""
import time
from dataclasses import dataclass

from PIL import ImageChops


@dataclass
class Verdict:
    status: str
    detail: str
    seconds: float = 0.0


def changed_box(before, after, threshold=16):
    """The box (left, top, right, bottom) of the pixels that differ, or None."""
    if before.size != after.size:
        return (0, 0) + after.size
    difference = ImageChops.difference(before.convert("L"), after.convert("L"))
    return difference.point(lambda v: 255 if v > threshold else 0).getbbox()


def wait_for(check, timeout=1.5, interval=0.03):
    """Call `check` until it gives true, or the time runs out."""
    start = time.perf_counter()
    while True:
        try:
            met = bool(check())
        except Exception as e:
            return Verdict("unknown", f"could not observe: {e}", time.perf_counter() - start)
        elapsed = time.perf_counter() - start
        if met:
            return Verdict("verified", "expected result observed", elapsed)
        if elapsed >= timeout:
            return Verdict("not_verified", f"not observed in {timeout:.1f}s", elapsed)
        time.sleep(interval)


def wait_for_text(read, expected, timeout=1.5):
    """Verify a text field: `read` gives its text now. Line endings are not compared. An empty `expected`
    means an empty field."""
    def plain(text):
        return (text or "").replace("\r\n", "\n").replace("\r", "\n")

    if not expected:
        return wait_for(lambda: not plain(read()).strip("\n"), timeout)
    return wait_for(lambda: plain(expected) in plain(read()), timeout)


def element_text(element):
    """The text a UI Automation element (a pywinauto wrapper) holds now: its Value, else its
    Text. Raises when it offers neither, so a check of it says "unknown"."""
    try:
        return element.iface_value.CurrentValue
    except Exception:
        return element.iface_text.DocumentRange.GetText(-1)


def wait_for_change(capture, before, timeout=1.5, interval=0.03):
    """Watch for the picture to differ from `before`: "changed" or "not_verified"."""
    verdict = wait_for(lambda: changed_box(before, capture()) is not None, timeout, interval)
    if verdict.status == "verified":
        return Verdict("changed", "the screen changed; the task's result was not checked", verdict.seconds)
    return verdict
