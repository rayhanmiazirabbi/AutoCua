"""Where things are, and the app's own settings. The server's settings are in .env, whoever starts it."""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any

from autocua_mcp.providers import OPTIONAL_ENV_VARS, PROVIDER_ENV_VARS
from autocua_mcp.tokens import MAIN_NAME, write_json

DEFAULTS: dict[str, Any] = {
    "server_with_app": False,       # start the server when the app starts
    "keep_server": True,            # start it again when it ends without being told to
    "tunnel_with_server": False,
    "keep_tunnel": True,
    "tunnel": "ngrok",              # or cloudflared
    "domain": "",                   # ngrok's, without https://
    "voice_with_app": False,
    "close_to_tray": True,
    "theme": "system",
}
_CHOICES = {"tunnel": ("ngrok", "cloudflared"), "theme": ("system", "light", "dark")}
_DOMAIN = re.compile(r"(?i)^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
# The server's settings in .env: (kind, what counts when the line is not there).
SERVER: dict[str, tuple[Any, str]] = {
    "AUTOCUA_MCP_HOST": (("127.0.0.1", "0.0.0.0"), "127.0.0.1"),
    "AUTOCUA_MCP_PORT": ("port", "8765"),
    "AUTOCUA_MCP_LOG_LEVEL": (("DEBUG", "INFO", "WARNING", "ERROR"), "INFO"),
    "AUTOCUA_MCP_STATEFUL": (("0", "1"), "0"),
    "AUTOCUA_FILE_INDEX": (("0", "1"), "1"),
    "AUTOCUA_AGENT_SCREEN_VIEWER": (("", "0", "1"), ""),
}
KEYS = {**{name: provider for provider, name in PROVIDER_ENV_VARS.items()}, **{name: "" for name in OPTIONAL_ENV_VARS}}


class Home:
    """The folder with .env and AutoCua_data: the one this package is in, or AUTOCUA_MCP_HOME, as for the server."""

    def __init__(self, folder: Path | str | None = None):
        self.folder = Path(folder or os.environ.get("AUTOCUA_MCP_HOME") or Path(__file__).resolve().parents[1]).resolve()
        self.data = Path(os.environ.get("AutoCua_DATA_DIR") or self.folder / "AutoCua_data")
        self.env_file = Path(os.environ.get("AutoCua_ENV_FILE") or self.folder / ".env")
        self.own = self.data / "desktop"
        self.own.mkdir(parents=True, exist_ok=True)
        self.server_log = self.own / "server.log"
        self.tunnel_log = self.own / "tunnel.log"
        self.app_log = self.own / "app.log"
        # AutoCua's modules in this process look here too, whatever folder it was started in.
        os.environ["AUTOCUA_MCP_HOME"] = str(self.folder)
        os.environ["AutoCua_DATA_DIR"], os.environ["AutoCua_ENV_FILE"] = str(self.data), str(self.env_file)
        self._lock = threading.Lock()
        self.settings = self._load()

    @property
    def python(self) -> str:
        """The interpreter for the server: this one, but the one with a console (which stays hidden)."""
        beside = Path(sys.executable).with_name("python.exe")
        return str(beside if beside.is_file() else sys.executable)

    # ---- the app's settings

    def _load(self) -> dict[str, Any]:
        try:
            told = json.loads((self.own / "settings.json").read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            told = {}
        found = dict(DEFAULTS)
        for name, value in (told if isinstance(told, dict) else {}).items():
            try:
                found[name] = self._checked(name, value)
            except ValueError:
                pass                        # the default counts
        return found

    @staticmethod
    def _checked(name: str, value: Any) -> Any:
        if name not in DEFAULTS:
            raise ValueError(f"There is no setting {name}.")
        if name == "domain":
            value = re.sub(r"(?i)^https?://", "", str(value).strip()).rstrip("/")
            if value and not _DOMAIN.match(value):
                raise ValueError("That is not a domain name. Example: my-name.ngrok-free.app")
            return value.lower()
        if name in _CHOICES:
            if value not in _CHOICES[name]:
                raise ValueError(f"{name} is one of {', '.join(_CHOICES[name])}.")
            return value
        if not isinstance(value, bool):
            raise ValueError(f"{name} is on or off.")
        return value

    def set(self, name: str, value: Any) -> None:
        value = self._checked(name, value)
        with self._lock:
            new = {**self.settings, name: value}
            write_json(self.own / "settings.json", new)
            self.settings = new

    # ---- which Agent Screen a click on a notice asked for: by a file, for the app that is open already is another process

    def ask_for(self, screen: int) -> None:
        write_json(self.own / "open.json", {"screen": screen, "at": time.time()})

    def asked_for(self) -> int | None:
        """The process whose Agent Screen is to be shown now. Said once."""
        path = self.own / "open.json"
        try:
            told = json.loads(path.read_text(encoding="utf-8"))
            path.unlink()
            return int(told["screen"]) if time.time() - told["at"] < 60 else None
        except (OSError, ValueError, KeyError, TypeError):
            return None

    # ---- .env

    def env(self) -> dict[str, str]:
        from AutoCua import read_env

        return read_env(self.env_file)

    def set_env(self, updates: dict[str, str]) -> None:
        from AutoCua import set_env

        set_env(updates, self.env_file)

    def server_settings(self, env: dict[str, str] | None = None) -> dict[str, str]:
        env = self.env() if env is None else env
        return {name: env.get(name) or default for name, (_, default) in SERVER.items()}

    def set_server(self, name: str, value: str) -> None:
        if name not in SERVER:
            raise ValueError(f"There is no server setting {name}.")
        kind, value = SERVER[name][0], str(value).strip()
        if kind == "port":
            if not value.isdigit() or not 1024 <= int(value) <= 65535:
                raise ValueError("The port is a number from 1024 to 65535.")
        elif value not in kind:
            raise ValueError(f"{name} is one of {', '.join(kind)}.")
        self.set_env({name: value})

    def set_key(self, name: str, value: str) -> None:
        if name not in KEYS:
            raise ValueError(f"There is no key {name}.")
        value = value.strip()
        if any(ord(c) < 32 for c in value) or len(value) > 4096:
            raise ValueError("A key is one line of text.")
        self.set_env({name: value})

    def child_env(self) -> dict[str, str]:
        """The environment for the server. What .env says must not lose to an older value this process was given."""
        told = self.env()
        drop = {name.upper() for name, value in told.items() if value} | set(SERVER) | {MAIN_NAME}
        env = {name: value for name, value in os.environ.items() if name.upper() not in drop}
        env.update(PYTHONUTF8="1", PYTHONUNBUFFERED="1")
        return env
