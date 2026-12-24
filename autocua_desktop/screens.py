"""The Agent Screens on this computer: the server's own, and one for each agent's run that works on one. Each is reached at
its own process (AutoCua/agent_screen/windows/link.py), by a connection for each kind of question, so that none waits for
another."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

from AutoCua.agent_screen.windows import link

from .server import Trouble

logger = logging.getLogger("autocua_desktop")
_AGAIN = 10.0                       # seconds until a process that did not answer is asked again


class Screens:
    def __init__(self) -> None:
        self.window: int | None = None      # this app's: agents are told by it whether the user can see their screen
        self._lines: dict[tuple[int, str], link.Line] = {}
        self._lock = threading.Lock()
        self._silent: dict[int, float] = {}
        self._mine: int | None = None       # the one the user has taken over here

    def _ask(self, pid: int, kind: str, what: str, wait: float = 10.0, **given: Any) -> tuple[dict[str, Any], bytes | None]:
        """Ask over the connection for this kind of question, made on first use."""
        key = (int(pid), kind)
        with self._lock:
            line = self._lines.get(key)
        try:
            if line is None:
                line = link.Line(key[0])
                with self._lock:
                    line, spare = self._lines.setdefault(key, line), line
                if spare is not line:
                    spare.close()
            return line.ask(what, wait, **given)
        except OSError as e:
            with self._lock:
                if self._lines.get(key) is line:
                    self._lines.pop(key, None)
            raise Trouble("That Agent Screen has closed." if key[0] not in link.there() else f"That Agent Screen does not answer: {e}") from e
        except RuntimeError as e:
            raise Trouble(str(e)) from e

    def look(self) -> list[dict[str, Any]]:
        """Those that are up, the oldest first."""
        found, now = [], time.monotonic()
        try:
            there = link.there()
        except OSError as e:
            logger.warning("no list of Agent Screens: %r", e)
            return []
        for pid in there:
            if self._silent.get(pid, 0) > now:
                continue
            try:
                told, _ = self._ask(pid, "state", "state", 3.0)
            except Trouble as e:
                logger.info("Agent Screen of process %s: %s", pid, e)
                self._silent[pid] = now + _AGAIN
                continue
            if told["running"]:
                found.append(told)
        with self._lock:
            gone = [key for key in self._lines if key[0] not in there]
            for key in gone:
                self._lines.pop(key).close()
        self._silent = {pid: at for pid, at in self._silent.items() if pid in there}
        return sorted(found, key=lambda one: one["started"])

    def small(self, pid: int, edge: int) -> bytes | None:
        return self._ask(pid, "small", "picture", 6.0, edge=edge, window=self.window)[1]

    def film(self, pid: int, edge: int, seen: int) -> tuple[int, bytes | None]:
        told, data = self._ask(pid, "film", "next", 10.0, edge=edge, seen=seen, window=self.window)
        return told["seen"], data

    def take(self, pid: int) -> None:
        if self._mine not in (None, pid):
            self.give()
        self._ask(pid, "hands", "take", 20.0)
        self._mine = pid

    def give(self) -> None:
        """Hand back the one the user has here. Its agent goes on."""
        pid, self._mine = self._mine, None
        if pid is not None:
            with self._lock:
                line = self._lines.pop((pid, "hands"), None)
            if line:
                try:
                    line.ask("give")
                except (OSError, RuntimeError) as e:
                    logger.info("handing back: %s", e)
                line.close()                # the end of the connection hands it back, too

    def act(self, pid: int, events: list[dict[str, Any]]) -> list[str]:
        if pid != self._mine:
            raise Trouble("Take the Agent Screen over first.")
        return self._ask(pid, "hands", "input", 40.0, events=events)[0]["failed"]

    def whole(self, pid: int) -> None:
        """The user's real screen goes there, till they click the white button."""
        self.give()
        self._ask(pid, "whole", "whole", None)

    def close(self, pid: int) -> None:
        self._ask(pid, "state", "close", 30.0)
