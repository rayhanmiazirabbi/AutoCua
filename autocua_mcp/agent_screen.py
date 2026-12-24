"""The Agent Screen: a desktop of the agent's own."""

from __future__ import annotations

import contextvars
import time
from typing import Any

import anyio
from mcp.types import CallToolResult

from .core import BASE_DIR, STATE, _check_element, _com_initialized, _new_scan_id, _reencode_b64_if_needed, _resize_image_to_jpeg_b64, _tool_err, _tool_ok, _truncate, logger, mcp


_caller: contextvars.ContextVar[str] = contextvars.ContextVar("autocua_caller", default="")
_viewer_shown: float | None = None      # when agent_screen_viewer last showed it
_LIBRARIES = {"node", "undici", "python-httpx", "python-requests", "aiohttp", "axios", "mozilla", "mcp", "python", "go-http-client",
              "bun", "deno", "curl", "powershell"}


def _client_name(ctx: Any) -> str:
    """The name of the program that calls, as it gives it: for the user to read, never to trust. "" when it says none."""
    params = getattr(getattr(ctx, "session", None), "client_params", None)
    info = getattr(params, "client_info", None) or getattr(params, "clientInfo", None)
    name = str(getattr(info, "title", None) or getattr(info, "name", None) or "").strip()
    if not name or name.lower() in _LIBRARIES:
        agent = (getattr(getattr(ctx, "request", None), "headers", None) or {}).get("user-agent") or ""
        name = agent.split("/")[0].split(" ")[0].strip()
    name = "".join(c for c in name if c.isprintable())[:40]
    return "" if name.lower() in _LIBRARIES else name


async def _note_caller(ctx, call_next):
    try:
        _caller.set(_client_name(ctx))
    except Exception as exc:        # the call goes on all the same
        logger.debug("caller unknown: %r", exc)
    return await call_next(ctx)


mcp.middleware.append(_note_caller)


def _tell_user(doing: str | None = None, purpose: str | None = None) -> None:
    """Who is on the Agent Screen and what for, for the notice and the icon by the clock."""
    try:
        from AutoCua.agent_screen.windows import turns

        turns.tell(who=_caller.get(), purpose=purpose, doing=doing)
    except (ImportError, AttributeError):       # an AutoCua from before the notice
        pass


USER_TURN_WAIT = 20.0       # seconds a call waits for the user to hand the Agent Screen back, short of a client's timeout


def _wait_for_user() -> None:
    """The user may take the Agent Screen over in its viewer: nothing acts on it or looks at it meanwhile."""
    try:
        from AutoCua.agent_screen.windows import turns
    except ImportError:         # an AutoCua from before the viewer
        return
    if not turns.wait_for_user(USER_TURN_WAIT):
        raise RuntimeError("The user has taken the Agent Screen over and is working there. Nothing was done. Call this again "
                           "to go on waiting for them, then scan before you act: the screen may have changed.")


@mcp.tool()
async def agent_screen_viewer(action: str = "show") -> CallToolResult:
    """The Agent Screen, live, on the user's own screen: in AutoCua Control, or a small viewer where that is not installed.
    They watch there without disturbing you, and can take the Agent Screen over and hand it back. Offer it when you are stuck on something only they can do (a sign-in, a CAPTCHA).
    `action`: show, status, or close (only the small viewer: the Agent Screen goes on, and AutoCua Control is the user's to close).
    Each answers with `viewer`: whether it is open, and `share`, how much of it is on the screen with nothing over it (1 is all). `turn`
    is user while they have taken the Agent Screen over. `user_active_since_shown` says whether a key or the mouse moved since it was
    last shown: only a sign that they are there. To be sure, ask with `user_ask`."""

    def _run():
        from AutoCua.agent_screen.windows import turns, viewer
        from AutoCua.agent_screen.windows.service import agent_screen, running

        global _viewer_shown
        act = action.strip().lower()
        if act not in ("show", "status", "close"):
            raise ValueError("action is show, status or close")
        good = True
        if act == "show":
            with STATE.agent_screen_lock:
                agent_screen()
                good = viewer.show()
            _viewer_shown = time.monotonic()
            for _ in range(200):                # the app may have to start first
                if viewer.status()["open"]:
                    break
                time.sleep(0.05)
        elif act == "close":
            viewer.hide()
        told: dict[str, Any] = {"ok": good, "viewer": viewer.status(), "agent_screen_running": running() is not None, "turn": turns.state()}
        if _viewer_shown is not None:
            from AutoCua.windows.engine import user

            told["shown_seconds_ago"] = round(time.monotonic() - _viewer_shown, 1)
            told["user_active_since_shown"] = user.idle_seconds() < time.monotonic() - _viewer_shown
        return told

    try:
        return _tool_ok(await anyio.to_thread.run_sync(_run))
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")


@mcp.tool()
async def agent_screen_start(purpose: str | None = None) -> CallToolResult:
    """Start (or attach to) AutoCua's dedicated isolated Agent Screen desktop.
    Pass `purpose`: one short line on what you are about to do there. The user reads it in a notice. No secrets in it.
    It stays open until `agent_screen_stop` or until the user closes it. Leave it open only to come back to it."""

    def _run():
        _wait_for_user()
        _tell_user("Starting", purpose or "")
        with STATE.agent_screen_lock:
            from AutoCua.agent_screen.windows.service import agent_screen

            scr = agent_screen()
            STATE.ensure_agent_screen_view()
            return {"ok": True, "alive": bool(scr.alive()), "screen": scr.screen, "opened": scr.opened()}

    try:
        return _tool_ok(await anyio.to_thread.run_sync(_run))
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")


@mcp.tool()
async def agent_screen_status() -> CallToolResult:
    """Check whether AutoCua's isolated Agent Screen desktop is running and list opened apps."""

    def _run():
        from AutoCua.agent_screen.windows.service import running

        scr = running()
        if scr is None:
            return {"ok": True, "running": False, "opened": []}
        from AutoCua.agent_screen.windows import turns

        return {"ok": True, "running": True, "user_has_it": turns.user_there(), "screen": scr.screen, "opened": scr.opened()}

    try:
        return _tool_ok(await anyio.to_thread.run_sync(_run))
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")


@mcp.tool()
async def agent_screen_launch(command: str, name: str | None = None) -> CallToolResult:
    """Launch a desktop application on the isolated Agent Screen desktop (e.g. 'notepad.exe')."""

    def _run():
        _wait_for_user()
        _tell_user(f"Opening {name}" if name else "Opening an app")
        with STATE.agent_screen_lock:
            from AutoCua.agent_screen.windows.service import agent_screen

            scr = agent_screen()
            started = scr.launch(command, name=name)
            return {"ok": True, "started": started, "opened": scr.opened()}

    try:
        return _tool_ok(await anyio.to_thread.run_sync(_run))
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")


@mcp.tool()
async def agent_screen_run_shell(command: str, cwd: str | None = None) -> CallToolResult:
    """Run a PowerShell command inside the isolated Agent Screen desktop (apps it starts open there, not on your screen)."""

    def _run():
        _wait_for_user()
        _tell_user("Running a command")
        with STATE.agent_screen_lock:
            from AutoCua.windows.controller.view import _SecondDesktopShell

            shell = _SecondDesktopShell(cwd or str(BASE_DIR))
            res = shell.run(command)
            return {"ok": bool(res.get("success", False)) if isinstance(res, dict) else True, "result": res}

    try:
        return _tool_ok(await anyio.to_thread.run_sync(_run))
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")


@mcp.tool()
async def agent_screen_screenshot(max_width: int = 1920, quality: int = 85) -> CallToolResult:
    """Capture a screenshot of the isolated Agent Screen desktop."""

    def _run():
        _wait_for_user()
        _tell_user("Looking at the screen")
        with STATE.agent_screen_lock:
            from AutoCua.agent_screen.windows.service import agent_screen

            img = agent_screen().shot()
            orig_size = [img.width, img.height]
            b64, w, h = _resize_image_to_jpeg_b64(img, max_width=max_width, quality=quality)
            return {"ok": True, "original_size": orig_size, "returned_size": [w, h]}, b64

    try:
        payload, b64 = await anyio.to_thread.run_sync(_run)
        return _tool_ok(payload, b64)
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")


@mcp.tool()
async def agent_screen_scan(
    include_image: bool = True,
    max_width: int = 1920,
    quality: int = 85,
    max_tree_chars: int = 30000,
) -> CallToolResult:
    """Scan the isolated Agent Screen desktop using AutoCua's AgentScreenScanner. Populates element IDs for `agent_screen_action`."""

    def _run():
        _wait_for_user()
        _tell_user("Looking at the screen")
        with STATE.agent_screen_lock, _com_initialized():
            from AutoCua.agent_screen.windows.service import agent_screen
            from AutoCua.windows.tree.element import AgentScreenScanner

            agent_screen()
            STATE.ensure_agent_screen_view()
            scanner = AgentScreenScanner()
            scanner.scan_elements()
            tree_text, img_b64, _ = scanner.get_scan_data()
            mapping = scanner.get_elements_mapping() or {}
            app_name = scanner.application_name or ""
            STATE.agent_screen_view.set_elements(mapping, app_name)
            STATE.agent_screen_last_scan_app = app_name
            STATE.agent_screen_last_element_count = len(mapping)
            STATE.agent_screen_scan_id = _new_scan_id()
            out_img = _reencode_b64_if_needed(img_b64, max_width=max_width, quality=quality) if include_image else None
            return {
                "ok": True,
                "scan_id": STATE.agent_screen_scan_id,
                "application": app_name,
                "element_count": len(mapping),
                "element_tree": _truncate(tree_text, max_tree_chars),
            }, out_img

    try:
        payload, out_img = await anyio.to_thread.run_sync(_run)
        return _tool_ok(payload, out_img)
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")


@mcp.tool()
async def agent_screen_action(
    action: str,
    element_id: str | None = None,
    text: str | None = None,
    shortcut: str | None = None,
    app_id: str | None = None,
    scan_id: str | None = None,
    expect_name: str | None = None,
) -> CallToolResult:
    """Execute an action on the isolated Agent Screen desktop through AutoCua's ControllerView (`control='agent_screen'`).
    Supported: `left_click`, `double_click`, `triple_click`, `right_click`, `input`, `typewrite`, `hotkey`, `switch_app`.
    Every scan numbers the elements anew. Pass the `scan_id` the element_id came with, and `expect_name` (a part
    of the element's name): a stale or wrong element is then refused instead of pressed.
    """

    def _run():
        act = action.strip().lower()
        _wait_for_user()
        _tell_user()
        with STATE.agent_screen_lock, _com_initialized():
            from AutoCua.agent_screen.windows.service import running

            if running() is None:       # a new, empty one would get an action meant for the old one
                raise RuntimeError("Not done: the Agent Screen is not open. It was never started, was stopped, or the user closed "
                                   "it. Unless they asked you to go on, ask them before you start it again.")
            STATE.ensure_agent_screen_view()
            if element_id is not None:
                _check_element("agent_screen_scan", STATE.agent_screen_scan_id,
                               STATE.agent_screen_view.controller_service.elements_mapping,
                               str(element_id), scan_id, expect_name)
            item: dict[str, Any]
            if act in ("click", "left_click"):
                if element_id is None:
                    raise ValueError("element_id is required for left_click")
                item = {"type": "left_click", "id": str(element_id), "clicks": 1}
            elif act == "double_click":
                if element_id is None:
                    raise ValueError("element_id is required for double_click")
                item = {"type": "left_click", "id": str(element_id), "clicks": 2}
            elif act == "triple_click":
                if element_id is None:
                    raise ValueError("element_id is required for triple_click")
                item = {"type": "left_click", "id": str(element_id), "clicks": 3}
            elif act == "right_click":
                if element_id is None:
                    raise ValueError("element_id is required for right_click")
                item = {"type": "right_click", "id": str(element_id)}
            elif act == "input":
                if element_id is None or text is None:
                    raise ValueError("element_id and text are required for input")
                item = {"type": "input", "id": str(element_id), "text": text}
            elif act == "typewrite":
                if text is None:
                    raise ValueError("text is required for typewrite")
                item = {"type": "typewrite", "text": text}
            elif act == "hotkey":
                if not shortcut:
                    raise ValueError("shortcut is required for hotkey")
                item = {"type": "hotkey", "value": shortcut}
            elif act == "switch_app":
                if app_id is None:
                    raise ValueError("app_id is required for switch_app")
                item = {"type": "switch_app", "id": str(app_id)}
            else:
                raise ValueError(f"Unsupported agent_screen action: {action!r}")
            return STATE.agent_screen_view.route_action([item])

    try:
        res = await anyio.to_thread.run_sync(_run)
        is_ok = isinstance(res, dict) and res.get("status") not in ("error", "stopped")
        return _tool_ok({"ok": is_ok, "result": res}) if is_ok else _tool_err(str(res.get("message", res)), result=res)
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")


@mcp.tool()
async def agent_screen_stop() -> CallToolResult:
    """Stop the isolated Agent Screen desktop and end the apps started on it. A program that also has a window on the
    user's own desktop is left running, and named in `left_running`: only its windows on the Agent Screen are asked to close."""

    def _run():
        _wait_for_user()
        with STATE.agent_screen_lock:
            from AutoCua.agent_screen.windows.service import stop

            left = stop() or []
            STATE.agent_screen_view = None
            STATE.agent_screen_scan_id = ""
            return {"ok": True, "stopped": True, "left_running": left}

    try:
        return _tool_ok(await anyio.to_thread.run_sync(_run))
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")
