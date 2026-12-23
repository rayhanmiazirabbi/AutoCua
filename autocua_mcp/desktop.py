"""The user's own desktop: scan, look, act, watch."""

from __future__ import annotations

import time
from typing import Any

import anyio
from mcp.types import CallToolResult

from .core import STATE, _check_element, _focus_app, _foreground_title, _grab_primary, _mouse, _new_scan_id, _reencode_b64_if_needed, _refocus_scanned, _resize_image_to_jpeg_b64, _tool_err, _tool_ok, _truncate, mcp
from .windows import _failed


@mcp.tool()
async def desktop_scan(
    include_image: bool = True,
    max_width: int = 1920,
    quality: int = 85,
    max_tree_chars: int = 30000,
    full: bool = False,
) -> CallToolResult:
    """Scan the active Windows desktop using AutoCua's UIElementScanner (UIA + Win32 + WinRT OCR). Populates element IDs for `desktop_action`.
    The scanner is kept between calls and reads only what changed on the screen; whatever it is not sure of is read
    in full by itself. `full` makes it read everything. `scan_kind` in the answer: full, part or same."""

    def _run():
        with STATE.desktop_lock:
            STATE.ensure_desktop()
            began = time.perf_counter()
            scanner = STATE.scan_desktop(full)
            scan_ms = round((time.perf_counter() - began) * 1000, 1)
            tree_text, img_b64, uac_detected = scanner.get_scan_data()
            # Copies: the kept entries are written over by the next scan, a watching one too, and an id given out here
            # must go on meaning what it meant.
            mapping = {index: dict(info) for index, info in (scanner.get_elements_mapping() or {}).items()}
            kept = getattr(getattr(scanner, "kept", None), "last", None) or {"kind": "full", "why": None}
            app_name = scanner.application_name or ""
            STATE.desktop_controller.set_elements(mapping, app_name)
            STATE.desktop_last_scan_app = app_name
            STATE.desktop_last_element_count = len(mapping)
            STATE.desktop_last_scan_at = time.time()
            STATE.desktop_scan_id = _new_scan_id()
            top = scanner.top_layer_info or {}
            STATE.desktop_scan_hwnd = top.get("hwnd") if top.get("type") == "app" and top.get("class") != "Progman" else None
            switch_apps = ""
            try:
                switch_apps = scanner.switch_app_text() or ""
            except Exception:
                pass
            out_img = _reencode_b64_if_needed(img_b64, max_width=max_width, quality=quality) if include_image else None
            return {
                "ok": True,
                "scan_id": STATE.desktop_scan_id,
                "application": app_name,
                "element_count": len(mapping),
                "scan_kind": kept["kind"],
                "scan_reason": kept.get("why"),
                "scan_ms": scan_ms,
                "uac_detected": bool(uac_detected),
                "switch_app_list": _truncate(switch_apps, 6000),
                "element_tree": _truncate(tree_text, max_tree_chars),
            }, out_img

    try:
        payload, out_img = await anyio.to_thread.run_sync(STATE.on_desktop, _run)
        return _tool_ok(payload, out_img)
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")


@mcp.tool()
async def desktop_screenshot(
    max_width: int = 1920, quality: int = 85, window: str | int | None = None, monitor: int | None = None,
    region: list[int] | None = None,
) -> CallToolResult:
    """Capture a fast raw screenshot of the user's desktop (no UIA scan): the primary monitor, or one of these:
    - `window`: one window by itself, by its hwnd or a part of its title, also when others lie over it. It is not brought to the front.
      A minimized one has no picture.
    - `monitor`: 1 is the primary one, 2 and on the others, 0 all of them in one picture.
    - `region`: [left, top, right, bottom] in screen pixels. A small one comes in full sharpness, for small text.
    `place` in the answer is where on the screen the picture is from: a point (x, y) of the picture is at
    left + x * (right - left) / returned width, and so for y. `monitors` lists them."""

    def _run():
        if sum(one is not None for one in (window, monitor, region)) > 1:
            raise ValueError("Give one of window, monitor and region")
        more: dict[str, Any] = {}
        if window is None and monitor is None and region is None:
            img = _grab_primary()
        else:
            from AutoCua.windows.engine import shots, windowing

            if window is not None:
                hwnd = windowing.resolve(window)
                img, place = shots.of_window(hwnd)
                more["window"] = windowing.describe(hwnd)
            elif monitor is not None:
                img, place = shots.of_monitor(monitor)
            else:
                if len(region) != 4:
                    raise ValueError("region is [left, top, right, bottom]")
                img, place = shots.of_region(*region)
            more["place"] = dict(zip(("left", "top", "right", "bottom"), place))
            more["monitors"] = shots.listed()
        orig_size = [img.width, img.height]
        b64, w, h = _resize_image_to_jpeg_b64(img, max_width=max_width, quality=quality)
        return {"ok": True, "original_size": orig_size, "returned_size": [w, h], **more}, b64

    try:
        payload, b64 = await anyio.to_thread.run_sync(_run)
        return _tool_ok(payload, b64)
    except Exception as exc:
        return _failed(exc)


@mcp.tool()
async def desktop_ocr() -> CallToolResult:
    """Run AutoCua's native WinRT OCR scanner on the primary Windows desktop and return recognized lines with bounding boxes."""

    def _run():
        from AutoCua.windows.tree.ocr_detection import OCRScanner

        ocr = OCRScanner()
        ocr.scan()
        lines = ocr.get_lines() or []
        return {"ok": True, "line_count": len(lines), "lines": lines}

    try:
        payload = await anyio.to_thread.run_sync(_run)
        return _tool_ok(payload)
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")


@mcp.tool()
async def desktop_list_windows() -> CallToolResult:
    """List the app windows of the user's desktop, front to back: hwnd, title, class, program, state (normal, minimized,
    maximized), rect, and which is in front."""

    def _run():
        from AutoCua.windows.engine import windowing

        windows = []
        for hwnd in windowing.shown():
            try:
                windows.append(windowing.describe(hwnd))
            except Exception:               # it closed just now
                continue
        return {"ok": True, "count": len(windows), "windows": windows}

    try:
        return _tool_ok(await anyio.to_thread.run_sync(_run))
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")


def _use_found(element_id: str, expect_name: str | None) -> str | None:
    """Bring the window of an element of desktop_find to the front, and give the controller the element as it is now.
    Gives the window's title if it had to be brought there."""
    import win32gui

    from AutoCua.windows.engine import locate
    from AutoCua.windows.tree.element import Rect, UIAWrapper, uia_element_info

    found = STATE.found.get(element_id)
    if found is None:
        raise ValueError(f"Element {element_id} is not known: call desktop_find again")
    if expect_name is not None and expect_name.strip().lower() not in found["name"].lower():
        raise ValueError(f"Element {element_id} is {found['name'][:120]!r}, not {expect_name!r}. Nothing was done")
    raw = found["raw"]
    if not win32gui.IsWindow(found["hwnd"]) or (raw is not None and locate.read(raw) is None):
        raise ValueError(f"Element {element_id} is gone. Nothing was done")
    front = _refocus_scanned(found["hwnd"])
    rect, now = found["rect"], {}
    if raw is not None:
        now = locate.read(raw)
        if now and not now["visible"]:          # further down in a list: brought into view, if its program can
            try:
                api = locate._tree().UIAutomationClient
                raw.GetCurrentPattern(10017).QueryInterface(api.IUIAutomationScrollItemPattern).ScrollIntoView()
                time.sleep(0.2)
                now = locate.read(raw)
            except Exception:
                pass
        if not now or not now["rect"]:
            raise ValueError(f"Element {element_id} is gone. Nothing was done")
        rect = now["rect"]
    STATE.desktop_controller.elements_mapping[element_id] = {
        "element": UIAWrapper(uia_element_info.UIAElementInfo(raw)) if raw is not None else None, "rect": Rect(*rect),
        "visible_rect": Rect(*rect), "name": found["name"], "aria_role": "", "type": found["type"], "value": None, "visibility": "full",
        "clipped_by": None, "active": now.get("enabled", True), **({"picture": found["picture"]} if raw is None else {})}
    return front


@mcp.tool()
async def desktop_action(
    action: str,
    element_id: str | None = None,
    text: str | None = None,
    direction: str | None = None,
    shortcut: str | None = None,
    app_id: str | None = None,
    app: str | None = None,
    scan_id: str | None = None,
    expect_name: str | None = None,
    expect_text: str | None = None,
    expect_window: str | None = None,
    wait_seconds: float | None = None,
) -> CallToolResult:
    """Execute an AutoCua Windows desktop action.
    It is watched until what it is for is there, and the answer says so in `verification`: "verified", or "unverified"
    when that was not seen in time. `observed` says what was. Unverified is not failed: it may have worked, so look at
    the screen before doing it again. The action is never repeated by itself. `expect_text` (a text that is not on the
    window yet) or `expect_window` (a part of a window's title) says what should come, where only you can know: it is
    then verified by that alone. `wait_seconds` (1 by itself, 60 at most) is how long to watch for it.
    Another app can come in front between two calls, so:
    - For typewrite and hotkey pass `app`, a part of the window's title: that window is brought to the front
      first, and nothing is sent if it cannot be. Leave it out only for keys meant for whatever is in front.
    - With `element_id`, the window of the latest `desktop_scan` is brought back to the front by itself.
    Every scan numbers the elements anew. Pass the `scan_id` the element_id came with, and `expect_name` (a part
    of the element's name): a stale or wrong element is then refused instead of pressed.
    `foreground` in the answer is the window in front afterwards, `refocused` one that had to be brought back.
    An `element_id` of `desktop_find` (f1, f2, ...) works as well: its own window comes to the front, and it needs no `scan_id`.
    Supported `action` values:
    - click, double_click, triple_click, right_click (requires `element_id` from `desktop_scan` or `desktop_find`)
    - input (requires `element_id` and `text`)
    - scroll (requires `element_id` and `direction`: up/down/left/right)
    - typewrite (requires `text`)
    - hotkey (requires `shortcut`, e.g. 'ctrl+s', 'alt+tab', 'enter')
    - switch_app (requires `app_id` from `desktop_scan.switch_app_list`)
    - screenshot_element (requires `element_id`; copies element snip to clipboard via Snipping Tool)
    - release_all (releases any stuck mouse/keyboard modifiers)
    """
    notes: dict[str, Any] = {}

    def _run():
        act = action.strip().lower()
        with STATE.desktop_lock:
            STATE.ensure_desktop()
            cs = STATE.desktop_controller
            cs.expected = {key: value for key, value in (
                ("want_text", expect_text), ("want_window", expect_window),
                ("cap", min(60.0, max(0.1, wait_seconds)) if wait_seconds else None)) if value}
            if element_id is not None and str(element_id).startswith("f"):
                notes["refocused"] = _use_found(str(element_id), expect_name)
            elif element_id is not None:
                _check_element("desktop_scan", STATE.desktop_scan_id, cs.elements_mapping,
                               str(element_id), scan_id, expect_name)
            if act not in ("switch_app", "release_all"):
                if app is not None:
                    notes["refocused"] = _focus_app(app)
                elif element_id is not None and not str(element_id).startswith("f"):
                    notes["refocused"] = _refocus_scanned(STATE.desktop_scan_hwnd)
            if act in ("click", "left_click"):
                if element_id is None:
                    raise ValueError("element_id is required for click")
                return cs.click(str(element_id))
            if act == "double_click":
                if element_id is None:
                    raise ValueError("element_id is required for double_click")
                return cs.double_click(str(element_id))
            if act == "triple_click":
                if element_id is None:
                    raise ValueError("element_id is required for triple_click")
                return cs.triple_click(str(element_id))
            if act == "right_click":
                if element_id is None:
                    raise ValueError("element_id is required for right_click")
                return cs.right_click(str(element_id))
            if act == "input":
                if element_id is None or text is None:
                    raise ValueError("element_id and text are required for input")
                return cs.input(str(element_id), text)
            if act == "scroll":
                if element_id is None or not direction:
                    raise ValueError("element_id and direction are required for scroll")
                return cs.scroll(str(element_id), direction)
            if act == "typewrite":
                if text is None:
                    raise ValueError("text is required for typewrite")
                return cs.typewrite(text)
            if act == "hotkey":
                if not shortcut:
                    raise ValueError("shortcut is required for hotkey")
                return STATE.desktop_hotkey.send(shortcut)
            if act == "switch_app":
                if app_id is None:
                    raise ValueError("app_id is required for switch_app")
                return cs.switch_app(str(app_id))
            if act == "screenshot_element":
                if element_id is None:
                    raise ValueError("element_id is required for screenshot_element")
                eid = str(element_id)
                if eid not in cs.elements_mapping:
                    raise ValueError(f"Element index {eid} not found in last desktop_scan")
                info = cs.elements_mapping[eid]
                rect = info.get("visible_rect") or info["rect"]
                return STATE.desktop_screenshot.capture_element(rect)
            if act == "release_all":
                cs.release_all_inputs()
                return {"status": "success", "action": "release_all"}
            raise ValueError(f"Unsupported desktop action: {action!r}")

    try:
        res = await anyio.to_thread.run_sync(STATE.on_desktop, _run)
        is_ok = isinstance(res, dict) and res.get("status") not in ("error", "stopped")
        extra = {k: v for k, v in notes.items() if v}
        extra["foreground"] = _foreground_title()
        return (_tool_ok({"ok": is_ok, "result": res, **extra}) if is_ok
                else _tool_err(str(res.get("message", res)), result=res, **extra))
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")


@mcp.tool()
async def desktop_mouse_coords(
    action: str,
    x: int,
    y: int,
    end_x: int | None = None,
    end_y: int | None = None,
    clicks: int = 1,
) -> CallToolResult:
    """Direct screen-coordinate mouse control (`move`, `click`, `right_click`, `double_click`, `drag`).
    What it did is watched as with `desktop_action`: see `verification` and `observed` in the answer."""

    def _watched(act, count=1):
        from AutoCua.windows import safety

        exe = safety.exe_at(x, y)
        safety.log.note(app=exe)
        safety.guard.check_app(exe, act.replace("_", " ").capitalize())
        cs = STATE.desktop_controller
        kind = {2: "double_click", 3: "triple_click"}.get(count, act) if act == "click" else act
        watch = cs._watch(kind, point=(x, y)) if hasattr(cs, "_watch") else None
        _mouse(act, x, y, count)
        res = {"status": "success", "action": act, "x": x, "y": y}
        return cs.observer.end(watch, res, 0) if watch is not None else res

    def _run():
        act = action.strip().lower()
        with STATE.desktop_lock:
            STATE.ensure_desktop()
            STATE.desktop_controller.expected = {}
            if act == "move":
                _mouse(act, x, y)
                return {"status": "success", "action": "move", "x": x, "y": y}
            if act == "click":
                return {**_watched(act, clicks), "clicks": clicks}
            if act in ("double_click", "right_click"):
                return _watched(act)
            if act == "drag":
                if end_x is None or end_y is None:
                    raise ValueError("end_x and end_y are required for drag")
                return STATE.desktop_controller.drag(x, y, end_x, end_y)
            raise ValueError(f"Unsupported mouse action: {action!r}")

    try:
        res = await anyio.to_thread.run_sync(STATE.on_desktop, _run)
        if res.get("status") in ("error", "stopped"):
            return _tool_err(str(res.get("message", res)), result=res)
        return _tool_ok({"ok": True, "result": res})
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")


def _watched_scan(_picture, _sequence):
    """desktop_watch's scan: by desktop_scan's own scanner, on its thread, so that each reads only what changed since
    the other. The ids desktop_scan gave out are not touched by it."""

    def _scan():
        with STATE.desktop_lock:
            scanner = STATE.scan_desktop()
            tree, _, _ = scanner.get_scan_data()
            kept = getattr(getattr(scanner, "kept", None), "last", None) or {"kind": "full"}
            return {"application": scanner.application_name, "elements": len(scanner.elements_mapping), "tree": tree,
                    "kind": kept["kind"]}

    return STATE.on_desktop(_scan)


@mcp.tool()
async def desktop_watch_start(ocr: bool = True, scan: bool = False, fps: int = 0) -> CallToolResult:
    """Watch the primary desktop continuously, until desktop_watch_stop. Screen changes are noted as Windows reports
    them. OCR, and with `scan` a full accessibility scan, run in the background each time enough of the screen
    has changed, always on the newest picture. `fps` limits how often changes are taken in (0: each one).
    Read it with desktop_watch_latest. The other tools work as before while it is on."""

    def _run():
        from AutoCua.windows.engine import runtime

        with STATE.watch_lock:
            if STATE.desktop_watch is not None:
                STATE.desktop_watch.stop()
                STATE.desktop_watch = None
            watch = runtime.Runtime(fps=fps if fps > 0 else None)
            if ocr:
                watch.add_worker("ocr", runtime.ocr)
            if scan:
                watch.add_worker("scan", _watched_scan, min_interval=2.0)
            watch.start()
            STATE.desktop_watch = watch
            return {"ok": True, "backend": watch.backend, "workers": list(watch.workers())}

    try:
        return _tool_ok(await anyio.to_thread.run_sync(_run))
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")


@mcp.tool()
async def desktop_watch_latest(
    after: int = 0, wait_ms: int = 0, include_image: bool = False, max_width: int = 1280, quality: int = 80,
) -> CallToolResult:
    """What desktop_watch_start sees now: the newest change's `sequence` and rectangles, and the last OCR and scan
    results with the sequence each was made from. With `after` (a sequence from before) and `wait_ms` it
    waits for something newer; `changed` says whether there was."""

    def _run():
        watch = STATE.desktop_watch
        if watch is None or not watch.running:
            raise RuntimeError("Nothing is being watched: call desktop_watch_start first")
        if wait_ms > 0:
            watch.wait_change(after, min(wait_ms, 30000) / 1000)
        news = watch.latest() or {}
        out = {
            "ok": True, "backend": watch.backend, "sequence": watch.sequence, "changed": watch.sequence > after,
            "rects": news.get("rects", [])[:50], "stats": dict(watch.stats), "workers": watch.workers(),
        }
        for name in watch.workers():
            found = watch.result(name)
            if found:
                value = found["result"]
                if name == "scan":
                    value = {**value, "tree": _truncate(value["tree"], 20000)}
                out[name] = {"sequence": found["sequence"], "result": value}
        image = None
        if include_image:
            picture, out["image_sequence"] = watch.picture()
            image, _, _ = _resize_image_to_jpeg_b64(picture, max_width=max_width, quality=quality)
        return out, image

    try:
        return _tool_ok(*await anyio.to_thread.run_sync(_run))
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")


@mcp.tool()
async def desktop_watch_stop() -> CallToolResult:
    """Stop watching the desktop."""

    def _run():
        with STATE.watch_lock:
            watch, STATE.desktop_watch = STATE.desktop_watch, None
            if watch is not None:
                watch.stop()
            return {"ok": True, "stopped": watch is not None}

    try:
        return _tool_ok(await anyio.to_thread.run_sync(_run))
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")
