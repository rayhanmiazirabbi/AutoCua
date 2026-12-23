"""Shell commands and web search."""

from __future__ import annotations

import anyio
from mcp.types import CallToolResult

from .core import STATE, _tool_err, _tool_ok, mcp


@mcp.tool()
async def shell_run(command: str, cwd: str | None = None) -> CallToolResult:
    """Execute a command using AutoCua's Rust `Sandbox` (`AutoCua.coder.Sandbox`).
    It waits until the command ends: for one that takes minutes use `shell_job_start`."""

    def _run():
        with STATE.shell_lock:
            sb = STATE.ensure_sandbox()
            prev_cwd = sb.get_cwd()
            try:
                if cwd:
                    sb.cd(cwd)
                res = sb.run(command)
                used_cwd = sb.get_cwd()
            finally:
                if cwd and prev_cwd:
                    try:
                        sb.cd(prev_cwd)
                    except Exception:
                        pass
            ok = bool(res.get("success", False)) if isinstance(res, dict) else True
            return {"ok": ok, "cwd": used_cwd, "result": res}

    try:
        return _tool_ok(await anyio.to_thread.run_sync(_run))
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")


@mcp.tool()
async def web_search(
    query: str,
    provider: str = "anthropic",
    model: str = "claude-sonnet-5",
    api_key: str | None = None,
) -> CallToolResult:
    """Run AutoCua's Rust `WebService.search(query)` using the specified provider and model."""

    def _run():
        from AutoCua.universal_tool.web import WebService

        ws = WebService(provider=provider, model=model, api_key=api_key)
        res = ws.search(query)
        return {"ok": True, "provider": provider, "model": model, "query": query, "result": res}

    try:
        return _tool_ok(await anyio.to_thread.run_sync(_run))
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")
