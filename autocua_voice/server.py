"""The AutoCua server on this computer, by its /control route (autocua_mcp/control.py), and the switch that stops everything."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

_direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))      # never this computer's requests by a proxy


class Trouble(RuntimeError):
    """Something the user is told as it is."""


class Server:
    def __init__(self, home: Path | None = None):
        """`home`: the folder with .env and AutoCua_data. Without it, as the environment says, or the one this package is in."""
        env = {} if home else os.environ
        home = Path(home or os.environ.get("AUTOCUA_MCP_HOME") or Path(__file__).resolve().parents[1]).resolve()
        self.data = Path(env.get("AutoCua_DATA_DIR") or home / "AutoCua_data")
        self._env = Path(env.get("AutoCua_ENV_FILE") or home / ".env")
        # AutoCua's modules in this process look here, too: a stop must reach that server's agents.
        os.environ["AutoCua_DATA_DIR"], os.environ["AutoCua_ENV_FILE"] = str(self.data), str(self._env)
        try:
            import dotenv  # noqa: F401  (AutoCua.read_env needs it)
            from AutoCua.windows.safety import guardian, state
        except ImportError as e:
            raise Trouble(f"A package is missing ({e.name}): pip install psutil python-dotenv") from e
        self._guardian, self._state = guardian, state

    def stop_all(self) -> int:
        """As Ctrl+Alt+F12. Without the server, so that it works while that one is busy or hangs. Gives how many processes ended."""
        return len(self._guardian.stop_all("voice"))

    def stopped(self) -> bool:
        return bool(self._state.details()["stopped"])

    def _ask(self, path: str, body: dict[str, Any] | None = None, timeout: float = 10, **query: str) -> dict[str, Any]:
        from AutoCua import read_env

        port = read_env(self._env).get("AUTOCUA_MCP_PORT") or "8765"
        try:
            key = (self.data / "control" / "control.key").read_text(encoding="ascii").strip()
        except OSError:
            raise Trouble("The AutoCua server has not run here yet. Start it in AutoCua Control.") from None
        asked = urllib.request.Request(f"http://127.0.0.1:{port}/control/{path}" + ("?" + urllib.parse.urlencode(query) if query else ""),
                                       headers={"x-autocua-control": key, "Content-Type": "application/json"},
                                       data=None if body is None else json.dumps(body).encode())
        try:
            with _direct.open(asked, timeout=timeout) as answer:
                return json.load(answer)
        except urllib.error.HTTPError as e:
            if e.code in (401, 404, 405):
                raise Trouble("The server that runs is an older version, or another folder's. It does not do this. Restart it.") from e
            try:
                told = json.load(e).get("error")
            except (ValueError, AttributeError):
                told = None
            raise Trouble(str(told or f"The server answered {e.code}.")) from e
        except (OSError, ValueError) as e:
            raise Trouble("The AutoCua server does not answer. Start it in AutoCua Control.") from e

    def has_key(self, provider: str) -> bool:
        from AutoCua import read_env
        from autocua_mcp.providers import PROVIDER_ENV_VARS

        name = PROVIDER_ENV_VARS.get(provider, "")
        return provider == "ollama" or bool(name and (read_env(self._env).get(name) or os.environ.get(name)))

    def runs(self) -> list[dict[str, Any]]:
        return self._ask("state")["runs"]

    def start(self, task: str, **how: str) -> str:
        return self._ask("run_start", {"task": task, "caller": "voice", **how})["job_id"]

    def rewrite(self, text: str, instructions: str, provider: str, model: str) -> str:
        """The text as the model gives it. It goes to that provider."""
        if not model or not self.has_key(provider):
            raise Trouble("This needs a model and its key: choose one on the Voice page.")
        return self._ask("rewrite", {"text": text, "instructions": instructions, "provider": provider, "model": model}, timeout=45)["text"]

    def run(self, job: str) -> dict[str, Any]:
        return self._ask("run", job_id=job)

    def end(self, job: str) -> None:
        self._ask("stop_work", {"job_id": job})
