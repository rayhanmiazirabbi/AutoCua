"""Is an element still what the scan said it is? Asked right before a click or an input: a scan is seconds old by
then, and with a kept tree (tree/incremental.py) parts of it are older. It takes a few milliseconds."""
import asyncio
import ctypes
import difflib
import re
from ctypes import wintypes

import win32gui

NAME, AUTOMATION_ID, CLASS_NAME, DESCRIPTION, RECTANGLE, OFFSCREEN = 30005, 30011, 30012, 30094, 30001, 30022
PROCESS, ENABLED = 30002, 30010
GA_ROOT, GW_OWNER = 2, 4
OCR_PAD = 16


def _plain(text):
    """A name as the scan writes it, without its numbers: "Inbox (3)" and "Inbox (4)" are one target."""
    text = "".join(c for c in str(text or "") if ord(c) >= 32 and ord(c) != 0x200E)
    return re.sub(r"\d+", "#", text).strip()


def what_changed(info):
    """None when the element is still there, else what became of it in a few words. `info` is its entry in the
    scan's elements_mapping. Whatever cannot be told counts as still there."""
    if info.get("element") is None:
        return _text_changed(info)
    try:
        raw = info["element"].element_info.element
    except Exception:
        return None
    try:
        left, top, width, height = raw.GetCurrentPropertyValue(RECTANGLE)
        offscreen = raw.GetCurrentPropertyValue(OFFSCREEN)
    except Exception:
        return "is gone"
    if width <= 0 or height <= 0:
        return "is gone"
    if offscreen:
        return "is out of view now"
    if info.get("visibility", "full") == "full":        # of one cut off by its container, the middle can be elsewhere
        behind = what_covers(raw, (left + width / 2, top + height / 2))
        if behind:
            return behind
    try:
        if info.get("active") and not raw.GetCurrentPropertyValue(ENABLED):
            return "is greyed out now"
    except Exception:
        pass
    if info.get("type") in ("Edit", "Document") or not info.get("name"):
        return None                         # some are named by the text in them
    now = []
    for prop in (NAME, AUTOMATION_ID, CLASS_NAME, DESCRIPTION):     # the names a scan gives, in its order
        try:
            now.append(raw.GetCurrentPropertyValue(prop))
        except Exception:
            continue
        if _plain(now[-1]) == _plain(info["name"]):
            return None
    return f"is now '{now[0]}'" if now and now[0] else None


def what_covers(raw, point):
    """The window that a click at a place of an element would go to instead of the element's own, in a few words; None
    when it would reach it."""
    at = ctypes.windll.user32.WindowFromPoint(wintypes.POINT(int(point[0]), int(point[1])))
    try:
        top = win32gui.GetAncestor(at, GA_ROOT)
        title = win32gui.GetWindowText(top)
        if not win32gui.IsWindowEnabled(top):
            return f"is held back: '{title}' has a dialog open"
        from ..tree.element import _uia
        found = _uia.ElementFromPoint(wintypes.POINT(int(point[0]), int(point[1])))
        if found.GetCurrentPropertyValue(PROCESS) != raw.GetCurrentPropertyValue(PROCESS):
            # A page's own process, or a frame's, differs from its window's: what counts is whose window it is.
            return None if _window_of(raw) in (0, top) else f"is covered by '{title}'"
        owner = win32gui.GetWindow(top, GW_OWNER)
        if owner and not win32gui.IsWindowEnabled(owner) and _window_of(raw) not in (0, top):
            return f"is behind the dialog '{title}'"
    except Exception:
        return None
    return None


def _window_of(raw):
    """The top-level window an element is in, 0 when that cannot be told."""
    from ..tree.element import _uia
    walker = _uia.RawViewWalker
    for _ in range(64):
        if not raw:
            return 0
        handle = raw.CurrentNativeWindowHandle
        if handle:
            return win32gui.GetAncestor(handle, GA_ROOT)
        raw = walker.GetParentElement(raw)
    return 0


def _text_changed(info):
    """The same for text that OCR read: the picture there, and when it is another one, the text in it."""
    seen, rect = info.get("picture"), info["rect"]
    if seen is None:
        return None
    from .capture import grab
    try:
        now = grab()
        box = (max(0, rect.left - OCR_PAD), max(0, rect.top - OCR_PAD),
               min(now.width, rect.right + OCR_PAD), min(now.height, rect.bottom + OCR_PAD))
        if now.size != seen.size or now.crop(box).tobytes() == seen.crop(box).tobytes():
            return None
        from ..tree.ocr_detection import _run_ocr
        text = " ".join(line["text"] for line in asyncio.run(_run_ocr(now.crop(box))))
    except Exception:
        return None
    was, text = _plain(info["name"]).lower(), _plain(text).lower()
    if not was or was in text or difflib.SequenceMatcher(None, was, text).ratio() >= 0.5:
        return None
    return f"now reads '{text}'" if text else "is gone"
