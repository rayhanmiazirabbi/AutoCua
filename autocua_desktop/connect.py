"""What to paste into an MCP client so that it finds the server."""

from __future__ import annotations

import json

HIDDEN_TOKEN = "YOUR_TOKEN"


def snippets(url: str, token: str = HIDDEN_TOKEN) -> dict[str, dict[str, str]]:
    head = f"Bearer {token}"

    def text(value: object) -> str:
        return json.dumps(value, indent=2)

    return {
        "claude-code": {"name": "Claude Code", "where": "Run in a terminal",
                        "text": f'claude mcp add --transport http autocua {url} --header "Authorization: {head}"'},
        "claude-desktop": {"name": "Claude Desktop", "where": "claude_desktop_config.json (needs Node.js)", "text": text(
            {"mcpServers": {"autocua": {"command": "npx", "args": ["-y", "mcp-remote", url, "--header", "Authorization:${AUTH}"],
                                        "env": {"AUTH": head}}}})},
        "cursor": {"name": "Cursor", "where": "~/.cursor/mcp.json", "text": text(
            {"mcpServers": {"autocua": {"url": url, "headers": {"Authorization": head}}}})},
        "vscode": {"name": "VS Code", "where": ".vscode/mcp.json", "text": text(
            {"servers": {"autocua": {"type": "http", "url": url, "headers": {"Authorization": head}}}})},
        "codex": {"name": "Codex", "where": "~/.codex/config.toml", "text":
                  f'[mcp_servers.autocua]\nurl = "{url}"\nhttp_headers = {{ "Authorization" = "{head}" }}'},
        "other": {"name": "Other", "where": "Streamable HTTP", "text": f"URL: {url}\nHeader: Authorization: {head}"},
    }
