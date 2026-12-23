"""MCP resources and the prompt."""

from __future__ import annotations

import json

from .status import _build_status
from .core import _parse_model_list, mcp


@mcp.resource("autocua://status", name="AutoCua Status", mime_type="application/json")
def resource_status() -> str:
    return json.dumps(_build_status(), indent=2, default=str)


@mcp.resource("autocua://models", name="AutoCua Models", mime_type="application/json")
def resource_models() -> str:
    return json.dumps(_parse_model_list(), indent=2, default=str)


@mcp.prompt(name="test_all_abilities", description="Guide an MCP client through safely testing all AutoCua abilities.")
def prompt_test_all_abilities() -> str:
    return (
        "Run a safe end-to-end test of every AutoCua MCP capability:\n"
        "1. Call `autocua_status` and `autocua_list_models` to inspect modules, providers, Chrome, and ADB.\n"
        "2. Call `shell_run` with a read-only command (e.g. `echo autocua-ok`).\n"
        "3. Call `desktop_list_windows`, `desktop_screenshot`, `desktop_ocr`, and `desktop_scan`.\n"
        "4. Test the isolated Agent Screen: `agent_screen_start`, `agent_screen_run_shell`, `agent_screen_screenshot`, `agent_screen_scan`, then `agent_screen_stop`.\n"
        "5. Test browser automation: `browser_launch(port=9444, headless=True, url='https://example.com')`, `browser_tabs`, `browser_scan`, `browser_stop_scanner`.\n"
        "6. Call `android_status`, `autocua_list_conversations`, and `autocua_list_vault_entries`.\n"
        "7. Optionally test `web_search` and `agent_run_start(mode='coder', ...)` using a configured provider."
    )
