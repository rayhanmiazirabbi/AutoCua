"""The tunnel that gives the server a public address: ngrok or cloudflared, whichever the user has."""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import threading
import time
import urllib.request
from typing import Any

import psutil

from .home import Home
from .server import HIDDEN, Server, Trouble, _direct, spawn

logger = logging.getLogger("autocua_desktop")
_QUICK = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
PAGES = {"ngrok": "https://ngrok.com/download", "cloudflared": "https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/"}


def _points_to(line: list[str], port: int) -> bool:
    """Whether a tunnel's command line leads to this port."""
    return any(re.fullmatch(rf"(?:https?://)?(?:(?:localhost|127\.0\.0\.1|\[::1\]):)?{port}", part) for part in line[1:])


class Tunnel:
    def __init__(self, home: Home, server: Server):
        self.home, self.server = home, server
        self.lock = threading.RLock()
        self.process: psutil.Process | None = None
        self.child: subprocess.Popen[Any] | None = None

    def program(self, name: str | None = None) -> str | None:
        return shutil.which(name or self.home.settings["tunnel"])

    def _find(self) -> psutil.Process | None:
        """A tunnel to the server's port, whoever started it."""
        port = self.server.port
        for one in psutil.process_iter(["name"]):
            if (one.info["name"] or "").lower() in ("ngrok.exe", "cloudflared.exe"):
                try:
                    if _points_to(one.cmdline(), port):
                        return one
                except psutil.Error:
                    pass
        return None

    def _address(self, process: psutil.Process) -> str | None:
        if process.name().lower().startswith("ngrok"):
            for port in (4040, 4041, 4042):         # ngrok's own page, or the next free port
                try:
                    with _direct.open(f"http://127.0.0.1:{port}/api/tunnels", timeout=1) as answer:
                        for one in json.load(answer)["tunnels"]:
                            if re.search(rf":{self.server.port}/?$", one["config"]["addr"]) and one["public_url"].startswith("https"):
                                return one["public_url"]
                except (OSError, ValueError, KeyError, TypeError):
                    pass
            return None
        found = _QUICK.findall(self._log())
        return found[-1] if found else None

    def _log(self) -> str:
        try:
            with open(self.home.tunnel_log, "rb") as file:
                return file.read(200_000).decode("utf-8", "replace")
        except OSError:
            return ""

    def look(self) -> dict[str, Any]:
        process = self.process
        if process is None or not process.is_running():
            process = self.process = self._find()
        if process is None:
            return {"state": "off"}
        try:
            url = self._address(process)
            return {"state": "on" if url else "starting", "url": url, "pid": process.pid, "started": process.create_time(),
                    "provider": process.name().lower().removesuffix(".exe")}
        except psutil.Error:
            self.process = None
            return {"state": "off"}

    def start(self, wait: float = 20.0) -> None:
        with self.lock:
            if self.look()["state"] == "on":
                return
            health = self.server.health()
            if health and not health.get("auth_required"):
                raise Trouble("The server asks for no token now. A public address would let anyone use this computer. Restart the server "
                              "without --allow-unauth first.")
            name, port = self.home.settings["tunnel"], self.server.port
            program = self.program()
            if program is None:
                raise Trouble(f"{name} is not installed. Get it at {PAGES[name]}")
            if name == "ngrok":
                command = [program, "http", f"127.0.0.1:{port}", "--log", "stdout"]
                if self.home.settings["domain"]:
                    command.append(f"--url=https://{self.home.settings['domain']}")
            else:
                command = [program, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"]
            old = self._find()
            if old is not None:
                old.kill()                  # one that has no address would keep the domain
                old.wait(5)
            self.home.tunnel_log.write_bytes(b"")           # each run has a log of its own: the address is read from it
            self.child = spawn(command, self.home.tunnel_log, cwd=str(self.home.own))
            end = time.monotonic() + wait
            while time.monotonic() < end:
                if self.look()["state"] == "on":
                    logger.info("tunnel started")
                    return
                if self.child.poll() is not None:
                    raise Trouble(self._why())
                time.sleep(0.2)
            raise Trouble(f"The tunnel has no address yet. {self._why()}")

    def _why(self) -> str:
        found = re.findall(r'(?:err="?|ERR_NGROK_\d+|ERROR:?\s|ERR )([^\r\n]*)', self._log())
        said = next((line.strip(' "') for line in reversed(found) if line.strip(' "') and "<nil>" not in line), "")
        if "ERR_NGROK_4018" in self._log() or "authtoken" in said:
            return "ngrok needs your authtoken: enter it on the Public address page."
        return said[:300] or "Look at the tunnel's log."

    def stop(self) -> None:
        with self.lock:
            while (process := self._find()) is not None:
                process.kill()
                process.wait(5)
            self.process = self.child = None
            logger.info("tunnel stopped")

    def set_authtoken(self, token: str) -> None:
        program = self.program("ngrok")
        if program is None:
            raise Trouble(f"ngrok is not installed. Get it at {PAGES['ngrok']}")
        if not re.fullmatch(r"[A-Za-z0-9_-]{20,200}", token.strip()):
            raise Trouble("That does not look like an ngrok authtoken.")
        done = subprocess.run([program, "config", "add-authtoken", token.strip()], capture_output=True, text=True, timeout=20, creationflags=HIDDEN)
        if done.returncode:
            raise Trouble("ngrok did not take it.")


def reachable(url: str, timeout: float = 10.0) -> float:
    """Milliseconds to the server and back by its public address."""
    began = time.perf_counter()
    asked = urllib.request.Request(url + "/health", headers={"ngrok-skip-browser-warning": "1", "User-Agent": "AutoCua-Desktop"})
    try:
        with urllib.request.urlopen(asked, timeout=timeout) as answer:
            if json.load(answer).get("server") != "autocua-mcp":
                raise ValueError
    except (OSError, ValueError, AttributeError) as e:
        raise Trouble("The public address does not lead to the server.") from e
    return round((time.perf_counter() - began) * 1000)
