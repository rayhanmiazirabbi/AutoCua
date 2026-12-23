"""Optional continuous observation: a capture worker and a latest frame buffer.

Only the newest frame is kept, so a slow reader never works through old ones.
An unchanged frame does not move the sequence number, so a reader that waits for
`sequence > n` is woken only by something new. The screenshot based interface is
untouched: nothing starts this unless it is asked to.
"""
import logging
import threading
import time
from dataclasses import dataclass

from .monitors import capture as capture_screen
from .verify import changed_box

logger = logging.getLogger(__name__)

RATES = (5, 10, 15, 30)


@dataclass(frozen=True)
class Frame:
    sequence: int
    image: object
    region: tuple          # the changed box; the whole picture for the first
    captured: float        # time.perf_counter() when the capture began

    def crop(self):
        """The changed region alone."""
        return self.image.crop(self.region)


class PerceptionService:
    def __init__(self, fps=10, capture=capture_screen, observe=None, on_error=None):
        """`capture` gives a PIL picture. `observe(frame)`, when given, runs on a worker
        of its own for the newest changed frame (an accessibility scan, say)."""
        if fps not in RATES:
            raise ValueError(f"fps must be one of {RATES}")
        self.fps = fps
        self._capture, self._observe, self._on_error = capture, observe, on_error
        self._frame = None
        self._observation = None          # (frame sequence, what observe gave)
        self._new = threading.Condition()
        self._stop = threading.Event()
        self._threads = []
        self.stats = {"captured": 0, "changed": 0, "errors": 0, "observed": 0}

    def start(self):
        if self._threads:
            return
        self._stop.clear()
        targets = [self._capture_loop] + ([self._observe_loop] if self._observe else [])
        self._threads = [threading.Thread(target=t, name=f"autocua-perception-{i}", daemon=True)
                         for i, t in enumerate(targets)]
        for thread in self._threads:
            thread.start()

    def stop(self, timeout=5.0):
        self._stop.set()
        with self._new:
            self._new.notify_all()
        for thread in self._threads:
            thread.join(timeout)
        self._threads = [t for t in self._threads if t.is_alive()]

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *_):
        self.stop()

    def latest(self, after=0, timeout=None):
        """The newest frame with a sequence above `after`, waiting up to `timeout`; else None."""
        with self._new:
            self._new.wait_for(lambda: self._stop.is_set()
                               or (self._frame is not None and self._frame.sequence > after), timeout)
            frame = self._frame
        return frame if frame is not None and frame.sequence > after else None

    def observation(self):
        """(sequence of the frame it was made from, result), or None."""
        with self._new:
            return self._observation

    def _failed(self, error):
        self.stats["errors"] += 1
        logger.warning("perception: %r", error)
        if self._on_error:
            self._on_error(error)

    def _capture_loop(self):
        period, due = 1.0 / self.fps, time.perf_counter()
        previous = None
        while not self._stop.is_set():
            began = time.perf_counter()
            try:
                image = self._capture()
                self.stats["captured"] += 1
                region = (0, 0) + image.size if previous is None else changed_box(previous, image)
                if region is not None:
                    previous = image
                    self.stats["changed"] += 1
                    with self._new:
                        self._frame = Frame(self.stats["changed"], image, region, began)
                        self._new.notify_all()
            except Exception as e:
                self._failed(e)
            # A capture slower than the period does not queue up the missed ones.
            due = max(due + period, time.perf_counter())
            self._stop.wait(due - time.perf_counter())

    def _observe_loop(self):
        seen = 0
        while not self._stop.is_set():
            frame = self.latest(seen, timeout=0.5)
            if frame is None:
                continue
            seen = frame.sequence
            try:
                result = self._observe(frame)
                with self._new:
                    self._observation = (frame.sequence, result)
                self.stats["observed"] += 1
            except Exception as e:
                self._failed(e)
