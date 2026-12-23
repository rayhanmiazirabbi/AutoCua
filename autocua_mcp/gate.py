"""Every tool call passes here: the user's stop and rules first (AutoCua/windows/safety), then the action log."""

from __future__ import annotations

import json
import sys
import time
from typing import Any

import anyio
from mcp.types import CallToolResult

from .agent_screen import _client_name
from .core import _tool_err, _tool_ok, logger, mcp

# What only looks at AutoCua itself, or ends something: allowed while everything is stopped.
WHILE_STOPPED = {"safety_status", "action_log", "autocua_status", "autocua_list_models", "agent_run_status", "agent_run_list",
                 "agent_run_stop", "desktop_watch_stop", "browser_stop_scanner", "shell_job_status", "shell_job_output", "shell_job_stop"}
# Tools with a rule of their own, by safety.rules.TOOLS. Those that act in a program ask by that program, where they do.
RULES = {"shell_run": "shell", "agent_screen_run_shell": "shell", "android_adb": "adb", "android_scan": "adb",
         "browser_launch": "browser", "browser_open_url": "browser", "browser_bind_tab": "browser", "agent_run_start": "agent_run",
         "shell_job_start": "shell", "clipboard_get": "clipboard", "clipboard_set": "clipboard"}


def _may(tool: str, arguments: dict[str, Any], caller: str) -> None:
    """Raises safety.Refused. May wait for the user's answer, so not on the server's own thread."""
    from AutoCua.windows import safety

    safety.ensure_guardian()
    if tool in WHILE_STOPPED:
        return
    safety.guard.not_stopped()
    who = f"{caller[:40]}: " if caller else ""
    if tool in RULES:
        command = arguments.get("command") or " ".join(map(str, arguments.get("args") or []))
        what = f"{who}{tool.replace('_', ' ')}"
        safety.check(RULES[tool], f"{what}: {safety.log.without_secrets(command)[:300]}" if command else what)
    if tool == "agent_run_start":
        mode = str(arguments.get("mode") or "").lower()
        rule = "shell" if "coder" in mode else "browser" if "browser" in mode else "adb" if "android" in mode else None
        if rule:
            safety.check(rule, f"{who}start an agent for {mode[:60]}")
    if tool == "agent_screen_launch":
        safety.check_command(str(arguments.get("command") or ""))


def _error_of(result: Any) -> str | None:
    """What a failed call said, None for one that worked."""
    if not (result.get("isError") if isinstance(result, dict) else getattr(result, "is_error", False)):
        return None
    content = (result.get("content") if isinstance(result, dict) else result.content) or [{}]
    text = content[0].get("text") if isinstance(content[0], dict) else getattr(content[0], "text", None)
    try:
        return str(json.loads(text)["error"])
    except (TypeError, ValueError, KeyError):
        return str(text or "error")


async def _gate(ctx, call_next):
    if ctx.method != "tools/call" or sys.platform != "win32":
        return await call_next(ctx)
    from AutoCua.windows import safety

    tool, arguments = str((ctx.params or {}).get("name") or "?"), (ctx.params or {}).get("arguments") or {}
    arguments = arguments if isinstance(arguments, dict) else {}
    try:
        caller = _client_name(ctx)
    except Exception:
        caller = ""
    row, began = safety.log.begin(), time.perf_counter()
    status, error = "error", None
    try:
        try:
            await anyio.to_thread.run_sync(_may, tool, arguments, caller)
        except safety.Refused as e:
            status, error = "refused", str(e)
            return _tool_err(str(e), refused=e.why)
        result = await call_next(ctx)
        error = _error_of(result)
        status = "success" if error is None else "error"
        return result
    except BaseException as e:
        error = f"{type(e).__name__}: {e}"
        raise
    finally:
        # A refusal further in, by the program: the controller noted it.
        status = "refused" if row.get("status") == "refused" else status
        for name in ("text", "task", "query", "expect_text", "api_key", "pattern", "content", "message", "question", "data"):    # what it says may have it in it
            given = arguments.get(name)
            if error and isinstance(given, str) and len(given) > 2:
                error = error.replace(given, "...")
        await anyio.to_thread.run_sync(lambda: safety.log.write(
            tool, status, source="mcp", caller=caller, action=row.get("action") or _short(arguments.get("action")), app=row.get("app"),
            verification=row.get("verification"), ms=round((time.perf_counter() - began) * 1000, 1), error=error,
            arguments=safety.log.safe_arguments(arguments)), abandon_on_cancel=False)


def _short(value: Any) -> str | None:
    return str(value)[:40] if value else None


mcp.middleware.append(_gate)


def start() -> None:
    """Called once, by the server that is about to run: the stop hotkey, its icon and the log."""
    if sys.platform != "win32":
        return
    from AutoCua.windows import safety

    safety.start("server")
    logger.info("Rules, stop and action log: %s", safety.state.folder())


# ---- the tools

@mcp.tool()
async def safety_status() -> CallToolResult:
    """Whether the user has stopped AutoCua, and their rules: which programs and kinds of tool are allowed, asked about or
    blocked. Look here after a refused call. Only the user can change any of it, on their own computer."""

    def _run():
        from AutoCua.windows import safety

        told: dict[str, Any] = {"ok": True, **safety.state.details(), "guardian_running": safety.guardian_running()}
        try:
            told["hotkey"] = safety.state.read_json(safety.state.folder() / "guardian.json").get("hotkey")
        except (OSError, ValueError):
            told["hotkey"] = None
        try:
            told["rules"] = safety.rules.load()
        except safety.rules.BadRules as exc:
            told["rules_error"] = f"Everything is blocked: {exc}"
        told["rules_file"] = str(safety.rules.path())
        return told

    try:
        return _tool_ok(await anyio.to_thread.run_sync(_run))
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")


@mcp.tool()
async def action_log(
    summary: bool = False, tool: str | None = None, app: str | None = None, status: str | None = None,
    minutes: float | None = None, limit: int = 50,
) -> CallToolResult:
    """What agents did here in the last 30 days, the newest first. `summary` counts by tool and action instead: calls, failed,
    refused, unverified, how long they took. Filter by `tool`, `app` (a part of the program's path), `status` (success, error,
    refused, stopped) and `minutes` (that far back). Typed text is not in it, only how long it was."""

    def _run():
        from AutoCua.windows import safety

        if summary:
            return {"ok": True, "tools": safety.log.summary(tool, app, status, minutes)}
        rows = safety.log.read(tool, app, status, minutes, limit)
        return {"ok": True, "count": len(rows), "actions": rows}

    try:
        return _tool_ok(await anyio.to_thread.run_sync(_run))
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")
