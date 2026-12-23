"""Status, models, conversations and vault."""

from __future__ import annotations

import importlib.metadata
import os
import platform
import sys
from typing import Any

import anyio
from mcp.types import CallToolResult

from . import __version__ as MCP_WRAPPER_VERSION
from .core import DATA_DIR, ENV_FILE, OPTIONAL_ENV_VARS, PROVIDER_ENV_VARS, STATE, _parse_model_list, _redact_structure, _tool_err, _tool_ok, mcp


def _build_status() -> dict[str, Any]:
    import AutoCua
    import AutoCua.agent_native as an

    try:
        pkg_version = importlib.metadata.version("AutoCua")
    except Exception:
        pkg_version = "unknown"

    chrome_path = None
    try:
        from AutoCua.utils.chrome import find_chrome

        chrome_path = find_chrome()
    except Exception:
        pass

    adb_path = None
    adb_devices: list[Any] = []
    paired: list[Any] = []
    try:
        from AutoCua.android_connector import adb
        from AutoCua.android_connector.session import paired_devices

        adb_path = adb.adb_path()
        if adb_path:
            try:
                adb_devices = adb.devices(adb_path)
            except Exception as exc:
                adb_devices = [{"error": str(exc)}]
        paired = paired_devices()
    except Exception:
        pass

    interception_ready = False
    secure_desktop = False
    if sys.platform == "win32":
        try:
            from AutoCua.windows.controller.tool.kernel_input import driver_ready, secure_desktop_up

            interception_ready = bool(driver_ready())
            secure_desktop = bool(secure_desktop_up())
        except Exception:
            pass

    agent_screen_running = False
    agent_screen_apps: list[str] = []
    if sys.platform == "win32":
        try:
            from AutoCua.agent_screen.windows.service import running

            scr = running()
            if scr is not None:
                agent_screen_running = True
                agent_screen_apps = list(scr.opened())
        except Exception:
            pass

    with STATE.jobs_lock:
        active_jobs = sum(1 for j in STATE.jobs.values() if j.proc.poll() is None)
        total_jobs = len(STATE.jobs)

    configured_providers = {
        prov: bool(os.environ.get(env_name)) for prov, env_name in PROVIDER_ENV_VARS.items()
    }
    optional_env = {name: bool(os.environ.get(name)) for name in OPTIONAL_ENV_VARS}

    native_modules = [
        name
        for name in (
            "browser",
            "android",
            "coder",
            "computer",
            "ios",
            "linux",
            "mac",
            "windows",
            "universal_tool",
            "web",
            "vault",
            "agent_conversation",
            "agent_screen",
            "ai_browser",
            "memory_compression",
        )
        if hasattr(an, name)
    ]

    auth_required = os.environ.get("AUTOCUA_MCP_ALLOW_UNAUTH") != "1" and bool(
        os.environ.get("AUTOCUA_MCP_TOKEN")
    )

    return {
        "ok": True,
        "mcp_wrapper_version": MCP_WRAPPER_VERSION,
        "autocua_version": pkg_version,
        "autocua_path": AutoCua.__file__,
        "agent_native_path": an.__file__,
        "native_modules": native_modules,
        "os": platform.platform(),
        "python": sys.version.split()[0],
        "data_dir": str(DATA_DIR),
        "env_file": str(ENV_FILE),
        "auth_required": auth_required,
        "capabilities": {
            "desktop_full_control": sys.platform == "win32",
            "agent_screen_isolated_desktop": sys.platform == "win32",
            "agent_screen_running": agent_screen_running,
            "agent_screen_opened_apps": agent_screen_apps,
            "interception_uac_driver_ready": interception_ready,
            "secure_desktop_up": secure_desktop,
            "chrome_path": chrome_path,
            "browser_scanners_active_ports": sorted(STATE.browser_scanners.keys()),
            "adb_path": adb_path,
            "adb_devices": adb_devices,
            "android_paired_devices": paired,
            "ios_supported_on_this_os": sys.platform == "darwin",
            "coder_sandbox_supported": True,
            "web_search_supported": True,
        },
        "providers_configured": configured_providers,
        "optional_env_configured": optional_env,
        "desktop_last_scan": {
            "app": STATE.desktop_last_scan_app,
            "element_count": STATE.desktop_last_element_count,
            "timestamp": STATE.desktop_last_scan_at,
        },
        "jobs": {"active": active_jobs, "total": total_jobs},
    }


@mcp.tool()
async def autocua_status() -> CallToolResult:
    """Return AutoCua runtime status, native modules, Chrome/ADB/driver readiness, configured API providers (booleans only), and job counts."""
    try:
        data = await anyio.to_thread.run_sync(_build_status)
        return _tool_ok(data)
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")


@mcp.tool()
async def autocua_list_models(provider: str | None = None) -> CallToolResult:
    """List supported AutoCua providers and models from model_list.txt (optionally filtered by provider)."""
    models = _parse_model_list()
    if provider:
        want = provider.strip().lower()
        models = [m for m in models if m["provider"].lower() == want]
    providers = sorted({m["provider"] for m in models})
    return _tool_ok({"ok": True, "count": len(models), "providers": providers, "models": models})


@mcp.tool()
async def autocua_list_conversations() -> CallToolResult:
    """List saved AutoCua conversation sessions."""
    try:
        from AutoCua.agent_conversation import conversation

        sessions = await anyio.to_thread.run_sync(conversation.list_sessions)
        return _tool_ok({"ok": True, "count": len(sessions), "sessions": sessions})
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")


@mcp.tool()
async def autocua_get_conversation(session_id: str) -> CallToolResult:
    """Get metadata and transcript for a saved AutoCua conversation session."""
    try:
        from AutoCua.agent_conversation import conversation

        session = await anyio.to_thread.run_sync(conversation.get_session, session_id)
        return _tool_ok({"ok": True, "session": session})
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")


@mcp.tool()
async def autocua_list_vault_entries() -> CallToolResult:
    """List credential entry metadata in AutoCua's vault (sensitive field values are redacted)."""
    try:
        from AutoCua.vault import vault_service

        creds = vault_service.credentials
        redacted = _redact_structure(creds)
        return _tool_ok({"ok": True, "entries": redacted})
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")
