"""Elements by what they are: find, read, wait for, and use them without bringing their window to the front."""

from __future__ import annotations

import itertools
import time
from typing import Any

import anyio
from mcp.types import CallToolResult

from .core import STATE, _tool_err, mcp
from .windows import _answer, _failed

KEEP = 1000                         # found elements that can still be used by their id
_numbers = itertools.count(1)


def _keep(found: dict[str, Any], want: dict[str, Any]) -> dict[str, Any]:
    """Give a found element its id, and say what a caller needs to tell it from others."""
    from AutoCua.windows.engine import locate

    element_id = f"f{next(_numbers)}"
    STATE.found[element_id] = found
    while len(STATE.found) > KEEP:
        STATE.found.pop(next(iter(STATE.found)))
    told = {"element_id": element_id, "name": found["name"][:200], "type": found["type"], "rect": list(found["rect"]),
            "enabled": found["enabled"], "visible": found["visible"]}
    told.update({key: found[key] for key in ("automation_id", "class_name") if found[key]})
    other = locate.differs(found, want)
    if other:
        told["differs"] = other
    return told


def _kept(element_id: str) -> dict[str, Any]:
    """An element by its id: f... from desktop_find, or a number of the latest desktop_scan."""
    element_id = str(element_id)
    if element_id in STATE.found:
        return STATE.found[element_id]
    if element_id.startswith("f"):
        raise ValueError(f"Element {element_id} is not known: call desktop_find again")
    info = (STATE.desktop_controller.elements_mapping if STATE.desktop_controller else {}).get(element_id)
    if info is None:
        raise ValueError(f"Element {element_id} is not in the latest scan. Use desktop_find, or desktop_scan again")
    raw = info["element"].element_info.element if info.get("element") is not None else None
    from AutoCua.windows.engine.target import _window_of

    rect = info["rect"]
    hwnd = (_window_of(raw) if raw is not None else 0) or STATE.desktop_scan_hwnd
    if not hwnd:
        raise ValueError(f"The window of element {element_id} cannot be told: use desktop_find")
    return {"raw": raw, "hwnd": hwnd, "name": info.get("name") or "", "type": info.get("type") or "", "automation_id": "", "class_name": "",
            "rect": (rect.left, rect.top, rect.right, rect.bottom), "enabled": True, "visible": True, "password": False,
            "handle": (raw.CurrentNativeWindowHandle or 0) if raw is not None else 0}


def _want(automation_id, control_id, name, type, class_name) -> dict[str, Any]:
    return {key: value for key, value in (("automation_id", automation_id), ("control_id", control_id), ("name", name),
                                          ("type", type), ("class_name", class_name)) if value not in (None, "")}


def _one(element_id, window, want) -> dict[str, Any]:
    """The one element that is meant. Several, or none, is an error: nothing is guessed."""
    from AutoCua.windows.engine import locate, windowing

    if element_id:
        return _kept(element_id)
    found, _ = locate.find(windowing.resolve(window), want, ocr=False)
    if not found:
        raise ValueError("No such element in that window. Nothing was done")
    if len(found) > 1:
        raise windowing.WindowError(f"{len(found)} elements fit. Nothing was done: give one's element_id",
                                    [_keep(f, want) for f in found[:10]])
    return found[0]


async def _poll(check, seconds: float):
    """check() on the desktop's thread again and again, so that other calls get their turn between, until it gives something."""
    from AutoCua.windows.safety import guard

    def _once():
        guard.not_stopped()
        with STATE.desktop_lock:
            return check()

    end = time.monotonic() + seconds
    while True:
        began = time.monotonic()
        got = await anyio.to_thread.run_sync(STATE.on_desktop, _once)
        if got is not None or time.monotonic() >= end:
            return got
        # A window that takes long to read is not read without a pause.
        await anyio.sleep(max(0.0, min(max(0.15, time.monotonic() - began), end - time.monotonic())))


@mcp.tool()
async def desktop_find(
    window: str | int | None = None,
    name: str | None = None,
    type: str | None = None,
    automation_id: str | None = None,
    control_id: int | None = None,
    class_name: str | None = None,
    ocr: bool = True,
    wait_seconds: float = 1.0,
    limit: int = 10,
) -> CallToolResult:
    """Find elements of a window by what they are. Faster and surer than a scan when you know what you look for, and the
    window need not be in front. Give what you know: `name` (or a part of it), `type` (Button, Edit, CheckBox, ...),
    `automation_id`, `control_id`, `class_name`. `window` as for `desktop_window`; without it, the app in front.
    It tries the surest way first: all of it, automation id, control id, name, a part of the name, class, then with `ocr` the
    words on the primary monitor. `matched_by` says which found it. `differs` lists what is other than you asked: check it
    before you use that element.
    Each `element_id` (f1, f2, ...) goes on meaning that element. Use it with `desktop_action`, `desktop_background_action`,
    `desktop_read_element` and `desktop_wait_for`; it needs no scan_id. It looks for up to `wait_seconds`."""
    want = _want(automation_id, control_id, name, type, class_name)

    def _look():
        from AutoCua.windows.engine import locate, windowing

        hwnd = windowing.resolve(window)
        found, way = locate.find(hwnd, want, ocr)
        if not found:
            return None
        most = max(1, min(50, limit))
        return {"found": len(found), "matched_by": way, "window": windowing.win32gui.GetWindowText(hwnd), "hwnd": hwnd,
                "elements": [_keep(f, want) for f in found[:most]]}

    try:
        got = await _poll(_look, min(30.0, max(0.0, wait_seconds)))
        return _answer(got) if got else _tool_err("No such element in that window", looked_for=want)
    except Exception as exc:
        return _failed(exc)


@mcp.tool()
async def desktop_read_element(
    element_id: str | None = None,
    window: str | int | None = None,
    name: str | None = None,
    type: str | None = None,
    automation_id: str | None = None,
    control_id: int | None = None,
    class_name: str | None = None,
    max_chars: int = 4000,
) -> CallToolResult:
    """How one element is now: its text, and whether it is enabled, visible, checked, selected, expanded, focused.
    By `element_id` (of `desktop_find` or the latest `desktop_scan`), or by what it is, as in `desktop_find`. What a password
    field holds is never read."""
    want = _want(automation_id, control_id, name, type, class_name)

    def _run():
        from AutoCua.windows.engine import locate

        with STATE.desktop_lock:
            found = _one(element_id, window, want)
            if found["raw"] is None:
                return {"element": {"name": found["name"], "type": found["type"], "rect": list(found["rect"])},
                        "note": "Read from the screen when it was found: it has no state to ask for"}
            now = locate.read(found["raw"], max(1, min(100000, max_chars)))
            if now is None:
                raise ValueError("The element is gone")
            return {"element": now}

    try:
        return _answer(await anyio.to_thread.run_sync(STATE.on_desktop, _run))
    except Exception as exc:
        return _failed(exc)


@mcp.tool()
async def desktop_wait_for(
    text: str | None = None,
    window: str | int | None = None,
    element_id: str | None = None,
    name: str | None = None,
    type: str | None = None,
    automation_id: str | None = None,
    control_id: int | None = None,
    class_name: str | None = None,
    state: str = "present",
    timeout_seconds: float = 10.0,
    ocr: bool = False,
) -> CallToolResult:
    """Wait until something is so, in place of looking again and again. What to wait for:
    - an element, by `element_id` or by what it is, as in `desktop_find`. With `text`: until that element holds the text.
    - `text` alone: a text anywhere in the window (`ocr`: also in its picture, on the primary monitor).
    - `window` alone: a window with this in its title.
    `state`: present, gone, or for an element enabled, disabled, checked, unchecked. `met` in the answer says whether it came.
    At most 50 seconds in one call: call it again to go on waiting."""
    want = _want(automation_id, control_id, name, type, class_name)

    def _is(found, wanted):
        """Whether an element is as wanted now."""
        from AutoCua.windows.engine import locate

        now = locate.read(found["raw"]) if found["raw"] is not None else None
        if now is None:
            return wanted == "gone"
        holds = text is None or " ".join(text.lower().split()) in " ".join(f"{now['name']} {now.get('text', '')}".lower().split())
        if wanted in ("present", "gone"):
            return (holds and (now["visible"] or text is not None)) == (wanted == "present")
        return holds and {"enabled": now["enabled"], "disabled": not now["enabled"], "checked": now.get("checked") is True,
                          "unchecked": now.get("checked") is False}[wanted]

    def _look():
        from AutoCua.windows.engine import locate, windowing

        wanted = state.strip().lower()
        if element_id:
            return {"met": True} if _is(_kept(element_id), wanted) else None
        try:
            hwnd = windowing.resolve(window)
        except windowing.WindowError as e:
            if e.candidates and (want or text):
                raise
            there = bool(e.candidates)          # several windows with this title: one is there
            return {"met": True} if there == (wanted == "present") and (there or wanted == "gone") else None
        if want:
            found, _ = locate.find(hwnd, want, ocr=False)
            if wanted == "gone":
                good = not any(not _is(f, "gone") for f in found)
                return {"met": True} if good else None
            found = [f for f in found if _is(f, wanted)]
            return {"met": True, "elements": [_keep(f, want) for f in found[:5]]} if found else None
        if text:
            return {"met": True} if locate.says(hwnd, text, ocr) == (wanted == "present") else None
        return {"met": True, "hwnd": hwnd} if wanted == "present" else None

    try:
        wanted, element = state.strip().lower(), bool(element_id or want)
        if wanted not in ("present", "gone", "enabled", "disabled", "checked", "unchecked"):
            raise ValueError(f"Unknown state {state!r}")
        if not element and wanted not in ("present", "gone"):
            raise ValueError(f"{wanted} is for an element: say which")
        if not element and not text and window in (None, ""):
            raise ValueError("Say what to wait for: an element, a text or a window")
        began = time.monotonic()
        got = await _poll(_look, min(50.0, max(0.0, timeout_seconds)))
        return _answer({**(got or {"met": False}), "waited_seconds": round(time.monotonic() - began, 2)})
    except Exception as exc:
        return _failed(exc)


@mcp.tool()
async def desktop_background_action(
    action: str,
    element_id: str | None = None,
    window: str | int | None = None,
    name: str | None = None,
    type: str | None = None,
    automation_id: str | None = None,
    control_id: int | None = None,
    class_name: str | None = None,
    text: str | None = None,
    direction: str | None = None,
    wait_seconds: float = 1.0,
) -> CallToolResult:
    """Use an element of the user's desktop without their mouse and keyboard, and without bringing its window to the front, so
    that they can go on working. `action`: click, right_click, input (`text` in place of what the field holds), scroll
    (`direction`: up, down, left, right, by a page).
    The element: `element_id` (of `desktop_find` or the latest `desktop_scan`), or what it is, as in `desktop_find`; it must be the
    only one. Not every program allows this. `verification` "unverified" means nothing was seen to change: read the element or
    look before you do it again, and use `desktop_action` if it did not work. There are no shortcuts here. `came_in_front`
    names a window that came to the front all the same."""
    want = _want(automation_id, control_id, name, type, class_name)

    def _run():
        from AutoCua.windows import safety
        from AutoCua.windows.engine import quiet

        act = action.strip().lower()
        if act not in ("click", "right_click", "input", "scroll"):
            raise ValueError(f"Unsupported background action: {action!r}")
        if act == "input" and text is None:
            raise ValueError("text is required for input")
        with STATE.desktop_lock:
            found = _one(element_id, window, want)
            safety.check_window(found["hwnd"], {"input": "Type"}.get(act, act.replace("_", " ").capitalize()))
            wait = min(30.0, max(0.1, wait_seconds))
            if act == "input":
                res = quiet.type_into(found, text, wait)
            elif act == "scroll":
                res = quiet.scroll(found, (direction or "").strip().lower(), wait)
            else:
                res = quiet.click(found, act == "right_click", wait)
            safety.log.note(verification=res["verification"])
            return res

    try:
        return _answer(await anyio.to_thread.run_sync(STATE.on_desktop, _run))
    except Exception as exc:
        return _failed(exc)
