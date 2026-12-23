"""The icons by the clock (Windows 11). Those behind the arrow are on show only while it is open, so it is opened for a
moment to read them. A click is one of the real mouse: the icons' own programs take no other."""
import time

import win32gui

from . import input as native_input
from . import locate, observe

_HIDDEN = "TopLevelWindowForOverflowXamlIsland"
_OURS = "autocua"           # the guardian's icon: only the user stops and resumes


class TrayError(ValueError):
    """What was asked cannot be done; nothing was."""


def _icons(hwnd, hidden):
    return [{**f, "hidden": hidden} for f in locate.all_in(hwnd)
            if f["type"] == "Button" and f["automation_id"] in ("NotifyItemIcon", "SystemTrayIcon") and f["name"].strip()]


def _bar():
    hwnd = win32gui.FindWindow("Shell_TrayWnd", None)
    found = _icons(hwnd, False) if hwnd else []
    if not found:
        raise TrayError("No icons by the clock can be read: this needs the Windows 11 taskbar")
    return found


def _open_window():
    hwnd = win32gui.FindWindow(_HIDDEN, None)
    return hwnd if hwnd and win32gui.IsWindowVisible(hwnd) else 0


def _arrow(bar):
    """The arrow that shows the hidden icons: the first of Windows' own icons with its plain button class."""
    return next((f for f in bar if f["automation_id"] == "SystemTrayIcon" and f["class_name"] == "SystemTray.NormalButton"), None)


def _press_arrow(arrow, open_):
    api = locate._tree().UIAutomationClient
    if bool(_open_window()) != open_:
        arrow["raw"].GetCurrentPattern(10000).QueryInterface(api.IUIAutomationInvokePattern).Invoke()
    end = time.monotonic() + 2.0
    while bool(_open_window()) != open_ and time.monotonic() < end:
        time.sleep(0.03)
    return bool(_open_window()) == open_


def _settled():
    """The hidden icons once they have come to their places."""
    last, end = None, time.monotonic() + 1.5
    while time.monotonic() < end:
        now = _icons(_open_window(), True) if _open_window() else []
        if now and last == [f["rect"] for f in now]:
            return now
        last = [f["rect"] for f in now]
        time.sleep(0.08)
    return []


def icons(hidden=True):
    """[(name, hidden)] of the icons. With `hidden`, the arrow opens for a moment."""
    bar = _bar()
    arrow = _arrow(bar)
    found = [f for f in bar if f is not arrow]
    if hidden and arrow:
        was_open = bool(_open_window())
        try:
            if _press_arrow(arrow, True):
                found += _settled()
        finally:
            if not was_open:
                _press_arrow(arrow, False)
    return [{"name": " ".join(f["name"].split())[:150], "hidden": f["hidden"], "windows_own": f["automation_id"] == "SystemTrayIcon"}
            for f in found]


def click(name, button="left", clicks=1, wait=1.5):
    """Press the one icon with `name` in its name. Gives what came up."""
    text = " ".join(str(name).lower().split())
    if not text:
        raise TrayError("Say which icon")

    def matching(found):
        return [f for f in found if text in " ".join(f["name"].lower().split())]

    bar = _bar()
    arrow, opened = _arrow(bar), False
    found = matching([f for f in bar if f is not arrow])
    try:
        if not found and arrow:
            opened = not _open_window()
            if _press_arrow(arrow, True):
                found = matching(_settled())
        if len(found) != 1:
            names = [" ".join(f["name"].split())[:80] for f in found]
            raise TrayError(f"{len(found)} icons have {name!r} in their name. Nothing was done"
                            + (f": {'; '.join(names)}" if names else ""))
        if found[0]["name"].strip().lower().startswith(_OURS):
            raise TrayError("That is AutoCua's own icon. Nothing was done: only the user uses it")
    except BaseException:
        if opened:
            _press_arrow(arrow, False)
        raise
    left, top, right, bottom = found[0]["rect"]
    before = set(observe.windows())
    native_input.click((left + right) // 2, (top + bottom) // 2, button=button, clicks=clicks)
    end, new = time.monotonic() + wait, []
    while not new and time.monotonic() < end:
        time.sleep(0.05)
        new = [hwnd for hwnd in observe.windows() if hwnd not in before]
    came = [{"hwnd": h, "title": win32gui.GetWindowText(h), "class": win32gui.GetClassName(h)} for h in new if win32gui.IsWindow(h)]
    return {"status": "success", "icon": " ".join(found[0]["name"].split())[:150], "verification": "verified" if came else "unverified",
            "observed": "something came up" if came else "nothing new was seen: the program may have done it without a window",
            "came_up": came}
