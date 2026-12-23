"""One picture of a window, a region, a monitor or all of them, with the place on the screen it is of."""
import ctypes
from ctypes import wintypes

import win32gui
from PIL import Image

from . import capture, monitors, windowing


def listed():
    """The monitors as a caller names them: 1 is the primary one."""
    return [{"monitor": number, "left": m.left, "top": m.top, "right": m.right, "bottom": m.bottom, "dpi": m.dpi, "primary": m.primary}
            for number, m in enumerate(monitors.monitors(), 1)]


def of_monitor(number):
    """(picture, place). 0: all monitors in one."""
    found = monitors.monitors()
    if not 0 <= number <= len(found):
        raise ValueError(f"There are {len(found)} monitors: 1 to {len(found)}, or 0 for all in one picture")
    if number == 0:
        left, top, width, height = monitors.virtual_bounds(found)
        return monitors.capture(), (left, top, left + width, top + height)
    one = found[number - 1]
    return monitors.capture(one), (one.left, one.top, one.right, one.bottom)


def of_region(left, top, right, bottom):
    found = monitors.monitors()
    x, y, width, height = monitors.virtual_bounds(found)
    left, top, right, bottom = max(left, x), max(top, y), min(right, x + width), min(bottom, y + height)
    if right <= left or bottom <= top:
        raise ValueError(f"That region is not on the screen, which goes from ({x}, {y}) to ({x + width}, {y + height})")
    one = next((m for m in found if m.left <= left and right <= m.right and m.top <= top and bottom <= m.bottom), None)
    picture = monitors.capture(one)
    at = (one.left, one.top) if one else (x, y)
    return picture.crop((left - at[0], top - at[1], right - at[0], bottom - at[1])), (left, top, right, bottom)


def of_window(hwnd):
    """The window by itself, also where others lie over it. It is not brought to the front."""
    if win32gui.IsIconic(hwnd):
        raise windowing.WindowError("This window is minimized, so there is no picture of it: restore it first")
    place = windowing.frame(hwnd)
    if place[2] <= place[0] or place[3] <= place[1]:
        raise windowing.WindowError("This window has no size")
    try:
        session = capture.open_capture("wgc", place, hwnd)
        if session.acquire(1000) is None:
            raise OSError("no picture came")
        return capture.to_image(session.pixels(), session.size), place
    except OSError:
        return _printed(hwnd, place), place


def _printed(hwnd, place):
    """The window draws itself into a picture (PrintWindow)."""
    import win32ui

    with monitors.physical_pixels():
        outer = win32gui.GetWindowRect(hwnd)
        width, height = outer[2] - outer[0], outer[3] - outer[1]
        dc = win32gui.GetWindowDC(hwnd)
        try:
            source = win32ui.CreateDCFromHandle(dc)
            memory, bitmap = source.CreateCompatibleDC(), win32ui.CreateBitmap()
            bitmap.CreateCompatibleBitmap(source, width, height)
            try:
                memory.SelectObject(bitmap)
                user32 = ctypes.windll.user32
                if not user32.PrintWindow(wintypes.HWND(hwnd), wintypes.HDC(memory.GetSafeHdc()), 2):     # RENDERFULLCONTENT
                    raise windowing.WindowError("Windows gives no picture of this window")
                picture = Image.frombuffer("RGB", (width, height), bitmap.GetBitmapBits(True), "raw", "BGRX", 0, 1)
            finally:
                memory.DeleteDC()
                win32gui.DeleteObject(bitmap.GetHandle())
        finally:
            win32gui.ReleaseDC(hwnd, dc)
    return picture.crop((place[0] - outer[0], place[1] - outer[1], place[2] - outer[0], place[3] - outer[1]))
