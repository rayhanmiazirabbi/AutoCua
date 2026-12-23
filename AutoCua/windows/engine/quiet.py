"""Act in a window without bringing it to the front, and without the user's mouse and keyboard.

An element is asked to do it (UI Automation): press, tick, select, open, take a text. One that cannot is sent the
messages a mouse or keyboard would bring about, where its window is one that may read them. Some programs do not
(games, most of what is made with Chromium): then nothing changes, and it is said that nothing was seen."""
import ctypes
import threading
import time
from ctypes import wintypes

import win32con
import win32gui

from . import locate, observe

PATIENCE = 2.0              # seconds a press may take: some programs give no answer until their dialog is closed

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_user32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]


class QuietError(ValueError):
    """It cannot be done in this way; nothing was done."""


def _pattern(raw, number, kind):
    found = raw.GetCurrentPattern(number)
    return found.QueryInterface(getattr(locate._tree().UIAutomationClient, kind)) if found else None


def _asked(work):
    """Run work() on a thread of its own. "done", or "waiting" when the program has not answered in time. Its error is raised."""
    out = {}

    def run():
        ctypes.windll.ole32.CoInitializeEx(None, 0)
        try:
            work()
        except Exception as e:
            out["error"] = e
        finally:
            ctypes.windll.ole32.CoUninitialize()

    thread = threading.Thread(target=run, daemon=True, name="autocua-quiet")
    thread.start()
    thread.join(PATIENCE)
    if "error" in out:
        raise out["error"]
    return "waiting" if thread.is_alive() else "done"


def _handle_of(raw):
    """The smallest window an element is in, 0 when that cannot be told."""
    walker = locate._tree()._uia.RawViewWalker
    for _ in range(64):
        if not raw:
            return 0
        if raw.CurrentNativeWindowHandle:
            return raw.CurrentNativeWindowHandle
        raw = walker.GetParentElement(raw)
    return 0


def _post(hwnd, *messages):
    for message, wparam, lparam in messages:
        if not _user32.PostMessageW(hwnd, message, wparam, lparam):
            if ctypes.get_last_error() == 5:
                raise QuietError("Windows does not allow it: that program runs as administrator")
            raise QuietError("The window did not take it")


def _place(hwnd, x, y):
    at = wintypes.POINT(int(x), int(y))
    _user32.ScreenToClient(hwnd, ctypes.byref(at))
    return (at.y & 0xFFFF) << 16 | at.x & 0xFFFF


def _ready(found):
    facts = observe.element_facts(found["raw"])
    box = facts["rect"] if facts else None
    # One taken out of its window can still answer, and even be pressed: it takes up no room.
    empty = not box or box[2] <= box[0] or box[3] <= box[1]
    if facts is None or (empty and facts["offscreen"] and not win32gui.IsIconic(found["hwnd"])):
        raise QuietError("The element is gone. Nothing was done")
    if facts["enabled"] is not None and not facts["enabled"]:
        raise QuietError("The element is greyed out. Nothing was done")
    if not win32gui.IsWindowEnabled(found["hwnd"]):
        raise QuietError("The window has a dialog open. Nothing was done: answer that first")
    return facts


def _middle(found, facts):
    if win32gui.IsIconic(found["hwnd"]) or not facts["rect"] or facts["offscreen"]:
        raise QuietError("The element can only be pressed at its place, and it is not in view. Nothing was done")
    left, top, right, bottom = facts["rect"]
    return (left + right) // 2, (top + bottom) // 2


_STATE = ("ticked", "selected", "expanded", "value", "range", "name")


def _watch(found, before, windows, seconds):
    """What changed because of a press: the element's own state, or a window that came or went."""
    end = time.monotonic() + seconds
    while True:
        now = observe.element_facts(found["raw"])
        if now is None:
            return "the element is gone, as after a press that closes or changes the view"
        for key in _STATE:
            if now[key] != before[key]:
                return "its state changed" if key != "name" else "its name changed"
        pid = windows.get(found["hwnd"], (None,))[0]
        there = observe.windows()
        for hwnd in there.keys() - windows.keys():
            if there[hwnd][0] == pid:
                return f"a window came up: '{there[hwnd][1][:80]}'"
        if there.get(found["hwnd"], (0, None))[1] != windows.get(found["hwnd"], (0, None))[1]:
            return "the window's title changed"
        if time.monotonic() >= end:
            return None
        time.sleep(0.05)


def _said(how, seen, front, waiting=False):
    now = win32gui.GetForegroundWindow()
    return {"status": "success", "how": how, "verification": "verified" if seen else "unverified",
            "observed": seen or ("the program has not answered yet: it may show a dialog" if waiting else
                                 "nothing was seen to change. It may have worked: read the element or look before doing it again"),
            **({} if now == front else {"came_in_front": win32gui.GetWindowText(now)})}


def click(found, right=False, wait=1.0):
    """Press an element from locate.find."""
    raw = found["raw"]
    if raw is None:
        raise QuietError("This was found by its picture only: it cannot be pressed in the background. Nothing was done")
    before, windows, front = _ready(found), observe.windows(), win32gui.GetForegroundWindow()
    how = waiting = None
    if not right:
        for number, kind, does, said in ((10015, "IUIAutomationTogglePattern", "Toggle", "switched"),
                                         (10010, "IUIAutomationSelectionItemPattern", "Select", "selected"),
                                         (10000, "IUIAutomationInvokePattern", "Invoke", "pressed")):
            if _pattern(raw, number, kind):
                waiting = _asked(lambda: getattr(_pattern(raw, number, kind), does)()) == "waiting"
                how = said
                break
        else:
            part = _pattern(raw, 10005, "IUIAutomationExpandCollapsePattern")
            if part and part.CurrentExpandCollapseState in (0, 1):
                opens = part.CurrentExpandCollapseState == 0
                waiting = _asked(part.Expand if opens else part.Collapse) == "waiting"
                how = "opened" if opens else "closed"
    if how is None:
        x, y = _middle(found, before)
        handle = _handle_of(raw)
        if not handle:
            raise QuietError("The element belongs to no window. Nothing was done")
        at = _place(handle, x, y)
        _post(handle, (win32con.WM_MOUSEMOVE, 0, at),
              *(((win32con.WM_RBUTTONDOWN, 2, at), (win32con.WM_RBUTTONUP, 0, at)) if right else
                ((win32con.WM_LBUTTONDOWN, 1, at), (win32con.WM_LBUTTONUP, 0, at))))
        how = "sent a click to it"
    if how == "selected" and before["selected"]:
        return _said(how, "it was selected already", front, waiting)
    return _said(how, _watch(found, before, windows, wait), front, waiting)


def type_into(found, text, wait=1.0):
    """Give a field this text in place of what it holds."""
    raw = found["raw"]
    if raw is None:
        raise QuietError("This was found by its picture only: it takes no text in the background. Nothing was done")
    facts, front = _ready(found), win32gui.GetForegroundWindow()
    field, handle, how = _pattern(raw, 10002, "IUIAutomationValuePattern"), found["handle"], None
    if field:
        if field.CurrentIsReadOnly:
            raise QuietError("The field is read only. Nothing was done")
        _asked(lambda: field.SetValue(text))
        how = "set its text"
    elif handle and "edit" in win32gui.GetClassName(handle).lower():
        lines = text.replace("\r\n", "\n").replace("\n", "\r\n")
        got = ctypes.c_size_t()
        words = ctypes.create_unicode_buffer(lines)
        if not _user32.SendMessageTimeoutW(wintypes.HWND(handle), win32con.WM_SETTEXT, 0, words, 0x0002, 2000, ctypes.byref(got)):
            raise QuietError("The field did not take the text")
        how = "set its text"
    if how is None:
        raise QuietError("The element takes no text in the background. Nothing was done: use desktop_action input")
    if facts["password"]:
        return {**_said(how, None, front), "observed": "a password field: what it holds is not read"}
    want, end, seen = observe._plain(text), time.monotonic() + wait, None
    while seen is None:
        if observe.text_of(raw, observe.element_facts(raw)) == want:
            seen = "the field holds the text"
        elif time.monotonic() >= end:
            break
        else:
            time.sleep(0.03)
    return _said(how, seen, front)


def scroll(found, direction, wait=1.0):
    """Scroll the element, or the nearest thing around it that scrolls, by a page."""
    raw, walker = found["raw"], locate._tree()._uia.ControlViewWalker
    if raw is None:
        raise QuietError("This was found by its picture only: it cannot be scrolled in the background. Nothing was done")
    if direction not in ("up", "down", "left", "right"):
        raise QuietError("direction is up, down, left or right")
    _ready(found)
    front, down = win32gui.GetForegroundWindow(), direction in ("up", "down")
    for _ in range(12):
        area = _pattern(raw, 10004, "IUIAutomationScrollPattern")
        if area and (area.CurrentVerticallyScrollable if down else area.CurrentHorizontallyScrollable):
            break
        raw = walker.GetParentElement(raw)
        if not raw:
            raise QuietError("Nothing there can be scrolled that way in the background. Nothing was done: use desktop_action scroll")
    else:
        raise QuietError("Nothing there can be scrolled that way in the background. Nothing was done: use desktop_action scroll")
    at = lambda: area.CurrentVerticalScrollPercent if down else area.CurrentHorizontalScrollPercent
    before, by = at(), 3 if direction in ("down", "right") else 0       # LargeIncrement, LargeDecrement
    if (by == 3 and before >= 100) or (by == 0 and before <= 0):
        return {**_said("scrolled", None, front), "verification": "verified", "observed": "it was at the end already", "at_end": True}
    _asked(lambda: area.Scroll(2 if down else by, by if down else 2))   # 2: NoAmount
    end = time.monotonic() + wait
    while at() == before and time.monotonic() < end:
        time.sleep(0.03)
    moved = at() != before
    return {**_said("scrolled", f"it is at {at():.0f}% now" if moved else None, front), "at_end": at() >= 100 if by == 3 else at() <= 0}
