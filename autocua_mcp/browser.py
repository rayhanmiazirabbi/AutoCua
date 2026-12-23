"""Chrome over its DevTools port."""

from __future__ import annotations

import urllib.parse

import anyio
from mcp.types import CallToolResult

from .core import STATE, _chrome_http_json, _reencode_b64_if_needed, _tool_err, _tool_ok, _truncate, _wait_for_cdp, mcp


@mcp.tool()
async def browser_launch(
    port: int = 9444,
    headless: bool = True,
    url: str | None = None,
    profile: str | None = None,
) -> CallToolResult:
    """Launch Chrome on a CDP debugging port using AutoCua's Rust `launch_chrome` helper (defaults to port 9444, headless=True)."""

    def _run():
        with STATE.browser_lock:
            from AutoCua import browser_profile_dir
            from AutoCua.browser.agent import launch_chrome

            prof_dir = str(browser_profile_dir(profile)) if profile else None
            launched = launch_chrome(port, headless, prof_dir)
            ready = _wait_for_cdp(port, timeout=12.0)
            opened_tab = None
            if ready and url:
                opened_tab = _chrome_http_json(
                    port, f"/json/new?{urllib.parse.quote(url, safe='')}", method="PUT"
                )
            return {
                "ok": ready,
                "port": port,
                "headless": headless,
                "launched_new_instance": bool(launched),
                "cdp_ready": ready,
                "profile_dir": prof_dir,
                "opened_tab": opened_tab,
            }

    try:
        return _tool_ok(await anyio.to_thread.run_sync(_run))
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")


@mcp.tool()
async def browser_open_url(url: str, port: int = 9444) -> CallToolResult:
    """Open a URL in a new tab of the Chrome instance listening on CDP `port`."""

    def _run():
        res = _chrome_http_json(port, f"/json/new?{urllib.parse.quote(url, safe='')}", method="PUT")
        return {"ok": True, "port": port, "tab": res}

    try:
        return _tool_ok(await anyio.to_thread.run_sync(_run))
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")


@mcp.tool()
async def browser_tabs(port: int = 9444) -> CallToolResult:
    """List open tabs on the Chrome instance listening on CDP `port` via AutoCua's `BrowserScanner`."""

    def _run():
        with STATE.browser_lock:
            sc = STATE.ensure_browser_scanner(port)
            tabs = sc.tabs()
            return {"ok": True, "port": port, "tabs": tabs}

    try:
        return _tool_ok(await anyio.to_thread.run_sync(_run))
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")


@mcp.tool()
async def browser_bind_tab(tab_index: int, port: int = 9444) -> CallToolResult:
    """Bind AutoCua's `BrowserScanner` to tab `[tab_index]` from `browser_tabs`."""

    def _run():
        with STATE.browser_lock:
            sc = STATE.ensure_browser_scanner(port)
            info = sc.bind_tab(tab_index)
            return {"ok": True, "port": port, "tab_index": tab_index, "bound": info}

    try:
        return _tool_ok(await anyio.to_thread.run_sync(_run))
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")


@mcp.tool()
async def browser_scan(
    port: int = 9444,
    marks: bool = True,
    include_image: bool = True,
    max_width: int = 1920,
    quality: int = 85,
    max_tree_chars: int = 30000,
) -> CallToolResult:
    """Scan the currently bound Chrome tab using AutoCua's Rust `BrowserScanner` and return DOM element tree, URL, tabs, and optional annotated screenshot."""

    def _run():
        with STATE.browser_lock:
            sc = STATE.ensure_browser_scanner(port)
            sc.set_marks(marks)
            summary = sc.scan_elements()
            tree, shot_b64, tabs = sc.get_scan_data()
            out_img = _reencode_b64_if_needed(shot_b64, max_width=max_width, quality=quality) if include_image else None
            return {
                "ok": True,
                "port": port,
                "url": sc.current_url,
                "host": sc.application_name,
                "viewport": sc.viewport_rect,
                "summary": summary,
                "tabs": tabs,
                "element_tree": _truncate(tree, max_tree_chars),
            }, out_img

    try:
        payload, out_img = await anyio.to_thread.run_sync(_run)
        return _tool_ok(payload, out_img)
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")


@mcp.tool()
async def browser_stop_scanner(port: int = 9444) -> CallToolResult:
    """Stop AutoCua's `BrowserScanner` for `port` (Chrome itself stays running, matching AutoCua's convention)."""

    def _run():
        with STATE.browser_lock:
            sc = STATE.browser_scanners.pop(port, None)
            if sc is None:
                return {"ok": True, "port": port, "stopped": False, "note": "No active scanner on this port"}
            sc.stop()
            return {"ok": True, "port": port, "stopped": True}

    try:
        return _tool_ok(await anyio.to_thread.run_sync(_run))
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")
