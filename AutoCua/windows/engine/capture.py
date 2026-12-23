"""Pictures of the screen, one monitor at a time, from capture sessions that stay open (capture.rs).

`grab()` stands in for PIL's ImageGrab.grab(): the primary monitor as an RGB picture. It tries DXGI, then
Windows Graphics Capture, then GDI, then ImageGrab itself, and stays with the first that works. A session nobody
has asked for a while is closed, so an idle program holds nothing.

AUTOCUA_CAPTURE=dxgi, wgc, gdi or pil in the environment names one way to use, with ImageGrab behind it.
"""
import logging
import os
import threading
import time

from PIL import Image, ImageGrab

from . import monitors as screens

logger = logging.getLogger(__name__)

BACKENDS = ("dxgi", "wgc", "gdi")
IDLE_SECONDS = 10.0
RETRY_SECONDS = 30.0        # a way that failed is not tried again before this


def native():
    """The Rust side, or None when the built extension is not there or is older than this file."""
    try:
        from AutoCua.agent_native.windows.engine import capture
        return capture
    except ImportError:
        return None


def to_image(pixels, size):
    """Bytes of `pixels()` as an RGB picture."""
    return Image.frombuffer("RGB", size, pixels, "raw", "BGRX", 0, 1)


def monitors():
    """[{"name", "place", "primary", "rotated", "adapter"}] of every monitor, the primary first."""
    module = native()
    if module is None:
        raise OSError("the native capture is not in this build")
    return sorted(module.monitors(), key=lambda m: not m["primary"])


def primary_place():
    """The primary monitor's (left, top, right, bottom), without asking DXGI, which takes milliseconds."""
    first = screens.monitors()[0]
    return first.left, first.top, first.right, first.bottom


def open_capture(backend, place=None, window=0):
    """An open session on one monitor (the primary one when `place` is None)."""
    module = native()
    if module is None:
        raise OSError("the native capture is not in this build")
    return module.Capture(backend, tuple(place or primary_place()), window)


class Grabber:
    """The newest picture of a monitor for whoever asks, from one session that is kept while it is used."""

    def __init__(self, place=None, idle_seconds=IDLE_SECONDS):
        self.place, self.idle_seconds = place, idle_seconds
        self._lock = threading.Lock()
        self._session, self._where = None, None
        self._used, self._timer = 0.0, None
        self._failed = {}               # way: when
        self.last_backend = None        # what the last picture came from

    def _order(self):
        named = os.environ.get("AUTOCUA_CAPTURE", "").strip().lower()
        if named == "pil":
            return ()
        return (named,) if named in BACKENDS else BACKENDS

    def _from_session(self):
        place = self.place or primary_place()
        if self._session is not None and self._where != place:      # another resolution, or it was moved
            self._drop()
        if self._session is None:
            now = time.monotonic()
            for way in self._order():
                if now - self._failed.get(way, -RETRY_SECONDS) < RETRY_SECONDS:
                    continue
                try:
                    session = open_capture(way, place)
                    if session.acquire(500) is None:
                        raise OSError("no first picture came")
                    self._session, self._where = session, place
                    break
                except OSError as e:
                    self._failed[way] = now
                    logger.info("capture: %s is not used now: %s", way, e)
            else:
                return None
        else:
            self._session.acquire(0)        # what changed since; the rest is there already
        picture = to_image(self._session.pixels(), self._session.size)
        self.last_backend = self._session.backend
        self._keep_for_a_while()
        return picture

    def grab(self):
        with self._lock:
            for _ in range(2):
                try:
                    picture = self._from_session()
                    if picture is not None:
                        return picture
                    break
                except OSError as e:        # a UAC prompt or a mode change took the session: a new one, once
                    logger.info("capture: the session ended: %s", e)
                    self._drop()
        self.last_backend = "pil"
        if self.place is None:
            return ImageGrab.grab().convert("RGB")
        return ImageGrab.grab(bbox=self.place, all_screens=True).convert("RGB")

    def _drop(self):
        session, self._session = self._session, None
        if session is not None:
            session.close()

    def _keep_for_a_while(self):
        self._used = time.monotonic()
        if self._timer is None:
            self._timer = threading.Timer(self.idle_seconds, self._look)
            self._timer.daemon = True
            self._timer.start()

    def _look(self):
        with self._lock:
            self._timer = None
            left = self._used + self.idle_seconds - time.monotonic()
            if self._session is None:
                return
            if left <= 0.05:
                self._drop()
                return
            self._timer = threading.Timer(left, self._look)
            self._timer.daemon = True
            self._timer.start()

    def close(self):
        with self._lock:
            self._drop()


_primary, _others = Grabber(), {}
_lent = {}


def lend(place, runtime):
    """While a Runtime captures a monitor, grab() gets its pictures from it: Windows lets a program duplicate a
    monitor once. None: no longer."""
    if runtime is None:
        _lent.pop(tuple(place), None)
        return
    _lent[tuple(place)] = runtime
    (_primary if tuple(place) == primary_place() else _others.get(tuple(place), _primary)).close()


def lent(place=None):
    """The Runtime that captures a monitor (the primary one) now, or None."""
    return _lent.get(tuple(place or primary_place()))


def grab(place=None):
    """A monitor now, as an RGB picture: the primary one, or the one at `place` (left, top, right, bottom)."""
    runtime = _lent.get(tuple(place or primary_place())) if _lent else None
    if runtime is not None and runtime.running:
        try:
            return runtime.picture()[0]
        except OSError as e:
            logger.info("capture: %s", e)
    if place is None or tuple(place) == primary_place():
        return _primary.grab()
    return _others.setdefault(tuple(place), Grabber(tuple(place))).grab()


def last_backend():
    """What the primary monitor's grab() used last: "dxgi", "wgc", "gdi" or "pil"."""
    return _primary.last_backend
