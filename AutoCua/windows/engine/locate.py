"""Find an element of a window by what it is, in place of a number of a scan, and say how it is now.

The program is asked itself (UI Automation), so the window need not be in front. The ways go from the surest to the
weakest: all that was given, automation id, control id, name, a part of the name, class; then the words on the screen
(OCR). The first way that finds something counts. What found things differ in from what was asked is told, and when
there are several, all of them are given: it is never guessed."""
import ctypes
import threading
from ctypes import wintypes

import win32gui

from . import observe

KEYS = ("automation_id", "control_id", "name", "type", "class_name")
_PROPS = {"automation_id": 30011, "class_name": 30012, "name": 30005}
_READ = (30001, 30003, 30005, 30010, 30011, 30012, 30019, 30020, 30022)
MOST = 5000                 # elements looked through for a part of a name

_local = threading.local()
_EACH = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def _tree():
    from ..tree import element
    return element


def _request():
    if not hasattr(_local, "request"):
        _local.request = _tree()._uia.CreateCacheRequest()
        for prop in _READ:
            _local.request.AddProperty(prop)
    return _local.request


def type_id(name):
    """The number of a control type by its name (Button, Edit, ...)."""
    for number, known in _tree()._UIA_ID_TO_NAME.items():
        if known.lower() == str(name).strip().lower():
            return number
    raise ValueError(f"Unknown type {name!r}. Known: {', '.join(sorted(_tree()._UIA_ID_TO_NAME.values()))}")


def _found(raw, hwnd):
    """What is kept of an element read with _request()."""
    box = raw.CachedBoundingRectangle
    return {"raw": raw, "hwnd": hwnd, "name": raw.CachedName or "", "type": _tree()._UIA_ID_TO_NAME.get(raw.CachedControlType, "Custom"),
            "automation_id": raw.CachedAutomationId or "", "class_name": raw.CachedClassName or "",
            "rect": (box.left, box.top, box.right, box.bottom), "enabled": bool(raw.CachedIsEnabled),
            "visible": not raw.CachedIsOffscreen and box.right > box.left and box.bottom > box.top,
            "password": bool(raw.CachedIsPassword), "handle": raw.CachedNativeWindowHandle or 0}


def _list(array, hwnd, most=MOST):
    out = []
    for i in range(min(array.Length if array else 0, most)):
        try:
            out.append(_found(array.GetElement(i), hwnd))
        except Exception:
            continue                    # it went just now
    return out


def _window(hwnd):
    if not observe.answers(hwnd, 500):
        raise ValueError("The program does not answer now: it is busy or hangs. Nothing was done")
    return _tree()._uia.ElementFromHandle(hwnd)


def all_in(hwnd):
    """All elements of a window that a user can tell apart."""
    return _list(_window(hwnd).FindAllBuildCache(4, _tree()._uia.ControlViewCondition, _request()), hwnd)


def _exact(hwnd, want):
    uia, conditions = _tree()._uia, []
    for key, value in want.items():
        if key == "type":
            conditions.append(uia.CreatePropertyCondition(30003, type_id(value)))
        else:
            conditions.append(uia.CreatePropertyConditionEx(_PROPS[key], str(value), 1))        # big or small letters
    condition = conditions[0]
    for more in conditions[1:]:
        condition = uia.CreateAndCondition(condition, more)
    return _list(_window(hwnd).FindAllBuildCache(4, condition, _request()), hwnd)


def _by_control_id(hwnd, number):
    handles = []
    user32 = ctypes.windll.user32

    def each(child, _):
        if user32.GetDlgCtrlID(wintypes.HWND(child)) == int(number):
            handles.append(child)
        return True

    user32.EnumChildWindows(wintypes.HWND(hwnd), _EACH(each), 0)
    out = []
    for child in handles:
        try:
            out.append(_found(_tree()._uia.ElementFromHandleBuildCache(child, _request()), hwnd))
        except Exception:
            continue
    return out


def _by_sight(hwnd, text):
    """The words on the screen, where the window itself shows. Only the primary monitor is read."""
    from ..tree.ocr_detection import OCRScanner
    from .capture import grab

    text, scanner, out = " ".join(str(text).lower().split()), OCRScanner(), []
    scanner.scan()
    picture = None
    for line in scanner.get_lines() or []:
        if text not in " ".join(line["text"].lower().split()):
            continue
        x, y = (line["left"] + line["right"]) // 2, (line["top"] + line["bottom"]) // 2
        at = win32gui.WindowFromPoint((int(x), int(y)))
        if not at or win32gui.GetAncestor(at, 2) != hwnd:
            continue
        picture = picture or grab()
        out.append({"raw": None, "hwnd": hwnd, "name": line["text"], "type": "OCR_TEXT", "automation_id": "", "class_name": "",
                    "rect": tuple(int(line[side]) for side in ("left", "top", "right", "bottom")), "enabled": True, "visible": True,
                    "password": False, "handle": 0, "picture": picture})
    return out


def _useful(found):
    """Without the words inside a button of the same name; of the rest, those on show if there are any."""
    solid = [f for f in found if f["type"] != "Text"]
    inside = lambda a, b: a[0] >= b[0] and a[1] >= b[1] and a[2] <= b[2] and a[3] <= b[3]
    found = [f for f in found if f["type"] != "Text" or not any(inside(f["rect"], s["rect"]) for s in solid)]
    return [f for f in found if f["visible"]] or found


def find(hwnd, want, ocr=True):
    """(what was found, by which way). `want`: some of KEYS. A name may be a part of one."""
    want = {key: value for key, value in want.items() if value not in (None, "")}
    unknown = set(want) - set(KEYS)
    if unknown or not want:
        raise ValueError(f"Say what to find by: {', '.join(KEYS)}")
    kind = {"type": want["type"]} if "type" in want else {}
    if kind:
        type_id(want["type"])           # a mistake in it is told before anything is looked for
    plain = {key: value for key, value in want.items() if key != "control_id"}
    ways = []
    if "control_id" not in want and len(plain) > 1:
        ways.append(("all of it", lambda: _exact(hwnd, plain)))
    if "automation_id" in want:
        ways.append(("automation_id", lambda: _exact(hwnd, {"automation_id": want["automation_id"], **kind})))
    if "control_id" in want:
        ways.append(("control_id", lambda: [f for f in _by_control_id(hwnd, want["control_id"])
                                            if not kind or f["type"].lower() == want["type"].strip().lower()]))
    if "name" in want:
        part = str(want["name"]).strip().lower()
        ways.append(("name", lambda: _exact(hwnd, {"name": want["name"], **kind})))
        ways.append(("part of the name", lambda: [f for f in all_in(hwnd) if part and part in f["name"].lower()
                                                  and (not kind or f["type"].lower() == want["type"].strip().lower())]))
        if ocr and not kind:
            ways.append(("the words on the screen", lambda: _by_sight(hwnd, want["name"])))
    # By class or type alone only when nothing better was given: with a name that is not there, it would be another one.
    if set(want) <= {"class_name", "type"}:
        ways.append(("class_name" if "class_name" in want else "type", lambda: _exact(hwnd, want)))
    for way, look in ways:
        found = _useful(look())
        if found:
            return found, way
    return [], None


def differs(found, want):
    """What of `want` a found element does not have, as it is instead."""
    out = {}
    for key in ("automation_id", "name", "type", "class_name"):
        asked = want.get(key)
        if asked in (None, "") or found["type"] == "OCR_TEXT":
            continue
        same = str(asked).strip().lower() in found[key].lower() if key == "name" else str(asked).strip().lower() == found[key].lower()
        if not same:
            out[key] = found[key]
    return out


def read(raw, most=4000):
    """How an element is now: its text, value and state. None when it is gone. What a password field holds is not read."""
    facts = observe.element_facts(raw)
    if facts is None:
        return None
    text = observe.text_of(raw, facts)
    out = {"name": facts["name"] or "", "type": _tree()._UIA_ID_TO_NAME.get(facts["type"], "Custom"), "enabled": bool(facts["enabled"]),
           "visible": not facts["offscreen"], "focused": bool(facts["focused"]), "rect": facts["rect"]}
    if facts["password"]:
        out["password"] = True
    elif text is not None:
        out["text"], out["text_length"] = text[:most], len(text)
    if facts["ticked"] is not None:
        out["checked"] = {0: False, 1: True}.get(facts["ticked"], "partly")
    if facts["selected"] is not None:
        out["selected"] = bool(facts["selected"])
    if facts["expanded"] in (0, 1, 2):
        out["expanded"] = {0: False, 1: True, 2: "partly"}[facts["expanded"]]
    if facts["range"] is not None:
        out["value"] = facts["range"]
    return out


def says(hwnd, text, ocr=False):
    """Whether a window shows a text: in an element's name or value, or with `ocr` on the screen."""
    text = " ".join(str(text).lower().split())
    plain = lambda s: " ".join(str(s or "").lower().split())
    found = all_in(hwnd)
    if any(f["visible"] and text in plain(f["name"]) for f in found):
        return True
    for f in found:
        if f["visible"] and f["type"] in ("Edit", "Document", "ComboBox") and not f["password"]:
            if text in plain(observe.text_of(f["raw"], observe.element_facts(f["raw"]))):
                return True
    return bool(ocr and _by_sight(hwnd, text))
