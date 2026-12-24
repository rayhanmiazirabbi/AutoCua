"""The windows of the user's desktop: which there are, and to place, size and close one. Each change is watched until it
is so, and what came of it is told. A window is only ever asked to close: its program may ask about unsaved work."""
import ctypes
import ntpath
import os
import time
from ctypes import wintypes

import win32con
import win32gui
import win32process

from .monitors import monitors, physical_pixels

SHELL = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd", "LavenderScreenGlow", "Windows.UI.Core.CoreWindow"}
GRIP = 60                   # pixels of a window's top that stay on a monitor, for the user to take it by

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_dwmapi = ctypes.WinDLL("dwmapi")
_user32.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
_dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]


class WindowError(ValueError):
    """What was asked cannot be done; nothing was. `candidates`: the windows it could have meant."""

    def __init__(self, message, candidates=()):
        super().__init__(message)
        self.candidates = list(candidates)


def frame(hwnd):
    """(left, top, right, bottom) as it is seen: without the invisible border Windows keeps around it."""
    box = wintypes.RECT()
    with physical_pixels():
        if _dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(box), ctypes.sizeof(box)) != 0 or win32gui.IsIconic(hwnd):
            return tuple(win32gui.GetWindowRect(hwnd))
    return box.left, box.top, box.right, box.bottom


def state(hwnd):
    if win32gui.IsIconic(hwnd):
        return "minimized"
    return "maximized" if win32gui.GetWindowPlacement(hwnd)[1] == win32con.SW_SHOWMAXIMIZED else "normal"


def describe(hwnd):
    from ..safety import exe_of

    left, top, right, bottom = frame(hwnd)
    return {"hwnd": hwnd, "title": win32gui.GetWindowText(hwnd), "class": win32gui.GetClassName(hwnd), "state": state(hwnd),
            "program": ntpath.basename(exe_of(hwnd)), "pid": win32process.GetWindowThreadProcessId(hwnd)[1],
            "rect": {"left": left, "top": top, "right": right, "bottom": bottom},
            "foreground": hwnd == win32gui.GetForegroundWindow()}


def shown():
    """The titled windows on show, minimized ones too, front to back. Not the shell's and AutoCua's own."""
    from ..safety.guard import is_control
    from ..tree.element import _shown_top_level_windows

    found = []
    for hwnd in _shown_top_level_windows():
        try:
            if (win32process.GetWindowThreadProcessId(hwnd)[1] != os.getpid() and win32gui.GetWindowText(hwnd).strip()
                    and win32gui.GetClassName(hwnd) not in SHELL and not is_control(hwnd)):
                found.append(hwnd)
        except win32gui.error:
            continue                        # it closed just now
    return found


def resolve(window=None):
    """The window that is meant: by its handle, or by its title or a part of it; without one, the app in front. Never a
    guess between several."""
    if window is None or str(window).strip() == "":
        from ..tree.element import get_topmost_app

        front = get_topmost_app()
        if not front or not front[0]:
            raise WindowError("No app window is in front: name one")
        return front[0]
    text = str(window).strip()
    if text.isdigit() and win32gui.IsWindow(int(text)):
        hwnd = win32gui.GetAncestor(int(text), win32con.GA_ROOT)
        if win32gui.GetClassName(hwnd) in SHELL:
            raise WindowError("That window is Windows' own desktop or taskbar")
        return hwnd
    titles = [(hwnd, win32gui.GetWindowText(hwnd).strip().lower()) for hwnd in shown()]
    found = [h for h, title in titles if title == text.lower()] or [h for h, title in titles if text.lower() in title]
    if len(found) == 1:
        return found[0]
    if not found:
        raise WindowError(f"No open window has {text!r} in its title")
    raise WindowError(f"{len(found)} windows have {text!r} in their title. Nothing was done: name one by its hwnd",
                      [{"hwnd": h, "title": win32gui.GetWindowText(h)} for h in found[:10]])


def _until(check, seconds):
    end = time.monotonic() + seconds
    while not check():
        if time.monotonic() >= end:
            return False
        time.sleep(0.02)
    return True


def _asked(did):
    if not did:
        if ctypes.get_last_error() == 5:
            raise WindowError("Windows does not allow it: that program runs as administrator")
        raise WindowError("The window did not take it: " + ctypes.FormatError(ctypes.get_last_error()).strip())


def _said(hwnd, good, observed):
    gone = not win32gui.IsWindow(hwnd)
    return {"status": "success", "verification": "verified" if good else "unverified", "observed": observed,
            **({} if gone else {"window": describe(hwnd)})}


def show(hwnd, how, wait=2.0):
    """`how`: maximize, minimize or restore."""
    style = win32gui.GetWindowLong(hwnd, win32con.GWL_STYLE)
    if how == "maximize" and not style & win32con.WS_MAXIMIZEBOX:
        raise WindowError("This window cannot be maximized")
    if how == "minimize" and not style & win32con.WS_MINIMIZEBOX:
        raise WindowError("This window cannot be minimized")
    command = {"maximize": win32con.SW_SHOWMAXIMIZED, "minimize": win32con.SW_MINIMIZE, "restore": win32con.SW_RESTORE}[how]
    good = {"maximize": lambda: state(hwnd) == "maximized", "minimize": lambda: state(hwnd) == "minimized",
            # a minimized window comes back as it was before, which may be maximized
            "restore": (lambda: state(hwnd) != "minimized") if state(hwnd) == "minimized" else lambda: state(hwnd) == "normal"}[how]
    if not good():
        ctypes.set_last_error(0)
        _user32.ShowWindowAsync(hwnd, command)          # gives whether it was on show before, not whether it worked
        if ctypes.get_last_error() == 5:
            _asked(False)
    done = _until(good, wait)
    return _said(hwnd, done, f"it is {state(hwnd)}")


def place(hwnd, x=None, y=None, width=None, height=None, wait=2.0):
    """Put a window at a place of the desktop, or give it a size; what is None stays as it is. A maximized or minimized
    one becomes a normal one."""
    if all(v is None for v in (x, y, width, height)):
        raise WindowError("Give x and y, width and height, or all of them")
    if (width is not None and width < 50) or (height is not None and height < 50):
        raise WindowError("width and height must be 50 or more")
    style = win32gui.GetWindowLong(hwnd, win32con.GWL_STYLE)
    if (width is not None or height is not None) and not style & win32con.WS_THICKFRAME:
        raise WindowError("This window has a fixed size")
    if x is not None or y is not None:                  # asked before anything is changed
        left, top, right, _ = frame(hwnd) if state(hwnd) == "normal" else win32gui.GetWindowPlacement(hwnd)[4]
        new_left, new_top = left if x is None else x, top if y is None else y
        new_right = new_left + (right - left if width is None else width)
        if not any(min(new_right, m.right) - max(new_left, m.left) >= GRIP and m.top <= new_top <= m.bottom - 20 for m in monitors()):
            raise WindowError(f"({new_left}, {new_top}) would put its title bar off every monitor")
    for _ in range(2):                                  # a minimized one can come back maximized
        if state(hwnd) != "normal":
            show(hwnd, "restore")
    if state(hwnd) != "normal":
        raise WindowError(f"The window stays {state(hwnd)}")

    def off():
        now = frame(hwnd)
        size = (now[2] - now[0], now[3] - now[1])
        return [name for name, is_now, want in (("x", now[0], x), ("y", now[1], y), ("width", size[0], width), ("height", size[1], height))
                if want is not None and abs(is_now - want) > 2]

    done = not off()
    for _ in range(2):                                  # on a monitor of another scale, a window changes its size by itself
        if done:
            break
        with physical_pixels():
            seen, whole = frame(hwnd), win32gui.GetWindowRect(hwnd)
            border = [seen[n] - whole[n] for n in range(4)]
            left, top = seen[0] if x is None else x, seen[1] if y is None else y
            wide, high = seen[2] - seen[0] if width is None else width, seen[3] - seen[1] if height is None else height
            _asked(_user32.SetWindowPos(hwnd, None, left - border[0], top - border[1], wide + border[0] - border[2],
                                        high + border[1] - border[3], 0x4214))      # no order, not activated, not waited for
        done = _until(lambda: not off(), wait / 2)
    left_off = off()
    return _said(hwnd, done, "it is there" if done else f"the program keeps its own {' and '.join(left_off)}")


def dialogs_of(hwnd, before=()):
    """The other windows of a window's program that were not there before, front first."""
    pid = win32process.GetWindowThreadProcessId(hwnd)[1] if win32gui.IsWindow(hwnd) else None
    from ..tree.element import _shown_top_level_windows

    return [h for h in _shown_top_level_windows() if h != hwnd and h not in before
            and win32process.GetWindowThreadProcessId(h)[1] == pid] if pid else []


def _words_in(hwnd):
    """The texts and buttons of a dialog, for who has to answer it."""
    from . import locate

    texts, buttons = [], []
    for found in locate.all_in(hwnd):
        name = " ".join(found["name"].split())
        if name and found["type"] in ("Text", "Edit", "Document") and name not in texts:
            texts.append(name[:200])
        elif name and found["type"] == "Button" and name not in buttons:
            buttons.append(name[:60])
    return texts[:10], buttons[:12]


def close(hwnd, wait=3.0):
    """Ask a window to close, as its X does."""
    if not win32gui.IsWindowEnabled(hwnd):
        raise WindowError("It has a dialog open. Nothing was done: answer that first")
    before = set(dialogs_of(hwnd)) | {hwnd}
    _asked(_user32.PostMessageW(hwnd, win32con.WM_CLOSE, 0, 0))
    gone = lambda: not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd)
    asks = lambda: dialogs_of(hwnd, before) or (win32gui.IsWindow(hwnd) and not win32gui.IsWindowEnabled(hwnd))
    _until(lambda: gone() or asks(), wait)
    if gone():
        return {"status": "success", "verification": "verified", "observed":
                "it has closed" if not win32gui.IsWindow(hwnd) else "it is hidden: the program may go on running, with an icon by the clock"}
    time.sleep(0.15)                                    # a dialog's words come a moment after its window
    new = dialogs_of(hwnd, before)
    if new:
        texts, buttons = _words_in(new[0])
        return {**_said(hwnd, False, "it did not close: its program asks something. Nothing was answered"),
                "dialog": {"hwnd": new[0], "title": win32gui.GetWindowText(new[0]), "texts": texts, "buttons": buttons}}
    return _said(hwnd, False, "it is still open. The program may ask about unsaved work inside the window: look at it")
