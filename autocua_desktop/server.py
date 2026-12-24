"""The MCP server's process: found, started, watched and ended."""

from __future__ import annotations

import json
import logging
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import psutil

from autocua_mcp import tokens

from .home import Home

logger = logging.getLogger("autocua_desktop")
HIDDEN = 0x08000000 | 0x00000200            # CREATE_NO_WINDOW, CREATE_NEW_PROCESS_GROUP
_BREAKAWAY = 0x01000000                     # out of the job of the one that started the app, so as not to end with it
_direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))      # never this computer's requests by a proxy


class Trouble(RuntimeError):
    """Something the user is told as it is."""


def spawn(command: list[str], log: Path, **more: Any) -> subprocess.Popen[Any]:
    """Start a program without a window that goes on when this one ends, its output in `log`."""
    if log.exists() and log.stat().st_size > 5_000_000:
        try:
            log.replace(log.with_suffix(".old.log"))
        except OSError:
            pass                            # someone reads it: it grows on
    with open(log, "ab") as out:
        for flags in (HIDDEN | _BREAKAWAY, HIDDEN):
            try:
                return subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, creationflags=flags, **more)
            except PermissionError:         # that job lets nobody out
                if flags == HIDDEN:
                    raise
    raise AssertionError


def listener(port: int) -> psutil.Process | None:
    """The process that listens on a port of this computer."""
    try:
        for one in psutil.net_connections("tcp"):
            if one.status == psutil.CONN_LISTEN and one.laddr.port == port and one.pid:
                return psutil.Process(one.pid)
    except psutil.Error:
        pass
    return None


def cwd_of(process: psutil.Process) -> str:
    try:
        return process.cwd()
    except psutil.Error:
        return ""


class Server:
    def __init__(self, home: Home):
        self.home = home
        self.lock = threading.RLock()       # one start or stop at a time
        self.process: psutil.Process | None = None
        self.child: subprocess.Popen[Any] | None = None     # the one this app started
        self.key = tokens.control_key(home.data)
        self._cpu: psutil.Process | None = None

    @property
    def port(self) -> int:
        try:
            return int(self.home.server_settings()["AUTOCUA_MCP_PORT"])
        except ValueError:
            return 8765

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    # ---- asking it

    def health(self, timeout: float = 1.5) -> dict[str, Any] | None:
        try:
            with _direct.open(self.url + "/health", timeout=timeout) as answer:
                told = json.load(answer)
            return told if isinstance(told, dict) and told.get("server") == "autocua-mcp" else None
        except (OSError, ValueError):
            return None

    def control(self, path: str, body: dict[str, Any] | None = None, timeout: float = 5.0) -> Any:
        """What /control answers: JSON, or a picture's bytes. Trouble says why not."""
        asked = urllib.request.Request(f"{self.url}/control/{path}", headers={tokens_header: self.key},
                                       data=None if body is None else json.dumps(body).encode())
        if body is not None:
            asked.add_header("Content-Type", "application/json")
        try:
            with _direct.open(asked, timeout=timeout) as answer:
                data = answer.read()
                return json.loads(data) if "json" in answer.headers.get("Content-Type", "") else data
        except urllib.error.HTTPError as e:
            try:
                told = json.load(e)
            except ValueError:
                told = {}
            if e.code in (401, 404):
                raise Trouble("The running server does not take orders from this app: it is an older version, or belongs to another "
                              "folder. Restart it from the Server page.") from e
            raise Trouble(str(told.get("error") or f"The server answered {e.code}.")) from e
        except (OSError, ValueError) as e:
            raise Trouble("The server does not answer.") from e

    def look(self) -> dict[str, Any]:
        """What is so now: {"state": off, starting, on or taken, ...}."""
        process = self.process
        if process is not None and not process.is_running():
            process = self.process = None
        process = process or listener(self.port)
        # Windows takes two seconds to refuse a connection to a port nobody listens on: it is asked only where someone does.
        health = self.health() if process is not None else None
        if health is None:
            child = self.child
            if child is not None and child.poll() is None:
                return {"state": "starting", "pid": child.pid}
            if process is None:
                return {"state": "off"}
            try:
                name, own = process.name(), "autocua_mcp.server" in " ".join(process.cmdline())
            except psutil.Error:
                name, own = "another program", False
            return {"state": "busy" if own else "taken", "pid": process.pid, "by": name}
        self.process = process
        told: dict[str, Any] = {"state": "on", "version": health.get("version"), "auth": bool(health.get("auth_required"))}
        if process is not None:
            try:
                if self._cpu is None or self._cpu.pid != process.pid:
                    self._cpu = process
                with process.oneshot():
                    told.update(pid=process.pid, started=process.create_time(), memory=process.memory_info().rss,
                                cpu=round(process.cpu_percent() / (psutil.cpu_count() or 1), 1), folder=cwd_of(process))
            except psutil.Error:
                pass
        return told

    # ---- start and stop

    def start(self, wait: float = 40.0) -> None:
        with self.lock:
            if self.health():
                return
            taken = listener(self.port)
            if taken is not None:
                raise Trouble(f"Port {self.port} is in use by {taken.name()} (process {taken.pid}). Choose another port, or end that program.")
            if not self.home.env().get(tokens.MAIN_NAME):
                import secrets

                self.home.set_env({tokens.MAIN_NAME: secrets.token_urlsafe(32)})
            at = self.home.server_settings()
            command = [self.home.python, "-m", "autocua_mcp.server", "--transport", "streamable-http",
                       "--host", at["AUTOCUA_MCP_HOST"], "--port", at["AUTOCUA_MCP_PORT"]]
            before = self.home.server_log.stat().st_size if self.home.server_log.exists() else 0
            self.child = spawn(command, self.home.server_log, cwd=str(self.home.folder), env=self.home.child_env())
            logger.info("server started as %s on port %s", self.child.pid, self.port)
            end = time.monotonic() + wait
            while time.monotonic() < end:
                if self.health(0.5):
                    return
                if self.child.poll() is not None:
                    raise Trouble(f"The server ended at once: {self._last_words(before)}")
                time.sleep(0.1)
            raise Trouble("The server has not answered yet. Look at its log.")

    def _last_words(self, before: int) -> str:
        try:
            with open(self.home.server_log, "rb") as file:
                file.seek(0, 2)
                file.seek(min(max(before, file.tell() - 8000), file.tell()))
                lines = [line for line in file.read().decode("utf-8", "replace").splitlines() if line.strip()]
            return lines[-1][:300] if lines else "it said nothing."
        except OSError:
            return "its log cannot be read."

    def stop(self) -> dict[str, Any]:
        """End it in order when it can be asked to; else its process. Gives what it said."""
        with self.lock:
            health, process = self.health(), listener(self.port)
            if process is None:
                if self.child is not None and self.child.poll() is None:        # it was still starting
                    self._end(psutil.Process(self.child.pid))
                self.child = self.process = None
                return {}
            if not health and "autocua_mcp.server" not in " ".join(process.cmdline()):
                raise Trouble(f"Port {self.port} belongs to {process.name()}, not to AutoCua. It was left alone.")
            told: dict[str, Any] = {}
            try:
                told = self.control("shutdown", {}, timeout=20)
                psutil.wait_procs([process], timeout=12)
            except Trouble as e:
                logger.info("server not asked to end: %s", e)
            if process.is_running():
                self._end(process)
            self.child = self.process = None
            logger.info("server stopped")
            return told

    @staticmethod
    def _end(process: psutil.Process) -> None:
        """This process, and the interpreter a venv's python.exe starts below itself, which is the server. Not the rest:
        an agent's programs may hold unsaved work."""
        try:
            below = [one for one in process.children(recursive=True) if "autocua_mcp.server" in " ".join(one.cmdline())]
        except psutil.Error:
            below = []
        for one in (*below, process):
            try:
                one.kill()
            except psutil.Error:
                pass
        psutil.wait_procs([*below, process], timeout=5)

    # ---- as a client does it

    def tools(self, base: str | None = None, token: str | None = None, timeout: float = 15.0) -> list[dict[str, Any]]:
        """The server's tools, asked for over MCP: also the proof that an address and a token work."""
        token = token or self.home.env().get(tokens.MAIN_NAME, "")
        asked = urllib.request.Request(
            (base or self.url) + "/mcp", data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}).encode(),
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                     "User-Agent": "AutoCua-Desktop", "ngrok-skip-browser-warning": "1", "MCP-Protocol-Version": "2025-06-18"})
        opener = _direct if base is None else urllib.request.build_opener()
        try:
            with opener.open(asked, timeout=timeout) as answer:
                text = answer.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            why = {401: "The token was refused.", 404: "Nothing answers at that address: is the tunnel on?",
                   502: "The tunnel works, but the server behind it does not answer."}.get(e.code, f"It answered with error {e.code}.")
            raise Trouble(why) from e
        except OSError as e:
            raise Trouble(f"No connection: {getattr(e, 'reason', e)}") from e
        if text.startswith(("event:", "data:")):
            text = next((line[5:] for line in text.splitlines() if line.startswith("data:")), "")
        try:
            return json.loads(text)["result"]["tools"]
        except (ValueError, KeyError, TypeError) as e:
            raise Trouble("What answers there is not an MCP server.") from e


tokens_header = "X-AutoCua-Control"         # control.HEADER; that module would bring the whole server in
