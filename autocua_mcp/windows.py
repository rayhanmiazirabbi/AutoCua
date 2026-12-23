"""The windows of the user's desktop, and the icons by the clock."""

from __future__ import annotations

from typing import Any

import anyio
from mcp.types import CallToolResult

from .core import STATE, _bring_to_front, _tool_err, _tool_ok, mcp


def _answer(res: dict[str, Any]) -> CallToolResult:
    return _tool_ok({"ok": True, **res})


def _failed(exc: Exception) -> CallToolResult:
    more = {"candidates": exc.candidates} if getattr(exc, "candidates", None) else {}
    return _tool_err(f"{type(exc).__name__}: {exc}", **more)


@mcp.tool()
async def desktop_window(
    action: str,
    window: str | int | None = None,
    x: int | None = None,
    y: int | None = None,
    width: int | None = None,
    height: int | None = None,
    wait_seconds: float = 3.0,
) -> CallToolResult:
    """Change one window of the user's desktop. `action`:
    - activate (bring it to the front), maximize, minimize, restore
    - move (`x`, `y`: where its top left corner goes, in screen pixels), resize (`width`, `height`), or both in one call
    - close: asks it to close, as its X does. It is never ended by force. When its program asks something ("Save changes?"),
      `dialog` in the answer has the words and buttons, and nothing is answered: ask the user, unless they told you.
    `window`: its hwnd from `desktop_list_windows`, or its title or a part of it. When several match, nothing is done and
    `candidates` lists them. Without it, the app window in front.
    `verification` says whether it was seen to be so, `window` how it is now."""

    def _run():
        from AutoCua.windows import safety
        from AutoCua.windows.engine import windowing

        act = action.strip().lower()
        with STATE.desktop_lock:
            if act not in ("activate", "maximize", "minimize", "restore", "move", "resize", "close"):
                raise ValueError(f"Unsupported window action: {action!r}")
            hwnd = windowing.resolve(window)
            if act == "activate":
                _bring_to_front(hwnd)           # asks the rules itself
                return windowing._said(hwnd, windowing.win32gui.GetForegroundWindow() == hwnd, "it is in front")
            safety.check_window(hwnd, f"{act.capitalize()} a window")
            if act in ("move", "resize"):
                return windowing.place(hwnd, x, y, width, height)
            if act == "close":
                return windowing.close(hwnd, min(30.0, max(0.2, wait_seconds)))
            return windowing.show(hwnd, act)

    try:
        return _answer(await anyio.to_thread.run_sync(STATE.on_desktop, _run))
    except Exception as exc:
        return _failed(exc)


@mcp.tool()
async def desktop_tray(
    action: str = "list", icon: str | None = None, include_hidden: bool = True,
) -> CallToolResult:
    """The icons by the clock (Windows 11). `action`:
    - list: their names. With `include_hidden`, the arrow opens for a moment to read those behind it.
    - click, double_click, right_click: the one icon with `icon` in its name. This uses the user's mouse. `came_up` in the
      answer has the window or menu it opened: `desktop_scan` shows a menu's items."""

    def _run():
        from AutoCua.windows import safety
        from AutoCua.windows.engine import tray

        act = action.strip().lower()
        with STATE.desktop_lock:
            if act == "list":
                found = tray.icons(include_hidden)
                return {"count": len(found), "icons": found}
            if act not in ("click", "double_click", "right_click"):
                raise ValueError(f"Unsupported tray action: {action!r}")
            if safety.guard.prompt_up():
                raise safety.Refused("uac", "Windows' administrator prompt or the lock screen is up. Nothing was done.")
            safety.check_window(tray.win32gui.FindWindow("Shell_TrayWnd", None), f"{act.replace('_', ' ').capitalize()} the icon {icon!r}")
            return tray.click(icon or "", "right" if act == "right_click" else "left", 2 if act == "double_click" else 1)

    try:
        return _answer(await anyio.to_thread.run_sync(STATE.on_desktop, _run))
    except Exception as exc:
        return _failed(exc)
