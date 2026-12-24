"""The programs of the Start menu, by the names people say."""

from __future__ import annotations

import json
import logging
import re
import subprocess
import threading

logger = logging.getLogger("autocua_voice")


def _plain(name: str) -> str:
    """Lower case, without signs and without a version at the end: "Word 2013" is called Word."""
    name = re.sub(r"[^\w+#]+", " ", name.lower()).strip()
    return re.sub(r"( v?\d+)+$", "", name)


class Apps:
    def __init__(self, found: list[tuple[str, str]] | None = None):
        """`found`: (name, the number Windows starts it by)."""
        self._found: list[tuple[str, str]] = []
        if found is None:
            threading.Thread(target=self._look, name="apps", daemon=True).start()       # a second
        else:
            self._take(found)

    def _take(self, found: list[tuple[str, str]]) -> None:
        # Its help pages and uninstallers are in the Start menu as well.
        self._found = [(_plain(name), app) for name, app in found
                       if not re.match(r"(?i)(https?|file):", app) and not re.search(r"(?i)\buninstall|\.(html?|txt|pdf|chm|url)$", name + " " + app)]

    def _look(self) -> None:
        try:
            told = subprocess.run(["powershell", "-NoProfile", "-Command",
                                   "[Console]::OutputEncoding=[Text.Encoding]::UTF8; ConvertTo-Json -Compress @(Get-StartApps)"],
                                  capture_output=True, timeout=30, creationflags=0x08000000, check=True)
            self._take([(app["Name"], app["AppID"]) for app in json.loads(told.stdout.decode("utf-8", "replace"))])
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as e:
            logger.warning("the Start menu could not be read: %r", e)

    def find(self, said: str) -> tuple[str, str] | None:
        """The one program that is meant: by its whole name, or its end ("chrome" is Google Chrome). None when that is not clear."""
        said = _plain(said)
        if not said:
            return None
        for fits in (lambda name: name == said, lambda name: name.endswith(" " + said)):
            found = {name: app for name, app in self._found if fits(name)}
            if found:
                return next(iter(found.items())) if len(found) == 1 else None
        return None


def launch(app: str) -> None:
    subprocess.Popen(["explorer.exe", "shell:AppsFolder\\" + app])
