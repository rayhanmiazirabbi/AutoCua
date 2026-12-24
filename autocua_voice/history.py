"""What was dictated lately, so that a text that got lost can be had again: AutoCua_data/voice/history.json. Standard library only."""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any

from .config import KEEPS, write

FILE, MOST = "history.json", 500


def read(folder: Path, keep: str) -> list[dict[str, Any]]:
    """The newest last, without those that are too old."""
    try:
        told = json.loads((folder / FILE).read_text(encoding="utf-8"))["texts"]
        since = time.time() - KEEPS[keep] * 86400
        return [one for one in told if isinstance(one, dict) and isinstance(one.get("text"), str) and one.get("at", 0) >= since][-MOST:]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def clear(folder: Path) -> None:
    (folder / FILE).unlink(missing_ok=True)


class History:
    def __init__(self, folder: Path, keep: str):
        self.folder, self.keep, self._now = folder, keep, ""
        if keep == "off":
            clear(folder)
        elif (folder / FILE).is_file():
            write(folder / FILE, {"texts": read(folder, keep)})         # the old ones go

    def put(self, text: str, program: str) -> None:
        """The dictation that goes on now is this text. The file is read each time, for the desktop app may have cleared it."""
        if self.keep == "off" or not text.strip():
            return
        self._now = self._now or uuid.uuid4().hex
        rest = [one for one in read(self.folder, self.keep) if one.get("id") != self._now]
        write(self.folder / FILE, {"texts": [*rest, {"id": self._now, "at": time.time(), "program": program, "text": text.strip()}][-MOST:]})

    def done(self) -> None:
        """What comes next is another text."""
        self._now = ""
