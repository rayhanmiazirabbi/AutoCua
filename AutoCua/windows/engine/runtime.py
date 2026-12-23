"""A runtime that stays on: capture, OCR, accessibility scans and actions, each on a thread of its own.

    capture   waits for Windows to say something changed and notes what. It keeps the newest picture only, in the
              graphics card's memory where the way of capture allows it, and never waits for any of the others.
    workers   OCR, a scan, or whatever is added with add_worker. One starts when enough of the screen has
              changed since its last run and the change has settled, on the newest picture. What came in between
              is one change: there is no queue.
    actions   one at a time, in order (act). They wait for no picture and no worker.

A picture leaves the graphics card, and is encoded, only when somebody asks for it, and on their thread.
Nothing starts this by itself.
"""
import collections
import io
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import capture

logger = logging.getLogger(__name__)

TILE = 32
POLL_MS = 10            # how long a request for the picture can wait for the capture thread


def tiles_of(rects):
    """The TILE squares that rectangles touch."""
    return {(x, y) for left, top, right, bottom in rects
            for x in range(left // TILE, (right - 1) // TILE + 1)
            for y in range(top // TILE, (bottom - 1) // TILE + 1)}


class _Worker:
    def __init__(self, name, work, min_tiles, settle, max_wait, min_interval):
        self.name, self.work = name, work
        self.min_tiles, self.settle, self.max_wait, self.min_interval = min_tiles, settle, max_wait, min_interval
        self.tiles, self.first, self.last = None, 0.0, 0.0      # None: everything is new to it
        self.result = None              # {"sequence", "result", "started", "seconds"}
        self.runs, self.skipped, self.errors, self.last_error = 0, 0, 0, None
        self.thread = None


class Runtime:
    def __init__(self, place=None, backend=None, fps=None):
        """`place`: a monitor's (left, top, right, bottom), the primary one when None. `fps`: at most so many
        pictures a second; None takes each as it comes."""
        self.place = tuple(place or capture.primary_place())
        self.fps, self._ways = fps, (backend,) if backend else capture.BACKENDS
        self.backend = None
        self._session = None
        self._changed = threading.Condition()
        self._stop = threading.Event()
        self._workers, self._thread, self._actions = {}, None, None
        self._news = None               # the newest change, without its picture
        self.history = collections.deque(maxlen=1200)   # (when it was shown, sequence, rects) of the last changes
        self._wanted, self._pixels = 0, (0, 0, None, None)       # requests; (request served, sequence, bytes, size)
        self.stats = {"changes": 0, "windows_frames": 0, "errors": 0, "actions": 0}

    # ---- life

    def add_worker(self, name, work, min_tiles=8, settle=0.12, max_wait=1.0, min_interval=0.0):
        """`work(picture, sequence)` runs on the newest picture once at least `min_tiles` squares of 32 pixels have
        changed (a blinking cursor is fewer) and nothing has for `settle` seconds, or `max_wait` have gone by."""
        worker = _Worker(name, work, min_tiles, settle, max_wait, min_interval)
        self._workers[name] = worker
        if self._thread is not None:
            self._start_worker(worker)
        return self

    def start(self):
        if self._thread is not None:
            return self
        self._stop.clear()
        if capture.lent(self.place) is not None and capture.lent(self.place) is _shared:
            end_shared()        # Windows lets a program duplicate a monitor once: who shared it goes on with this one
        capture.lend(self.place, self)          # grab() of this monitor is answered from here from now on
        try:
            self._open()
        except OSError:
            capture.lend(self.place, None)
            raise
        self._actions = ThreadPoolExecutor(1, thread_name_prefix="autocua-actions")
        self._thread = threading.Thread(target=self._capture_loop, name="autocua-capture", daemon=True)
        self._thread.start()
        for worker in self._workers.values():
            self._start_worker(worker)
        return self

    def stop(self, timeout=5.0):
        self._stop.set()
        with self._changed:
            self._changed.notify_all()
        threads = [self._thread] + [w.thread for w in self._workers.values()]
        for thread in threads:
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout)
        if self._actions is not None:
            self._actions.shutdown(wait=False, cancel_futures=True)
        self._thread = self._actions = None
        capture.lend(self.place, None)
        if self._session is not None:
            self._session.close()
            self._session = None

    __enter__ = start

    def __exit__(self, *_):
        self.stop()

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def _open(self):
        why = []
        for way in self._ways:
            try:
                self._session, self.backend = capture.open_capture(way, self.place), way
                return
            except OSError as e:
                why.append(f"{way}: {e}")
        raise OSError("no way of capture works here: " + "; ".join(why))

    # ---- capture

    def _capture_loop(self):
        due = 0.0
        while not self._stop.is_set():
            try:
                if self._session is None:
                    self._open()
                news = self._session.acquire(POLL_MS, read=False)
                if news is not None:
                    self._note(news)
                if self._wanted > self._pixels[0]:
                    asked = self._wanted
                    pixels = self._session.pixels()
                    with self._changed:
                        self._pixels = (asked, self._session.sequence, pixels, self._session.size)
                        self._changed.notify_all()
                if self.fps and news is not None:
                    due = max(due + 1.0 / self.fps, time.perf_counter())
                    while not self._stop.is_set() and self._wanted <= self._pixels[0]:
                        left = due - time.perf_counter()
                        if left <= 0:
                            break
                        self._stop.wait(min(left, POLL_MS / 1000))
            except OSError as e:        # the lock screen, a UAC prompt, another resolution: a new session, soon
                self.stats["errors"] += 1
                logger.info("runtime: capture lost: %s", e)
                if self._session is not None:
                    self._session.close()
                    self._session = None
                self._stop.wait(0.5)

    def _note(self, news):
        tiles, now = tiles_of(news["rects"]), time.monotonic()
        with self._changed:
            self._news = news
            shown = (news.get("presented_ns") or 0) / 1e9       # of perf_counter's clock
            self.history.append((shown or time.perf_counter(), news["sequence"], news["rects"]))
            self.stats["changes"] += 1
            self.stats["windows_frames"] += news["frames"]
            for worker in self._workers.values():
                if worker.tiles is not None:
                    if not worker.tiles:
                        worker.first = now
                    worker.tiles |= tiles
                    worker.skipped += 1
                worker.last = now
            self._changed.notify_all()

    @property
    def sequence(self):
        return self._news["sequence"] if self._news else 0

    def latest(self):
        """The newest change: sequence, rects, moves, presented_ns and the rest (capture.rs acquire)."""
        return self._news

    def changes(self, since):
        """[(when, sequence, rects)] of the changes shown from `since` (time.perf_counter()) on, as far back as is kept."""
        with self._changed:
            return [c for c in self.history if c[0] >= since]

    def wait_change(self, after, timeout=1.0):
        """The newest change once there is one after sequence `after`; None when the time runs out."""
        with self._changed:
            self._changed.wait_for(lambda: self._stop.is_set() or self.sequence > after, timeout)
            return self._news if self.sequence > after else None

    def picture(self, timeout=2.0):
        """(the picture as it is now, its sequence). It is made on the calling thread; the capture only hands
        over the pixels."""
        with self._changed:
            self._wanted += 1
            mine = self._wanted
            if not self._changed.wait_for(lambda: self._stop.is_set() or self._pixels[0] >= mine, timeout) \
                    or self._pixels[0] < mine:
                raise OSError("the runtime gave no picture")
            _, sequence, pixels, size = self._pixels
        return capture.to_image(pixels, size), sequence

    def jpeg(self, quality=85):
        """(the picture as JPEG bytes, its sequence)."""
        picture, sequence = self.picture()
        out = io.BytesIO()
        picture.save(out, format="JPEG", quality=quality)
        return out.getvalue(), sequence

    # ---- workers

    def _start_worker(self, worker):
        worker.thread = threading.Thread(target=self._work_loop, args=(worker,),
                                         name=f"autocua-{worker.name}", daemon=True)
        worker.thread.start()

    def _due(self, worker):
        """Seconds until it should run: 0 for now, None for nothing to do."""
        if self._news is None:
            return None
        if worker.tiles is None:
            return 0.0
        if len(worker.tiles) < worker.min_tiles:
            return None
        now = time.monotonic()
        ready = min(worker.last + worker.settle, worker.first + worker.max_wait)
        if worker.result:
            ready = max(ready, worker.result["ended"] + worker.min_interval)
        return max(0.0, ready - now)

    def _work_loop(self, worker):
        while not self._stop.is_set():
            with self._changed:
                due = self._due(worker)
                if due is None or due > 0:
                    self._changed.wait(due if due is not None else 0.5)
                    continue
                worker.tiles, worker.skipped = set(), 0         # changes from here on are for the next run
            began = time.monotonic()
            result, sequence = None, self.sequence
            try:
                picture, sequence = self.picture()
                result = worker.work(picture, sequence)
                worker.runs += 1
            except Exception as e:
                worker.errors += 1
                worker.last_error = repr(e)
                logger.warning("runtime: %s: %r", worker.name, e)
                self._stop.wait(0.5)
            ended = time.monotonic()
            with self._changed:
                if result is not None:
                    worker.result = {"sequence": sequence, "result": result, "ended": ended,
                                     "seconds": round(ended - began, 3)}
                self._changed.notify_all()

    def result(self, name):
        """What a worker last gave, {"sequence", "result", "seconds"}, or None."""
        return self._workers[name].result

    def workers(self):
        return {w.name: {"runs": w.runs, "errors": w.errors, "last_error": w.last_error,
                         "sequence": w.result["sequence"] if w.result else None,
                         "seconds": w.result["seconds"] if w.result else None} for w in self._workers.values()}

    # ---- actions

    def act(self, action):
        """Run `action()` on the action thread, after the ones before it. A future of
        (its result, the sequence before it): wait_change(that sequence) waits for what it changed."""
        def run():
            before = self.sequence
            result = action()
            self.stats["actions"] += 1
            return result, before

        return self._actions.submit(run)


# ---- one runtime for whoever watches the primary monitor now and then

IDLE_SECONDS = 30.0
_shared, _shared_lock, _shared_until = None, threading.Lock(), 0.0


def shared(idle=IDLE_SECONDS):
    """The runtime that captures the primary monitor: one that somebody started (desktop_watch), else one of its own,
    kept until nobody has asked for `idle` seconds. None when the screen cannot be captured."""
    global _shared, _shared_until
    with _shared_lock:
        _shared_until = time.monotonic() + idle
        lent = capture.lent()
        if lent is not None and lent.running:
            return lent
        try:
            _shared = Runtime().start()
        except OSError as e:
            logger.info("runtime: not shared: %s", e)
            _shared = None
            return None
        threading.Thread(target=_end_shared, args=(_shared,), name="autocua-shared-end", daemon=True).start()
        return _shared


def _end_shared(runtime):
    while runtime.running:
        time.sleep(max(0.05, min(5.0, _shared_until - time.monotonic())))
        with _shared_lock:
            if time.monotonic() >= _shared_until:
                break
    runtime.stop()
    from .events import listener
    listener.stop()             # nobody acts any more: no program is asked to tell what it does


def end_shared():
    """Stop it now, for somebody who wants the monitor for a runtime of their own."""
    global _shared
    with _shared_lock:
        runtime, _shared = _shared, None
        if runtime is not None:
            runtime.stop()


# ---- the workers of the user's desktop

def ocr(picture, _sequence):
    """The lines of text Windows' OCR reads: [{"text", "left", "top", "right", "bottom"}]."""
    import asyncio

    from ..tree.ocr_detection import _run_ocr
    return asyncio.run(_run_ocr(picture))


_scanners = threading.local()


def thread_scanner(fresh=False):
    """The scanner of the calling thread, kept with its tree so that a scan reads only what changed. `fresh`: a new
    one. COM stays up on the thread for as long as it lives: the scanner keeps COM objects."""
    from ..tree.element import ELEMENT_CONFIG, UIElementScanner
    if not hasattr(_scanners, "scanner"):
        import pythoncom

        pythoncom.CoInitialize()
        fresh = True
    if fresh:
        _scanners.scanner = UIElementScanner(ELEMENT_CONFIG)
    return _scanners.scanner


def scan(_picture, _sequence):
    """An accessibility scan of the user's desktop: {"application", "elements", "tree", "kind"}, by the thread's own
    scanner. The element numbers are not the ones a click uses."""
    scanner = thread_scanner()
    scanner.scan_elements()
    tree, _, _ = scanner.get_scan_data()
    return {"application": scanner.application_name, "elements": len(scanner.elements_mapping), "tree": tree,
            "kind": scanner.kept.last["kind"]}
