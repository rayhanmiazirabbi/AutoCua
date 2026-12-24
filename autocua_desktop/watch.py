"""Looks every two seconds at what is so, keeps it for the window, and starts again what ended without being told to."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

from autocua_mcp import tokens

from .home import Home
from .screens import Screens
from .server import Server, Trouble
from .tunnel import Tunnel
from .voice import Voice

logger = logging.getLogger("autocua_desktop")
EVERY = 2.0
_PAUSES = (2, 5, 15, 60, 300)               # seconds before each new start of what keeps ending
_STEADY = 600                               # up so long, it counts as well again


class Keeper:
    """Whether something that should be up is to be started again now."""

    def __init__(self) -> None:
        self.wanted = False                 # only what the user started here: another's server is not this app's to revive
        self.tries, self.next, self.up_since = 0, 0.0, None

    def due(self, up: bool, now: float) -> bool:
        if up:
            self.up_since = self.up_since or now
            if now - self.up_since > _STEADY:
                self.tries = 0
            return False
        if not self.wanted:
            return False
        if self.up_since is not None or not self.next:          # it ended just now
            self.up_since, self.next = None, now + _PAUSES[min(self.tries, len(_PAUSES) - 1)]
        if now < self.next:
            return False
        self.tries += 1
        self.next = now + _PAUSES[min(self.tries, len(_PAUSES) - 1)]
        return True


class Watch:
    def __init__(self, home: Home, server: Server, tunnel: Tunnel, tell: Callable[[str, str], None]):
        self.home, self.server, self.tunnel, self.tell = home, server, tunnel, tell
        self.visible = True                 # someone looks: then also what costs a little more is asked
        self.server_keeper, self.tunnel_keeper = Keeper(), Keeper()
        self.screens = Screens()
        self.voice = Voice(home)
        self.now: dict[str, Any] = {"ready": False}
        self._wake, self._over = threading.Event(), False
        self._looking = threading.Lock()
        self.on_change: Callable[[dict[str, Any]], None] = lambda now: None

    def start(self) -> None:
        threading.Thread(target=self._run, name="watch", daemon=True).start()

    def end(self) -> None:
        self._over = True
        self._wake.set()

    def _run(self) -> None:
        while not self._over:
            try:
                self.look()
                self._revive()
            except Exception:
                logger.exception("watch")
            self._wake.wait(EVERY if self.visible else 5.0)
            self._wake.clear()

    def look(self) -> dict[str, Any]:
        """See what is so now."""
        with self._looking:
            from AutoCua.windows.safety import state as safety

            server, tunnel, env = self.server.look(), self.tunnel.look(), self.home.env()
            told: dict[str, Any] = {"ready": True, "at": time.time(), "server": server, "tunnel": tunnel, "home": str(self.home.folder),
                                    "url": self.server.url + "/mcp", "public": f"{tunnel['url']}/mcp" if tunnel.get("url") else None,
                                    "safety": safety.details(), "settings": self.home.settings, "server_settings": self.home.server_settings(env),
                                    "control": None, "screens": self.screens.look() if self.visible else [], "voice": self.voice.look()}
            if server["state"] == "on" and self.visible:
                try:
                    told["control"] = control = self.server.control("state")
                    server["restart"] = control.get("settings") != tokens.settings_print(env)
                except Trouble as e:
                    server["older"] = str(e)
            try:
                told["hotkey"] = safety.read_json(safety.folder() / "guardian.json").get("hotkey") if server["state"] == "on" else None
            except (OSError, ValueError):
                told["hotkey"] = None
            self.now = told
        self.on_change(told)
        return told

    def _revive(self) -> None:
        now, settings = time.monotonic(), self.home.settings
        for name, part, keeper, keep in (("server", self.server, self.server_keeper, settings["keep_server"]),
                                         ("tunnel", self.tunnel, self.tunnel_keeper, settings["keep_tunnel"])):
            up = self.now[name]["state"] != "off"
            if name == "tunnel" and self.now["server"]["state"] != "on":
                continue                    # it would lead nowhere
            if keeper.due(up, now) and keep:
                if not part.lock.acquire(blocking=False):       # the user is starting or stopping it now
                    continue
                try:
                    logger.warning("the %s ended by itself: starting it again (try %s)", name, keeper.tries)
                    if keeper.tries == 1:
                        self.tell(f"The {name} ended", "It is being started again.")
                    part.start()
                except Trouble as e:
                    logger.error("the %s did not start: %s", name, e)
                    if keeper.tries == 3:
                        self.tell(f"The {name} does not start", str(e))
                finally:
                    part.lock.release()
