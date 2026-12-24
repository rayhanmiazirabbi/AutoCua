"""What the user does on the Agent screen from the control app (autocua_desktop), with their mouse and keyboard over its
picture there.

Real input reaches only the desktop that is on the screen. So what they do goes to the apps there as the agent's own clicks
and keys do, as messages and through UI Automation (windows/controller), and their own desktop stays where it is. Some
things cannot be done that way: a drag in a WinUI app, a press on a classic scroll bar. For those they take the whole
screen over (viewer.take_over).

Only while the user has the screen (turns.py, link.py). Points are the screen's real pixels."""
import ctypes
import time
from ctypes import wintypes

from ...windows.controller import service as desk
from ...windows.controller.hotkey import service as hotkeys
from . import service as screen
from . import turns

NotDone = desk._NotDone
_user32 = desk._user32
_user32.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
_LIMIT = 6                              # seconds an app gets to take a click: the user waits
_WM_MOUSEWHEEL, _WM_MOUSEHWHEEL = 0x020A, 0x020E
_EDGES = {10: (1, 0), 11: (2, 0), 12: (0, 1), 13: (1, 1), 14: (2, 1), 15: (0, 2), 16: (1, 2), 17: (2, 2)}   # which sides a window's edge moves
_LEAST = 120                            # a window is made no smaller

_drag = None                            # the drag going on: {"kind", "hwnd", "box", "from", "edge", "held"}


def _held(event):
    return (4 if event.get("shift") else 0) | (8 if event.get("ctrl") else 0)


def _there(work):
    return desk._on_second_desktop(work, limit=_LIMIT)


def _found(x, y):
    """(the app's window, the window that takes the mouse, its part there) at a point."""
    for top in desk._agent_screen_windows():
        if not desk._agent_screen_holds(top, x, y) or desk._agent_screen_click_through(top):
            continue
        if not _user32.IsWindowEnabled(top):
            raise NotDone(f"{desk._agent_screen_title(top)} is waiting for its dialog")
        if not desk._agent_screen_answers(top):
            raise NotDone(f"{desk._agent_screen_title(top)} does not answer")
        found = desk._agent_screen_window_at(top, x, y, [])
        if found:
            target, part = found
            return top, target, desk._agent_screen_title_bar_part(top, x, y, part) if target == top else part
    raise NotDone("there is no window at that place")


# ---- the mouse

def click(x, y, event):
    second, right = event.get("count") == 2, event.get("button") == 2
    front = screen.parked_front()
    if front:
        return desk._agent_screen_parked_click(front, x, y, 1, right)
    return _there(lambda: desk._agent_screen_click(x, y, 2 if second else 1, right, second=second, held=_held(event)))


def _inside(hwnd, x, y):
    at = wintypes.POINT(x, y)
    _user32.ScreenToClient(hwnd, ctypes.byref(at))
    return desk._agent_screen_word(at.x, at.y)


def _box(hwnd):
    box = wintypes.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(box))
    return [box.left, box.top, box.right, box.bottom]


def down(x, y, event):
    """The left button goes down to drag: a window by its title bar or edge, or what is inside one."""
    global _drag
    _drag = None
    if screen.parked_front():
        raise NotDone("nothing can be dragged in a Store app here: take the whole screen for that")

    def work():
        top, target, part = _found(x, y)
        if part in _EDGES or part == desk._CAPTION:
            desk._agent_screen_bring_forward(top)
            if _user32.IsZoomed(top):       # as on any screen: it comes off the edges, and under the pointer
                if part in _EDGES:
                    return None
                desk._agent_screen_post(top, desk._WM_SYSCOMMAND, desk._SC_RESTORE)
                desk._agent_screen_wait(1.0, lambda: not _user32.IsZoomed(top))
                left, upper, right, lower = _box(top)
                wide, high = right - left, lower - upper
                left, upper = x - wide // 2, y - 12
                _user32.SetWindowPos(top, None, left, upper, 0, 0, 0x4015)      # no size, no order, not active, async
                return {"kind": "window", "hwnd": top, "box": [left, upper, left + wide, upper + high], "from": (x, y), "edge": None}
            return {"kind": "window", "hwnd": top, "box": _box(top), "from": (x, y), "edge": _EDGES.get(part)}
        if part != desk._CLIENT:
            raise NotDone("that cannot be dragged here: use the wheel to scroll, or take the whole screen")
        if desk._agent_screen_is_winui(target):
            raise NotDone(f"nothing can be dragged in {desk._agent_screen_title(top)} here: take the whole screen for that")
        takes = desk._agent_screen_close_pop_ups(target)
        if desk._agent_screen_ask(takes, desk._WM_MOUSEACTIVATE, top, desk._CLIENT | desk._WM_LBUTTONDOWN << 16) not in (3, 4):
            desk._agent_screen_bring_forward(top)
        held = _held(event)
        desk._agent_screen_post(takes, desk._WM_MOUSEMOVE, held, _inside(takes, x, y))
        desk._agent_screen_post(takes, desk._WM_LBUTTONDOWN, 1 | held, _inside(takes, x, y))
        return {"kind": "inside", "hwnd": takes, "held": held}

    _drag = _there(work)


def move(x, y, _event):
    drag = _drag
    if drag is None:
        return

    def work():
        hwnd = drag["hwnd"]
        if drag["kind"] == "inside":
            desk._agent_screen_post(hwnd, desk._WM_MOUSEMOVE, 1 | drag["held"], _inside(hwnd, x, y))
            return
        (left, upper, right, lower), dx, dy = drag["box"], x - drag["from"][0], y - drag["from"][1]
        if drag["edge"] is None:
            _user32.SetWindowPos(hwnd, None, left + dx, upper + dy, 0, 0, 0x4015)
            return
        across, along = drag["edge"]
        left, right = min(left + dx * (across == 1), right - _LEAST), max(right + dx * (across == 2), left + _LEAST)
        upper, lower = min(upper + dy * (along == 1), lower - _LEAST), max(lower + dy * (along == 2), upper + _LEAST)
        _user32.SetWindowPos(hwnd, None, left, upper, right - left, lower - upper, 0x4014)

    _there(work)


def up(x, y, event):
    global _drag
    drag = _drag
    if drag is None:
        return
    try:
        move(x, y, event)
    finally:
        _drag = None
        if drag["kind"] == "inside":
            hwnd = drag["hwnd"]
            _there(lambda: desk._agent_screen_post(hwnd, desk._WM_LBUTTONUP, drag["held"], _inside(hwnd, x, y)))


def wheel(x, y, event):
    """`dy`, `dx`: how far, in Windows' units (120 is a notch), down and right above zero."""
    dy, dx = (max(-1200, min(1200, int(event.get(name) or 0))) for name in ("dy", "dx"))
    front = screen.parked_front()
    if front:
        by_x, by_y = screen.parked_shift(front)
        desk._on_second_desktop(lambda: _scroll(x - by_x, y - by_y, dy), limit=_LIMIT, parked=True)
        return

    def work():
        _, target, _ = _found(x, y)
        if desk._agent_screen_is_winui(target):
            return _scroll(x, y, dy)
        for message, by in ((_WM_MOUSEWHEEL, -dy), (_WM_MOUSEHWHEEL, dx)):
            if by:
                desk._agent_screen_post(target, message, (by & 0xFFFF) << 16 | _held(event), desk._agent_screen_word(x, y))

    _there(work)


def _scroll(x, y, by):
    """What takes no wheel message is scrolled through UI Automation: the first thing around the point that can be."""
    def work(uia, api):
        element, walker = uia.ElementFromPoint(api.tagPOINT(x, y)), uia.ControlViewWalker
        for _ in range(16):
            if not element:
                return
            found = element.GetCurrentPattern(10004)
            part = found.QueryInterface(api.IUIAutomationScrollPattern) if found else None
            if part and part.CurrentVerticallyScrollable:
                for _ in range(max(1, round(abs(by) / 40))):
                    part.Scroll(2, 4 if by > 0 else 1)          # not across; a small step down, or up
                return
            element = walker.GetParentElement(element)

    if by:
        desk._agent_screen_parked_uia(work)


# ---- the keyboard

def text(value):
    front = screen.parked_front()
    if front:
        return desk._agent_screen_parked_type(front, value)
    return _there(lambda: desk._agent_screen_type(value))


def key(value):
    try:
        keys = hotkeys._keys_on_agent_screen(value, users=True)
    except ValueError as e:
        raise NotDone(str(e)) from None
    front = screen.parked_front()
    if front:
        return hotkeys._press_in_parked(front, keys)
    return _there(lambda: hotkeys._press_on_agent_screen(keys, shortcut=True, users=True))


# ---- the windows: there is no taskbar to change them by, or to bring a minimized one back

def windows():
    """The apps' windows there, the one in front marked."""
    parked = screen.parked_front()
    here = list(screen._windows_there(apps=True))
    front = parked or next((hwnd for hwnd in here if not _user32.IsIconic(hwnd)), None)
    return [{"id": hwnd, "title": (desk._agent_screen_text(_user32.GetWindowTextW, hwnd) or "Untitled")[:120], "front": hwnd == front,
             "minimized": bool(_user32.IsIconic(hwnd))} for hwnd in sorted([*here, *screen.parked_all()])]


def bring(hwnd):
    if hwnd in screen.parked_all():
        return screen.parked_show(hwnd)
    if hwnd not in screen._windows_there(apps=True):
        raise NotDone("that window has closed")
    screen.parked_show(None)

    def work():
        if _user32.IsIconic(hwnd):
            _user32.ShowWindowAsync(hwnd, 9)
            desk._agent_screen_wait(1.0, lambda: not _user32.IsIconic(hwnd))
        desk._agent_screen_bring_forward(hwnd)

    _there(work)


# ---- all of it

_MOUSE = {"click": click, "down": down, "move": move, "up": up, "wheel": wheel}


def do(events):
    """What the user did, in its order. Gives what could not be done, in words: the rest is done all the same."""
    one = screen.running()
    if one is None:
        raise NotDone("the Agent Screen is off")
    place, failed = one.screen, []
    with turns.users_hand():
        for event in events:
            what = event.get("do")
            try:
                if what in _MOUSE:
                    x, y = (max(0.0, min(0.9999, float(event[name]))) for name in ("x", "y"))      # parts of the picture
                    _MOUSE[what](place["x0"] + int(x * place["width"]), place["y0"] + int(y * place["height"]), event)
                elif what == "text":
                    text(str(event["text"])[:10_000])
                elif what == "key":
                    key(str(event["key"])[:60])
                elif what == "bring":
                    bring(int(event["id"]))
                else:
                    raise ValueError(f"no such thing to do: {what}")
            except (NotDone, screen.AgentScreenError) as e:
                failed.append(str(e))
    return failed


def let_go():
    """The visit is over: no button stays down there."""
    global _drag
    drag, _drag = _drag, None
    if drag and drag["kind"] == "inside":
        time.sleep(0.01)
        _user32.PostMessageW(drag["hwnd"], desk._WM_CANCELMODE, 0, 0)
