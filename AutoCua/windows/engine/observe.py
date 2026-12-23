"""Did an action on the user's screen do what it was for, and has the screen come to rest?

This takes the place of the fixed waits after each action. Right before the input, `begin` notes the frame, the
windows, the focus and the state of the element. After it, `finish` looks until what that kind of action should bring
about is there, then until the screen near it is still, and says "verified". When it does not come about in time the
outcome is "unverified", with what was seen instead. Nothing here ever sends input: an unverified action is never
done again from here.

What counts:
    truth       what the program says when it is asked: a box is ticked, a field holds the text, a window is there.
    reasons to  accessibility events (events.py) and the rectangles Windows says changed (runtime.py). They make it
    look        look sooner, and nearer the element first. A changed picture alone never verifies anything.
    background  parts of the screen, and elements, that kept changing before the action: films, spinners, cursors,
                clocks. They are left out, as is all that changes outside the window.

An ordinary action is watched for CAP seconds. While the program shows that it is at work (it does not answer, a
progress bar, "Saving...", a page that loads), and for what starts a program, it is longer.

AUTOCUA_OBSERVE=fixed in the environment brings the fixed waits back. AUTOCUA_SETTLE_MS sets the rest that is waited for.
"""
import ctypes
import logging
import os
import re
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass, field

import win32con
import win32gui
import win32process

from . import events, runtime
from ..tree import incremental
from .runtime import TILE, tiles_of

logger = logging.getLogger(__name__)

CAP = 1.0               # an ordinary action
SLOW = 10.0             # one whose program shows that it is still at work
LAUNCH = 15.0           # a program that was started
SETTLE = 0.05           # still for so long: at rest (measured, tests/desktop_engine/PHASE4.md)
SETTLE_MAX = 0.4        # and no longer than this for what keeps moving
POLL, LOOK, ASK = 0.008, 0.04, 0.06
NEAR = 200              # pixels around the element that count as near it
PAST, BEAT = 3.0, 0.25  # background: changed in this many quarters of a second of the 3 seconds before,
BEATS, BEATS_IN_ALL = 3, 5      # outside other actions, or in all

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM, wintypes.UINT,
                                        wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
_user32.WindowFromPoint.argtypes = [wintypes.POINT]
_user32.WindowFromPoint.restype = wintypes.HWND
_user32.GetAncestor.restype = wintypes.HWND
_user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
_user32.GetClipboardSequenceNumber.restype = wintypes.DWORD

_PROPS = {"id": 30000, "rect": 30001, "type": 30003, "name": 30005, "focused": 30008, "enabled": 30010, "password": 30019,
          "offscreen": 30022, "value": 30045, "range": 30047, "across": 30053, "down": 30055, "scrolls_across": 30057,
          "scrolls_down": 30058, "expanded": 30070, "selected": 30079, "ticked": 30086}
EDIT, DOCUMENT, TEXT, PROGRESS, TOOLTIP, LINK = 50004, 50030, 50020, 50012, 50022, 50005
MENU, MENU_ITEM = 50009, 50011
_GROUND = {50032, 50033, 50030, 50026, 50025, 50008, 50023, 50036}   # window, pane, document, group, custom, list, tree, table
# Controls that look different under the pointer.
_HOVERS = {"Button", "SplitButton", "CheckBox", "RadioButton", "Hyperlink", "ListItem", "MenuItem", "TabItem", "TreeItem"}
_AT_WORK = re.compile(r"^\s*(please wait\b|(loading|saving|working|processing|opening|connecting|searching|installing|"
                      r"downloading|uploading|sending|updating|starting)\b(\s*$|[^.…]{0,60}(\.\.\.|…|\d\s*%)))", re.I)
_TROUBLE = re.compile(r"\b(error|warning|failed|failure|cannot|can't|could not|denied|not found|not allowed|problem|"
                      r"unable|invalid|unsaved|save changes)\b", re.I)
_WORD = re.compile(r"\w{3,}")
_STARTS = re.compile(r"(?i)(^|[;&|{(]\s*)(start|start-process|saps|explorer|explorer\.exe|ii|invoke-item)\s+[^;|]+|"
                     r"^\s*&?\s*(\"[^\"]+\.(exe|lnk)\"|'[^']+\.(exe|lnk)'|[^\s\"'|;*]+\.(exe|lnk))(\s|$)")


def adaptive():
    return os.environ.get("AUTOCUA_OBSERVE", "").strip().lower() != "fixed"


def settle_seconds():
    try:
        return max(0.0, float(os.environ["AUTOCUA_SETTLE_MS"]) / 1000)
    except (KeyError, ValueError):
        return SETTLE


# ---- what programs say when they are asked

def _tree():
    from ..tree import element
    return element


_requests = threading.local()


def _request():
    if not hasattr(_requests, "all"):
        _requests.all = _tree()._uia.CreateCacheRequest()
        for prop in _PROPS.values():
            _requests.all.AddProperty(prop)
    return _requests.all


def _facts(cached):
    """An element's properties as a dict; None for what it does not have."""
    out = {}
    for name, prop in _PROPS.items():
        try:
            value = cached.GetCachedPropertyValueEx(prop, True)
        except Exception:
            value = None
        out[name] = tuple(value) if isinstance(value, (list, tuple)) else value if isinstance(value, (int, float, str)) else None
    if out["rect"]:
        left, top, width, height = out["rect"]
        out["rect"] = (int(left), int(top), int(left + width), int(top + height))
    return out


def element_facts(raw):
    """What an element says of itself now, or None when it is gone."""
    if raw is None:
        return None
    try:
        return _facts(raw.BuildUpdatedCache(_request()))
    except Exception:
        return None


def focused():
    """(the element with the keyboard, its facts), or (None, None)."""
    try:
        element = _tree()._uia.GetFocusedElementBuildCache(_request())
        return element, _facts(element)
    except Exception:
        return None, None


def at_point(x, y):
    try:
        element = _tree()._uia.ElementFromPointBuildCache(wintypes.POINT(int(x), int(y)), _request())
        return element, _facts(element)
    except Exception:
        return None, None


def _text_pattern(raw):
    api = _tree().UIAutomationClient
    return raw.GetCurrentPattern(10014).QueryInterface(api.IUIAutomationTextPattern)


def text_of(raw, facts):
    """The text a field holds, or None when it cannot be read."""
    if raw is None or not facts or facts["password"]:
        return None
    if facts["value"] is not None:
        return _plain(facts["value"])
    try:
        return _plain(_text_pattern(raw).DocumentRange.GetText(200000))
    except Exception:
        return None


def selection_of(raw):
    """The selected text, or None when it cannot be read."""
    try:
        ranges = _text_pattern(raw).GetSelection()
        return "".join(ranges.GetElement(i).GetText(10000) for i in range(ranges.Length))
    except Exception:
        return None


def _plain(text):
    return str(text or "").replace("\r\n", "\n").replace("\r", "\n")


def _same(text):
    return "".join(c for c in str(text or "") if ord(c) >= 32 and ord(c) not in (0x200E, 0x200B)).strip().lower()


def windows():
    """{handle: (process, title, has a title bar)} of the windows on show."""
    out = {}
    for hwnd in _tree()._shown_top_level_windows():
        try:
            if win32gui.GetClassName(hwnd) == _tree()._AGENT_GLOW_CLASS:
                continue
            style = win32gui.GetWindowLong(hwnd, win32con.GWL_STYLE)
            pid = win32process.GetWindowThreadProcessId(hwnd)[1]
            # The app's own windows would be asked by a message to their thread: they are of no interest.
            title = "" if pid == os.getpid() else win32gui.GetWindowText(hwnd)
            out[hwnd] = (pid, title, style & win32con.WS_CAPTION == win32con.WS_CAPTION)
        except win32gui.error:
            continue                    # it closed just now
    return out


def answers(hwnd, wait_ms=40):
    """Does a window's program answer messages? One that does not is at work, and asking it more would wait for it."""
    if not hwnd or not win32gui.IsWindow(hwnd):
        return True
    got = ctypes.c_size_t()
    return bool(_user32.SendMessageTimeoutW(hwnd, 0, 0, 0, 0x0002, wait_ms, ctypes.byref(got)))


def _busy_cursor():
    try:
        return win32gui.GetCursorInfo()[1] == win32gui.LoadCursor(0, win32con.IDC_WAIT)
    except win32gui.error:
        return False


def _root(hwnd):
    return _user32.GetAncestor(hwnd, 2) or hwnd if hwnd else 0


def _touches(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _grown(rect, by):
    return rect[0] - by, rect[1] - by, rect[2] + by, rect[3] + by


def _box(rect):
    return (rect.left, rect.top, rect.right, rect.bottom) if hasattr(rect, "left") else tuple(rect)


def shares_a_word(a, b):
    return bool({w.lower() for w in _WORD.findall(a or "")} & {w.lower() for w in _WORD.findall(b or "")})


# ---- the outcome

@dataclass
class Outcome:
    status: str                         # "verified" or "unverified"
    detail: str
    action: str = ""
    dialog: str = None                  # the title of a dialog nobody asked for
    settled: bool = True
    frame_before: int = 0
    frame_after: int = 0
    times: dict = field(default_factory=dict)   # ms from the input: first_change, verified, returned; and settling


@dataclass
class _Sight:
    """All that a look gives, for the rules below."""
    windows: dict
    front: int
    target: dict
    focus: dict
    focus_raw: object
    heard: list
    new_texts: list


class Watch:
    """One action, from right before its input until its outcome."""

    def __init__(self, observer, action, info=None, mapping=None, point=None, want_text=None, want_window=None, cap=None, **want):
        self.observer, self.action, self.info, self.want = observer, action, info or {}, want
        self.want_text, self.want_window = _same(want_text), _same(want_window)
        self.runtime = runtime.shared()
        self.frame = self.runtime.sequence if self.runtime else 0
        self.windows, self.front = windows(), _root(win32gui.GetForegroundWindow())
        wrapper = self.info.get("element")
        self.raw = getattr(getattr(wrapper, "element_info", None), "element", None)
        self.rect = _box(self.info.get("visible_rect") or self.info["rect"]) if self.info.get("rect") is not None else None
        self.target = element_facts(self.raw)
        if self.target and self.target["rect"] and self.info.get("visibility", "full") == "full" and point is None:
            self.rect = self.target["rect"]     # where it is now: its window can have been moved since the scan
        if point is None and self.rect:
            point = ((self.rect[0] + self.rect[2]) // 2, (self.rect[1] + self.rect[3]) // 2)
        self.point = point
        hwnd = _root(_user32.WindowFromPoint(wintypes.POINT(*map(int, point)))) if point else self.front
        # A menu's items are in a window of their own, which goes with the press: what comes of it is in the one below.
        self.came = []
        self.menu = hwnd if hwnd and hwnd != self.front and hwnd in self.windows and not self.windows[hwnd][2] \
            and self.windows[hwnd][0] == self.windows.get(self.front, (None,))[0] else None
        self.hwnd = self.front if self.menu else hwnd or self.front
        self.pid = self.windows.get(self.hwnd, (None,))[0]
        self.listening = events.listener.listen(self.hwnd) if answers(self.hwnd) else False
        if self.raw is None and point and action.endswith("click"):
            # Text that OCR read, or a bare place: the element there, unless it is only what others stand on.
            raw, facts = at_point(*point)
            if facts and facts["type"] not in _GROUND:
                self.raw, self.target = raw, facts
                self.info = {**self.info, "name": facts["name"] or self.info.get("name")}
                self.rect = self.rect or facts["rect"]
        self.left = self._under_pointer(mapping)
        self.focus_raw, self.focus = focused()
        self.focus_text = text_of(self.focus_raw, self.focus) if self.focus and "keys" in want else None
        if self.rect is None and self.focus and self.focus["rect"]:
            self.near = self.focus["rect"]
        else:
            self.near = self.rect or (point[0], point[1], point[0] + 1, point[1] + 1) if point else None
        self.clipboard = _user32.GetClipboardSequenceNumber()
        self.known = {_same(i.get("name")) for i in (mapping or {}).values()}
        self.known |= {_same(i.get("value")) for i in (mapping or {}).values() if i.get("value")}
        self.known |= {_same(w[1]) for w in self.windows.values()}
        self.reload = next((i for i in (mapping or {}).values()
                            if i.get("name") in ("Reload", "Refresh") and i.get("type") == "Button"), None)
        self.picture = None
        if self._needs_texts() and self.runtime is not None:
            try:
                self.picture = self.runtime.picture()[0]
            except OSError:
                pass
        if want.get("scroll"):
            self._note_scroll()
        self.cap = cap or CAP
        self.at_work, self.progress, self.ask_at, self.asked_at, self.asked = None, None, [], 0.0, {}
        self.reads = self._needs_texts()
        self.first_change = None
        self._background = self._background_ids = None
        self._done_changes, self._last_near, self._last_far = 0.0, 0.0, 0.0
        self.texts, self.other, self.search_at = [], None, 0.3
        self.said, self.said_at = False, 0.0
        self.sent = time.perf_counter()

    def _under_pointer(self, mapping):
        """The box of the control the pointer is on before the action, when that is not the one acted on. It draws
        itself anew as the pointer leaves, and the label inside it then looks new."""
        try:
            x, y = win32gui.GetCursorPos()
        except win32gui.error:
            return None
        boxes = [_box(i.get("visible_rect") or i["rect"]) for i in (mapping or {}).values()
                 if i.get("type") in _HOVERS and i.get("rect") is not None]
        under = [b for b in boxes if b[0] <= x < b[2] and b[1] <= y < b[3]
                 and not (self.point and b[0] <= self.point[0] < b[2] and b[1] <= self.point[1] < b[3])]
        return min(under, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), default=None)

    def _left_behind(self, text, rect):
        """Is a text only the label of the control the pointer left? What was asked for is never set aside."""
        if not self.left or not rect or self.want_text and self.want_text in _same(text):
            return False
        box = _grown(self.left, 4)
        return box[0] <= rect[0] and box[1] <= rect[1] and box[2] >= rect[2] and box[3] >= rect[3]

    def _needs_texts(self):
        """Can a new text in the window be what tells the outcome? Not for what has a state of its own to look at."""
        if self.want_text:
            return True
        if self.action == "hotkey":
            return self.want["shortcut"] in ("enter", "return", "ctrl+enter")
        if self.action != "click":
            return False
        t = self.target
        return not t or t["ticked"] is None and t["selected"] is None and t["type"] not in (EDIT, DOCUMENT) and t["expanded"] not in (0, 1, 2)

    # ---- evidence

    def _restless(self, changes):
        """What of [(when, what)] kept changing before the action by itself: what changed while another action went on
        can be that one's doing, and counts for less."""
        alone, in_all, spans = {}, {}, self.observer.spans
        for at, what in changes:
            if at < self.sent:
                beat = int((self.sent - at) / BEAT)
                in_all.setdefault(what, set()).add(beat)
                if not any(began <= at <= ended for began, ended in spans):
                    alone.setdefault(what, set()).add(beat)
        return {what for what, when in in_all.items() if len(when) >= BEATS_IN_ALL or len(alone.get(what, ())) >= BEATS}

    def background(self):
        """The squares of the screen that kept changing before the action, and those beside them: what moves there
        moves on."""
        if self._background is None:
            seen = self.runtime.changes(self.sent - PAST) if self.runtime else ()
            # The same rectangles come again and again: each is taken apart once a beat.
            once = {(int((self.sent - at) / BEAT), rect): at for at, _, rects in seen for rect in rects}
            still = self._restless((at, tile) for (_, rect), at in once.items() for tile in tiles_of([rect]))
            self._background = {(x + dx, y + dy) for x, y in still for dx in (-1, 0, 1) for dy in (-1, 0, 1)}
        return self._background

    def background_ids(self):
        if self._background_ids is None:
            self._background_ids = self._restless((e.at, e.element) for e in events.listener.since(self.sent - PAST))
        return self._background_ids

    def heard(self):
        """The accessibility events since the input, without those of elements that always send some."""
        mine = {self.hwnd, self.menu, *self.came}
        return [e for e in events.listener.since(self.sent)
                if e.window in mine and e.type != TOOLTIP and e.element not in self.background_ids()]

    def _areas(self):
        """Take in what changed on the screen since the last time: [(is it near, box)]."""
        if self.runtime is None:
            return []
        changes = self.runtime.changes(max(self.sent, self._done_changes))
        try:
            frame = win32gui.GetWindowRect(self.hwnd)
        except win32gui.error:
            frame = (0, 0, 0, 0)
        places = [_grown(self.near, NEAR)] if self.near else []
        for hwnd in self.came:
            try:
                places.append(win32gui.GetWindowRect(hwnd))
            except win32gui.error:
                pass
        areas, still = [], self.background()
        for at, _, rects in changes:
            self._done_changes = max(self._done_changes, at + 1e-7)
            for rect in rects:
                if rect[2] - rect[0] <= 4 and rect[3] - rect[1] <= 64:
                    continue            # a text cursor
                left = [t for t in tiles_of([rect]) if t not in still]
                if not left:
                    continue
                box = (max(rect[0], min(x for x, _ in left) * TILE), max(rect[1], min(y for _, y in left) * TILE),
                       min(rect[2], (max(x for x, _ in left) + 1) * TILE), min(rect[3], (max(y for _, y in left) + 1) * TILE))
                near = any(_touches(box, p) for p in places)
                if not near and not _touches(box, frame):
                    continue
                if near:
                    self._last_near = max(self._last_near, at)
                else:
                    self._last_far = max(self._last_far, at)
                if self.first_change is None:
                    self.first_change = at
                areas.append((near, box))
        return areas

    def _ask_where_it_changed(self, areas):
        """The texts of elements that are new where the screen changed: for programs that send no events. Browsers draw
        first and tell after, so it is asked again for a while after the last change. A look is at three places at most,
        the nearest first, and no longer than ASK seconds."""
        now = time.perf_counter()
        if areas:
            self.ask_at = [now] + [now + pause for pause in (0.05, 0.1, 0.2, 0.4, 0.7, 0.9)]
        if not self.reads or not self.ask_at or now < max(self.ask_at[0], self.asked_at + LOOK):
            return []
        self.ask_at = [at for at in self.ask_at if at > now]
        texts, kept = [], incremental.newest(self.hwnd)
        for part in self._changed_parts(areas):
            self.asked[part] = self.asked.get(part, 0) + 1
            texts += self._text_at(((part[0] + part[2]) // 2, (part[1] + part[3]) // 2))
            if not texts and kept is not None:
                texts += [name for name, kind, rect in kept.look_at(part)
                          if name and kind not in _GROUND and kind != TOOLTIP and _same(name) not in self.known
                          and not self._left_behind(name, rect)]
            if texts or time.perf_counter() > now + ASK:
                break
        self.asked_at = time.perf_counter()
        return texts

    def _changed_parts(self, areas):
        """Three parts of the window whose pixels differ from before the action, the nearest to the element first. Not the
        element itself, which looks different under the mouse, nor what is background."""
        if self.picture is None:
            return [box for _, box in sorted(set(areas), key=lambda a: (not a[0], a[1]))[:3]]
        try:
            squares = incremental.changed_squares(self.picture, self.runtime.picture()[0])
            frame = win32gui.GetWindowRect(self.hwnd)
        except (OSError, ValueError, win32gui.error):
            return []
        own, still = _grown(self.rect, 4) if self.rect else None, self.background()
        parts = {at: b for at, b in (squares or {}).items() if (b[0] // TILE, b[1] // TILE) not in still and _touches(b, frame)
                 and not (own and own[0] <= b[0] and own[1] <= b[1] and own[2] >= b[2] and own[3] >= b[3])}
        x, y = self.point or (0, 0)

        def away(box):
            return max(box[0] - x, x - box[2], 0) + max(box[1] - y, y - box[3], 0)
        # Those asked least come first, or the time would always go to the same one.
        return sorted((b for b, _ in incremental.areas_of(parts)), key=lambda b: (self.asked.get(b, 0), away(b)))[:3]

    def _text_at(self, point):
        """The new texts of the element there."""
        hwnd = _root(_user32.WindowFromPoint(wintypes.POINT(*point)))
        if hwnd != self.hwnd and hwnd not in self.came:
            return []                   # another window lies over it
        raw, facts = at_point(*point)
        if not facts:
            return []
        if facts["type"] == PROGRESS:
            self.progress = raw
        if facts["type"] in _GROUND:
            return []                   # its name is the page's or the window's
        return [t for t in (facts["name"], facts["value"])
                if t and _same(t) not in self.known and not self._left_behind(t, facts["rect"])]

    def _look(self, areas):
        now_windows = windows()
        raw, facts = focused()
        heard = self.heard()
        texts = [str(e.value or e.name) for e in heard
                 if (e.kind == "property" and e.what in (events.NAME, events.VALUE) or e.what == events.LIVE_REGION)
                 and _same(e.value or e.name) and _same(e.value or e.name) not in self.known]
        texts += self._ask_where_it_changed(areas)
        self.texts = list(dict.fromkeys(self.texts + texts))
        self.came = [h for h, w in now_windows.items() if h not in self.windows and w[0] in (self.pid, None)]
        return _Sight(now_windows, _root(win32gui.GetForegroundWindow()), element_facts(self.raw) if self.raw is not None else None,
                      facts, raw, heard, self.texts)

    # ---- is it still at work?

    def _working(self, sight):
        """What shows that the program is still at it, in words, or None."""
        waited = time.perf_counter() - self.sent
        if self.progress is None and waited > self.search_at:       # looked for twice: it takes a while in a large window
            self.search_at = 0.8 if self.search_at < 0.5 else SLOW * 2
            self.progress = self._find_progress()
        if self.progress is not None:
            facts = element_facts(self.progress)
            if facts and not facts["offscreen"] and facts["rect"] and facts["rect"][2] > facts["rect"][0] \
                    and not (facts["range"] is not None and facts["range"] >= 100) and self._is_new_there(facts["rect"]):
                return "a progress bar is showing"
            self.progress = None
        if sight.new_texts and _AT_WORK.search(sight.new_texts[-1]) and self._still_says(sight.new_texts[-1]):
            return f"it says '{sight.new_texts[-1][:60]}'"
        if self.reload is not None and self.action in ("click", "hotkey", "navigate"):
            try:
                raw = self.reload["element"].element_info.element
                if "Stop" in str(raw.GetCurrentPropertyValue(30159) or ""):
                    return "the page is loading"
            except Exception:
                pass
        return "the wait cursor is showing" if _busy_cursor() else None

    def _still_says(self, text):
        """Is an element of that name there yet? What was told of last can be gone, with an older text back in its place."""
        now = time.perf_counter()
        if now < self.said_at + 0.2:
            return self.said
        try:
            uia = _tree()._uia
            self.said = bool(uia.ElementFromHandle(self.hwnd).FindFirst(7, uia.CreatePropertyCondition(30005, text)))
        except Exception:
            self.said = False
        self.said_at = time.perf_counter()
        return self.said

    def _is_new_there(self, rect):
        """Does a place look different from before the action, and was it still then? A bar that was there already, or that
        ran already, tells nothing of this action."""
        middle = ((rect[0] + rect[2]) // 2 // TILE, (rect[1] + rect[3]) // 2 // TILE)
        if self.picture is None or middle in self.background():
            return False
        try:
            return self.picture.crop(rect).tobytes() != self.runtime.picture()[0].crop(rect).tobytes()
        except (OSError, ValueError):
            return False

    def _find_progress(self):
        try:
            uia = _tree()._uia
            return uia.ElementFromHandle(self.hwnd).FindFirst(7, uia.CreatePropertyCondition(30003, PROGRESS)) or None
        except Exception:
            return None

    # ---- the rules: what each kind of action should bring about. Each gives words once it is there, else None.

    def _opened(self, sight):
        return {h: w for h, w in sight.windows.items() if h not in self.windows}

    def _dialog(self, sight):
        """A window with a title bar that came up in the same program and holds the other one back, or None."""
        for hwnd, (pid, title, bar) in self._opened(sight).items():
            if not bar or pid != self.pid:
                continue
            owner = win32gui.GetWindow(hwnd, win32con.GW_OWNER)
            if not win32gui.IsWindow(self.hwnd) or not win32gui.IsWindowEnabled(self.hwnd) or owner == self.hwnd:
                return title or "(no title)"
        return None

    def _named_for_it(self, title):
        """Is a window what the pressed element was for? By its title, or by the "..." such names end with."""
        name = self.info.get("name") or ""
        return not _TROUBLE.search(title) and (shares_a_word(name, title) or name.rstrip().endswith(("...", "…")))

    def _pressed(self, sight):
        """Did the element itself take the press?"""
        now, was = sight.target, self.target
        if was and any(e.what == events.INVOKED and (e.element == was["id"] or e.name == was["name"]) for e in sight.heard):
            return True
        if was and now is None or self.menu and self.menu not in sight.windows:
            return True                 # it was there, and the press took it away
        return bool(was and now and (now["focused"] and not was["focused"] or now["enabled"] != was["enabled"]
                                     or now["name"] != was["name"]))

    def _windows_changed(self, sight):
        if self.hwnd in self.windows and not (win32gui.IsWindow(self.hwnd) and self.hwnd in sight.windows):
            return "the window closed"
        for hwnd, (_, title, bar) in self._opened(sight).items():
            if bar and title and self._named_for_it(title):
                return f"'{title}' opened"
        was, now = self.windows.get(self.hwnd, (0, ""))[1], sight.windows.get(self.hwnd, (0, ""))[1]
        if was != now and now:
            return f"the window is now '{now}'"
        return None

    def click(self, sight):
        now, was = sight.target, self.target
        kind = was["type"] if was else None
        if was and now:
            if was["ticked"] is not None:
                return None if now["ticked"] == was["ticked"] else f"it is {('off', 'on', 'half on')[now['ticked']]} now"
            if was["expanded"] in (0, 1, 2) and now["expanded"] != was["expanded"]:
                return "it is open now" if now["expanded"] else "it is closed now"
            if was["selected"] is not None and kind not in (EDIT, DOCUMENT):
                if now["selected"] and not was["selected"]:
                    return "it is selected now"
                if kind != MENU_ITEM and was["selected"] is False:
                    return self._windows_changed(sight)
            if kind in (EDIT, DOCUMENT):
                return self._has_focus(sight)
            if was["range"] is not None and now["range"] != was["range"]:
                return f"it is at {now['range']:g} now"
        elif self.raw is None and self.info.get("type") in ("Edit", "Document"):
            return self._has_focus(sight)
        effect = self._windows_changed(sight)
        if effect:
            return effect
        if not self._pressed(sight):
            return None                 # what changed can be something else's doing
        if was and now is None and kind != MENU_ITEM and not self.menu:
            return "it is gone"
        if was and now and now["name"] != was["name"] and now["name"]:
            return f"it is now '{now['name']}'"
        if was and now and was["enabled"] and not now["enabled"]:
            return "it is greyed out now"
        if sight.new_texts:
            return f"it was pressed, and the window now shows '{sight.new_texts[-1][:80]}'"
        others = [e for e in sight.heard if e.kind == "property" and e.what in (events.TOGGLE, events.RANGE, events.EXPAND)
                  and was and e.element != was["id"]]
        return f"it was pressed, and '{others[-1].name[:60]}' changed" if others else None

    def _has_focus(self, sight):
        """The field has the cursor. Where it had it before, only something seen after the click says that the
        click was taken."""
        if not sight.focus or not self.target:
            return None
        there = sight.focus["id"] == self.target["id"] or bool(sight.target and sight.target["focused"])
        if not there and sight.focus["type"] in (EDIT, DOCUMENT) and sight.focus["rect"] and self.rect:
            inner = sight.focus["rect"]
            there = _touches(inner, self.rect) and inner[0] >= self.target["rect"][0] - 4 and inner[2] <= self.target["rect"][2] + 4 \
                and inner[1] >= self.target["rect"][1] - 4 and inner[3] <= self.target["rect"][3] + 4
        if not there or self.target["focused"] and time.perf_counter() - self.sent < 0.1:
            return None
        return "the cursor is in it"

    def double_click(self, sight):
        for _, title, bar in self._opened(sight).values():
            if bar and title and not _TROUBLE.search(title):
                return f"'{title}' opened"
        changed = self._windows_changed(sight)
        if changed:
            return changed
        text = selection_of(sight.focus_raw) if sight.focus else None
        return f"'{text.strip()[:60]}' is selected" if text and text.strip() else None

    def triple_click(self, sight):
        text = selection_of(sight.focus_raw) if sight.focus else None
        return f"'{text.strip()[:60]}' is selected" if text and text.strip() else None

    def right_click(self, sight):
        for hwnd, (_, _, bar) in self._opened(sight).items():
            try:
                box, name = win32gui.GetWindowRect(hwnd), win32gui.GetClassName(hwnd)
            except win32gui.error:
                continue
            if name == "#32768" or not bar and self.point and _touches(_grown(box, 40), (*self.point, self.point[0] + 1, self.point[1] + 1)) \
                    and box[2] - box[0] > 20 and box[3] - box[1] > 20:
                return "a menu opened"
        if any(e.what == events.MENU_OPENED for e in sight.heard):
            return "a menu opened"
        if self.point:
            _, facts = at_point(self.point[0] + 8, self.point[1] + 8)
            if facts and facts["type"] in (MENU, MENU_ITEM) and _same(facts["name"]) not in self.known:
                return "a menu opened"
        return None

    def typed(self, sight):
        """The text is in the field with the cursor, and was not there as often before."""
        text = _plain(self.want["keys"])
        now = text_of(sight.focus_raw, sight.focus)
        if now is None or not text.strip():
            return None
        parts = [p for p in re.split(r"[\n\t]", text) if p.strip()]
        before = self.focus_text or "" if self.focus and sight.focus["id"] == self.focus["id"] else ""
        if text in now and now.count(text) > before.count(text):
            return "the text is in the field"
        if len(parts) > 1 and before != now and parts[-1] in now:
            return "the end of the text is in the field"
        return None

    def filled(self, sight):
        """input: the field holds the value, all of it."""
        now, want = text_of(self.raw, sight.target), _plain(self.want["value"])
        if now is None:
            return None
        return "the field holds the value" if (want in now if want else not now.strip("\n")) else None

    def scroll(self, sight):
        way, across = self.want["scroll"], self.want["scroll"] in ("left", "right")
        if self.scroller is not None:
            facts = element_facts(self.scroller)
            was, now = self.scroll_at, facts and facts["across" if across else "down"]
            if now is None or was is None:
                return None
            moved = now - was if way in ("down", "right") else was - now
            self._scroll_rest = now == self._scroll_last
            self._scroll_last = now
            return f"it moved to {now:.0f}%" if moved > 0 and self._scroll_rest else None
        if across or self.picture is None or not self._last_near:
            return None
        return "what it shows moved" if self._shifted(way) else None

    def _note_scroll(self):
        """What can be scrolled there, and where it stands."""
        self.scroller = self.scroll_at = self._scroll_last = None
        self._scroll_rest = False
        across = self.want["scroll"] in ("left", "right")
        raw = self.raw if self.raw is not None else at_point(*self.point)[0] if self.point else None
        walker = _tree()._uia.ControlViewWalker
        for _ in range(12):
            if raw is None:
                break
            facts = element_facts(raw)
            if facts and facts["scrolls_across" if across else "scrolls_down"]:
                self.scroller, self.scroll_at = raw, facts["across" if across else "down"]
                self.near = facts["rect"] or self.near
                return
            try:
                raw = walker.GetParentElement(raw) or None
            except Exception:
                break
        if self.runtime is not None and self.rect:
            try:
                self.picture = self.runtime.picture()[0]
            except OSError:
                pass

    def _at_end(self):
        """Was it at the end it was to be scrolled to before the input?"""
        if self.scroller is None or self.scroll_at is None:
            return False
        return self.scroll_at >= 99.9 if self.want["scroll"] in ("down", "right") else self.scroll_at <= 0.1

    def _shifted(self, way):
        """Did the picture there move up or down as a whole? Compared row by row."""
        import numpy as np

        try:
            now = self.runtime.picture()[0]
        except OSError:
            return False
        left, top, right, bottom = self.rect
        middle, height = (top + bottom) // 2, max(bottom - top, 240)
        box = (max(0, left), max(0, middle - height // 2), min(now.width, right), min(now.height, middle + height // 2))
        a, b = (np.asarray(p.crop(box)).astype(np.int32) @ np.array([1, 7, 49]) for p in (self.picture, now))
        a, b = a.sum(axis=1), b.sum(axis=1)
        if np.mean(a == b) > 0.9:
            return False
        speaks = np.flatnonzero(np.diff(a) != 0) + 1        # rows that differ from the one above
        for by in range(4, len(a) - 40):
            for sign in ((1,) if way == "down" else (-1,)):
                rows = speaks[(speaks - sign * by >= 0) & (speaks - sign * by < len(b))]
                if len(rows) >= 12 and np.mean(a[rows] == b[rows - sign * by]) >= 0.6:
                    return True
        return False

    def drag(self, sight):
        (x0, y0), (x1, y1) = self.want["start"], self.want["end"]
        was, now = self.dragged, element_facts(self.dragged_raw) if self.dragged_raw is not None else None
        if was and now and was["rect"] and now["rect"]:
            dx, dy = now["rect"][0] - was["rect"][0], now["rect"][1] - was["rect"][1]
            if (dx or dy) and abs(dx - (x1 - x0)) <= max(8, abs(x1 - x0) * 0.35) and abs(dy - (y1 - y0)) <= max(8, abs(y1 - y0) * 0.35) \
                    or dx * (x1 - x0) > 0 and abs(y1 - y0) < 12 or dy * (y1 - y0) > 0 and abs(x1 - x0) < 12:   # along a track
                return "what was dragged moved with the mouse"
        for raw, before in self.ranges:
            after = element_facts(raw)
            if after and after["range"] != before:
                return f"it is at {after['range']:g} now"
        text = selection_of(sight.focus_raw) if sight.focus else None
        return f"'{text.strip()[:60]}' is selected" if text and text.strip() else None

    def note_drag(self):
        self.dragged_raw, self.dragged = at_point(*self.want["start"])
        self.ranges, raw, walker = [], self.dragged_raw, _tree()._uia.ControlViewWalker
        for _ in range(4):
            facts = element_facts(raw)
            if facts is None:
                break
            if facts["range"] is not None:
                self.ranges.append((raw, facts["range"]))
            try:
                raw = walker.GetParentElement(raw) or None
            except Exception:
                break

    def hotkey(self, sight):
        """By what the shortcut is for. One that is not known here, or that does nothing one can ask about, is not
        verified."""
        keys = self.want["shortcut"]
        now_text = text_of(sight.focus_raw, sight.focus)
        moved = bool(sight.focus and self.focus and sight.focus["id"] != self.focus["id"])
        same_field = bool(sight.focus and self.focus and sight.focus["id"] == self.focus["id"])
        changed = same_field and now_text is not None and self.focus_text is not None and now_text != self.focus_text
        gone = self.hwnd in self.windows and self.hwnd not in sight.windows
        title = sight.windows.get(self.hwnd, (0, ""))[1]
        retitled = title != self.windows.get(self.hwnd, (0, ""))[1]
        opened = {h: w for h, w in self._opened(sight).items() if not _TROUBLE.search(w[1])}
        front = sight.front != self.front and sight.front in sight.windows
        if keys in ("alt+f4", "ctrl+w", "ctrl+f4"):
            return "the window closed" if gone else f"the window is now '{title}'" if retitled and keys != "alt+f4" else None
        if keys in ("ctrl+c", "ctrl+x", "ctrl+insert"):
            return "the clipboard has it" if _user32.GetClipboardSequenceNumber() != self.clipboard else None
        if keys in ("ctrl+v", "shift+insert", "ctrl+z", "ctrl+y", "backspace", "delete", "del", "ctrl+backspace", "space"):
            if keys == "space" and self.focus and sight.focus and same_field and self.focus["ticked"] is not None:
                return "it is ticked or not now" if sight.focus["ticked"] != self.focus["ticked"] else None
            return "the text changed" if changed else None
        if keys == "ctrl+a":
            text = selection_of(sight.focus_raw) if sight.focus else None
            return "all is selected" if text and now_text and _plain(text).strip() == now_text.strip()[:10000] else None
        if keys in ("tab", "shift+tab", "f6"):
            return f"the cursor is in '{sight.focus['name']}' now" if moved else None
        if keys in ("ctrl+s", "ctrl+shift+s"):
            was = self.windows.get(self.hwnd, (0, ""))[1]
            if any("save" in w[1].lower() for w in opened.values()):
                return "the window to save with opened"
            return "the mark of unsaved work is gone" if was.lstrip().startswith(("*", "●")) and title and not title.lstrip().startswith(("*", "●")) else None
        if keys in ("alt+tab", "win", "windows", "win+r", "win+s", "win+e", "win+i", "win+d", "ctrl+esc"):
            return "another window is in front" if front or opened and keys != "alt+tab" else None
        if keys in ("ctrl+n", "ctrl+t", "ctrl+o", "ctrl+p", "ctrl+shift+n"):
            return f"'{next(iter(opened.values()))[1]}' opened" if any(w[1] for w in opened.values()) else \
                f"the window is now '{title}'" if retitled else None
        if keys in ("ctrl+f", "ctrl+h", "ctrl+l", "f2", "f3", "alt+d"):
            return "the cursor is in a field" if moved and sight.focus["type"] in (EDIT, DOCUMENT) else None
        if keys in ("esc", "escape"):
            fewer = [h for h in self.windows if h not in sight.windows and self.windows[h][0] == self.pid]
            return "what was open closed" if fewer else None
        if keys in ("up", "down", "left", "right", "home", "end", "pageup", "pagedown", "pgup", "pgdn", "ctrl+home", "ctrl+end"):
            if moved:
                return f"'{sight.focus['name']}' has the cursor now"
            if same_field and any(sight.focus[k] != self.focus[k] for k in ("value", "range", "selected", "down", "across")):
                return "it moved"
            return None
        if keys in ("enter", "return", "ctrl+enter"):
            if gone:
                return "the window closed"
            named = next((w[1] for w in opened.values() if w[2] and w[1]), None)
            if named:
                return f"'{named}' opened"
            if retitled:
                return f"the window is now '{title}'"
            if changed and now_text.count("\n") > self.focus_text.count("\n"):
                return "a new line is there"
            if same_field and self.focus["expanded"] is not None and self.focus["expanded"] != sight.focus["expanded"]:
                return "it opened or closed"
            pressed = any(e.what == events.INVOKED for e in sight.heard)
            if (pressed or moved or changed and not now_text.strip()) and sight.new_texts:
                return f"it was taken, and the window now shows '{sight.new_texts[-1][:80]}'"
            return None
        if keys in ("alt+left", "alt+right", "f5", "ctrl+r"):
            return f"the window is now '{title}'" if retitled else None
        return None

    def switch(self, sight):
        return "it is in front" if sight.front == _root(self.want["hwnd"]) else None

    def launch(self, sight):
        """A window of the program that was started, by the program's name or the window's."""
        wanted = self.want["program"]
        seen = self._opened(sight)
        if sight.front != self.front and sight.front in sight.windows:
            seen[sight.front] = sight.windows[sight.front]      # a program of one copy brings its window up
        for hwnd, (pid, title, bar) in seen.items():
            if not (bar or title):
                continue
            name = _program_of(pid)
            if any(w in name or w in title.lower() or shares_a_word(w, title) for w in wanted):
                if not answers(hwnd):
                    self.at_work = f"'{title or name}' is starting"
                    continue
                self.hwnd, self.near = hwnd, win32gui.GetWindowRect(hwnd)
                return f"'{title or name}' is open"
            if bar and hwnd not in self.windows and self.other is None:
                self.other = (title, time.perf_counter())
        return None

    def _as_asked(self, sight):
        """The caller said what should come: a text, or a window."""
        if self.want_window:
            title = next((w[1] for h, w in sight.windows.items() if self.want_window in _same(w[1])
                          and self.windows.get(h, (0, ""))[1] != w[1]), None)
            return f"'{title}' is open" if title else None
        if any(self.want_text in name for name in self.known):
            return None                 # it was there before: it says nothing
        text = next((t for t in sight.new_texts if self.want_text in _same(t)), None) or \
            next((w[1] for h, w in sight.windows.items() if self.want_text in _same(w[1]) and self.windows.get(h, (0, ""))[1] != w[1]), None)
        return f"the window shows '{text[:80]}'" if text else None

    # ---- looking

    def there(self):
        """Is it so already? One look, without waiting."""
        try:
            return bool(answers(self.hwnd) and getattr(self, self.action)(self._look([])))
        except Exception:
            return False

    def finish(self):
        """Watch until the outcome is known. Gives an Outcome."""
        rule = self._as_asked if self.want_text or self.want_window else getattr(self, self.want.get("rule", self.action))
        settle, look_at, start = settle_seconds(), 0.0, time.perf_counter()
        end = start + self.cap          # from the end of the input: a long text takes a while to type
        longest = start + max(SLOW, self.cap)
        met, met_at, dialog, dialog_at, looked = None, 0.0, None, 0.0, 0.0
        heard, areas = 0, []
        while True:
            now = time.perf_counter()
            if self.observer.stopped():
                return self._outcome("unverified", "stopped by the user before the outcome was known", now)
            fresh = self._areas()
            areas += fresh
            count = len(events.listener.since(self.sent))
            if (areas or count != heard) and now >= looked + LOOK / 2 or now >= look_at or now >= end:
                heard, look_at = count, now + LOOK
                if not answers(self.hwnd):
                    self.at_work, end = "the program does not answer yet", max(end, longest)
                    met = None
                    if time.perf_counter() < end:
                        time.sleep(POLL)
                        continue
                    return self._outcome("unverified", self.at_work, time.perf_counter())
                began = time.perf_counter()
                sight = self._look(areas)
                looked = time.perf_counter()
                areas, took = [], looked - began
                if took > 0.15:         # it did not answer meanwhile: that time was no time to see anything in
                    end = min(max(end, longest), end + took)
                why = rule(sight)
                self.at_work = self._working(sight) or (self.at_work if self.action == "launch" and not why else None)
                if self.at_work:
                    end = max(end, longest)
                    why = why if self.action in ("filled", "typed") else None
                if why and met is None:
                    met_at = time.perf_counter()
                met = why
                found = None if self.action in ("launch", "switch") else self._dialog(sight)
                if found and met and (self.action == "double_click" or self._named_for_it(found)):
                    found = None
                elif found:
                    met = None              # whatever else it did: something came in between
                if found and dialog is None:
                    dialog_at = time.perf_counter()
                dialog = found
                now = time.perf_counter()
            if met or dialog:
                since = met_at if met else dialog_at
                # A dialog can be the first of two things to come: it is given twice the rest.
                rest = settle if met else max(2 * settle, 0.1)
                quiet = now >= max(since, self._last_near) + rest and now >= self._last_far + rest / 2
                if quiet or now >= since + SETTLE_MAX:
                    sight = self._look(self._areas())         # is it still so?
                    if met and rule(sight):
                        return self._outcome("verified", met, met_at, settled=quiet)
                    if dialog and self._dialog(sight):
                        asked = "" if self._named_for_it(dialog) else ", which was not what this action is for"
                        return self._outcome("unverified", f"a dialog '{dialog}' opened{asked}", dialog_at, dialog=dialog, settled=quiet)
                    met = dialog = None
            elif self.action == "scroll" and now >= start + 0.3 and self._at_end():
                return self._outcome("unverified", "nothing moved: it is at that end already", now)
            elif self.other and now >= self.other[1] + 3:
                return self._outcome("unverified", f"'{self.other[0]}' opened, which may not be what was started", now)
            elif now >= end:
                seen = f"it is still at work: {self.at_work}" if self.at_work else self._what_was_seen(sight)
                return self._outcome("unverified", seen, now)
            time.sleep(POLL)

    def _what_was_seen(self, sight):
        pressed = self._pressed(sight) if self.target else False
        if pressed:
            return "the element took the press, but no result of it was seen"
        if sight.new_texts:
            return f"nothing says that it was done, though the window now shows '{sight.new_texts[-1][:80]}'"
        return "the screen changed, but nothing says that it was done" if self.first_change else "nothing changed"

    def _outcome(self, status, detail, at, dialog=None, settled=True):
        now = time.perf_counter()
        ms = lambda t: round((t - self.sent) * 1000, 2)                     # noqa: E731
        out = Outcome(status, detail, self.action, dialog, settled, self.frame, self.runtime.sequence if self.runtime else 0,
                      {"first_change": ms(self.first_change) if self.first_change else None,
                       "verified": ms(at) if status == "verified" else None,
                       "settling": round((now - at) * 1000, 2) if status == "verified" else None, "returned": ms(now)})
        self.observer.note(self, out)
        logger.info("observe: %s: %s: %s %s", self.action, status, detail, out.times)
        return out


def _program_of(pid):
    import psutil

    try:
        return psutil.Process(pid).name().lower().removesuffix(".exe")
    except psutil.Error:
        return ""


def programs_in(command):
    """The names a shell command starts programs by, in lower case, or [] when it starts none that would show."""
    if not _STARTS.search(command or "") or re.search(r"(?i)-WindowStyle\s+(Hidden|Minimized)|-NoNewWindow|-Wait\b|/b\s|/wait", command):
        return []
    words = re.findall(r"[\"']([^\"']+)[\"']|(\S+)", command)
    names = []
    for quoted, bare in words:
        word = (quoted or bare).strip("&;,()")
        if not word or word.startswith("-") or word.startswith("/"):
            continue
        name = re.split(r"[\\/]", re.sub(r"(?i)^https?://(www\.)?", "", word).rstrip("\\/"))[-1]
        name = re.sub(r"(?i)\.(exe|lnk|appref-ms|msc|cpl)$", "", name).rstrip(":").lower()
        if name in ("start", "start-process", "saps", "ii", "invoke-item", "maximized", "normal", "cmd", "shell") or len(name) < 3:
            continue
        names.append({"calc": "calculator", "mspaint": "paint"}.get(name, name))
        names += [name] if names[-1] != name else []
    return names


class Observer:
    """Watches the actions of one controller, and remembers how they went."""

    def __init__(self, stop_event=None, keep=200):
        self.stop_event, self.keep = stop_event, keep
        self.outcomes, self.spans = [], []      # the last ones; and when each action went on

    def stopped(self):
        return bool(self.stop_event and self.stop_event.is_set())

    def note(self, watch, outcome):
        self.outcomes = self.outcomes[1 - self.keep:] + [outcome]
        self.spans = self.spans[-20:] + [(watch.sent - 0.3, time.perf_counter() + 0.05)]     # the mouse was on its way there

    def begin(self, action, info=None, mapping=None, **want):
        """Note how things are. Gives a Watch, or None when the waits are fixed or nothing can be watched; its `sent`
        is the moment of the input."""
        if not adaptive():
            return None
        try:
            watch = Watch(self, action, info, mapping, **want)
            if action == "drag":
                watch.note_drag()
            watch.sent = time.perf_counter()
            return watch
        except Exception as e:              # an action is not lost for want of watching it: the fixed wait takes over
            logger.warning("observe: %s is not watched: %r", action, e)
            return None

    def ready(self):
        """An action may come soon: the screen is captured from now on, so that what keeps moving on it is known."""
        if adaptive():
            runtime.shared()

    def rest(self):
        """Wait until the screen is still, but no longer than for an action: after something with no outcome of its own to
        look for."""
        source, began, settle = runtime.shared(), time.perf_counter(), settle_seconds()
        while time.perf_counter() < began + SETTLE_MAX and not self.stopped():
            time.sleep(POLL)
            last = source.changes(began)[-1:] if source else []
            if time.perf_counter() >= (last[0][0] if last else began) + settle:
                return

    def end(self, watch, result, fixed_wait):
        """The end of an action: `result` with how it went. With no watch, the fixed wait as it always was."""
        if watch is None:
            time.sleep(fixed_wait)
            return result
        try:
            outcome = watch.finish()
        except Exception as e:
            logger.warning("observe: %s was lost sight of: %r", watch.action, e)
            time.sleep(max(0.0, watch.sent + max(fixed_wait, CAP) - time.perf_counter()))
            outcome = watch._outcome("unverified", f"it could not be watched: {e}", time.perf_counter())
        result["verification"] = outcome.status
        result["observed"] = outcome.detail
        if outcome.dialog:
            result["dialog"] = outcome.dialog
        if outcome.status == "unverified":
            result["message"] = (f"The input was sent, but its outcome is not confirmed: {outcome.detail}. "
                                 "Look at the screen before doing it again: it may have worked.")
        return result
