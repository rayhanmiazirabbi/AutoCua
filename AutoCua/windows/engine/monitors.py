"""Monitors, DPI and virtual desktop coordinates, in physical pixels.

The virtual desktop's origin is the primary monitor's top left corner, so a
monitor left of or above it has negative coordinates.
"""
import contextlib
import ctypes
from ctypes import wintypes
from dataclasses import dataclass

from PIL import Image

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)
_user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
_user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]


class _MonitorInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]


_ENUM = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HANDLE, wintypes.HDC,
                           ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
_user32.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.c_void_p, _ENUM, wintypes.LPARAM]
_user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_MonitorInfo)]


@dataclass(frozen=True)
class Monitor:
    left: int
    top: int
    width: int
    height: int
    dpi: int
    primary: bool

    @property
    def right(self):
        return self.left + self.width

    @property
    def bottom(self):
        return self.top + self.height

    @property
    def scale(self):
        return self.dpi / 96.0

    def contains(self, x, y):
        return self.left <= x < self.right and self.top <= y < self.bottom


@contextlib.contextmanager
def physical_pixels():
    """For the time of a `with`, this thread counts in physical pixels."""
    before = _user32.SetThreadDpiAwarenessContext(_PER_MONITOR_AWARE_V2)
    try:
        yield
    finally:
        if before:
            _user32.SetThreadDpiAwarenessContext(before)


def monitors():
    """Every monitor, the primary first, then left to right."""
    found = []

    def each(handle, _dc, _rect, _data):
        info = _MonitorInfo(cbSize=ctypes.sizeof(_MonitorInfo))
        if _user32.GetMonitorInfoW(handle, ctypes.byref(info)):
            x, y = wintypes.UINT(96), wintypes.UINT(96)
            ctypes.windll.shcore.GetDpiForMonitor(wintypes.HANDLE(handle), 0, ctypes.byref(x), ctypes.byref(y))
            r = info.rcMonitor
            found.append(Monitor(r.left, r.top, r.right - r.left, r.bottom - r.top, x.value,
                                 bool(info.dwFlags & 1)))
        return True

    with physical_pixels():
        _user32.EnumDisplayMonitors(None, None, _ENUM(each), 0)
    return sorted(found, key=lambda m: (not m.primary, m.left, m.top))


def virtual_bounds(screens=None):
    """(left, top, width, height) of the box around every monitor."""
    screens = screens or monitors()
    left, top = min(m.left for m in screens), min(m.top for m in screens)
    return left, top, max(m.right for m in screens) - left, max(m.bottom for m in screens) - top


def monitor_at(x, y, screens=None):
    """The monitor holding a point, or None for a gap between monitors."""
    return next((m for m in (screens or monitors()) if m.contains(x, y)), None)


def to_image(x, y, bounds):
    """A desktop point as a pixel of a picture of `bounds` (left, top, width, height)."""
    return x - bounds[0], y - bounds[1]


def from_image(x, y, bounds, picture_size=None):
    """A pixel of a (possibly resized) picture of `bounds` as a desktop point."""
    width, height = picture_size or (bounds[2], bounds[3])
    return (bounds[0] + min(bounds[2] - 1, int(x * bounds[2] / width)),
            bounds[1] + min(bounds[3] - 1, int(y * bounds[3] / height)))


def to_absolute(x, y, bounds):
    """A desktop point as SendInput's 0..65535 over the virtual desktop (MOUSEEVENTF_VIRTUALDESK)."""
    left, top, width, height = bounds
    if not (left <= x < left + width and top <= y < top + height):
        raise ValueError(f"({x}, {y}) is outside the virtual desktop {bounds}")
    return (round((x - left) * 65535 / max(1, width - 1)),
            round((y - top) * 65535 / max(1, height - 1)))


def capture(monitor=None):
    """An RGB picture of one monitor, or of the whole virtual desktop when None."""
    from .capture import grab           # it uses this module

    def one(m):
        return grab((m.left, m.top, m.right, m.bottom))

    if monitor is not None:
        return one(monitor)
    screens = monitors()
    if len(screens) == 1:
        return one(screens[0])
    left, top, width, height = virtual_bounds(screens)
    picture = Image.new("RGB", (width, height))         # black where no monitor is
    for m in screens:
        picture.paste(one(m), (m.left - left, m.top - top))
    return picture


def clamp_to_area(window, area):
    """A window box (left, top, width, height) moved, and shrunk if it must be, to lie inside `area`."""
    x, y, width, height = window
    left, top, max_width, max_height = area
    width, height = min(width, max_width), min(height, max_height)
    return (min(max(x, left), left + max_width - width),
            min(max(y, top), top + max_height - height), width, height)
