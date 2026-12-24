"""Who may use the server: the main token of .env, and named ones that can end or be revoked one by one.

    <data folder>/control/tokens.json     the named tokens: only their SHA-256, never the tokens
    <data folder>/control/used.json       when each was last used, written by the server
    <data folder>/control/control.key     the key of /control, for the desktop app on this computer (control.py)

Changes count at once, without a restart: the files are looked at with each request, and read when they changed. This
module imports nothing of the server's, so that the desktop app can use it."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any

MAIN = "main"
MAIN_NAME = "AUTOCUA_MCP_TOKEN"
PREFIX = "acua_"
_USED_EVERY = 30.0          # seconds between two writes of used.json
logger = logging.getLogger("autocua_mcp")
_files = threading.Lock()


def folder(data_dir: Path) -> Path:
    return Path(data_dir) / "control"


def _digest(token: str) -> str:
    # The tokens are 256 random bits: a plain hash is enough, there is nothing to guess.
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _stamp(path: Path) -> tuple[int, int] | None:
    try:
        told = path.stat()
        return told.st_mtime_ns, told.st_size
    except OSError:
        return None


def write_json(path: Path, value: Any) -> None:
    """All or nothing: a reader finds the old file or the new one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    new = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.new")
    new.write_text(json.dumps(value, indent=2), encoding="utf-8")
    for turn in range(20):
        try:
            os.replace(new, path)
            return
        except PermissionError:             # Windows: it is being read at this moment
            if turn == 19:
                new.unlink(missing_ok=True)
                raise
            time.sleep(0.01)


def _read(path: Path) -> list[dict[str, Any]]:
    """The named tokens. Raises ValueError or OSError when the file cannot be used."""
    for turn in range(5):
        try:
            found = json.loads(path.read_text(encoding="utf-8-sig"))["tokens"]
            break
        except FileNotFoundError:
            return []
        except PermissionError:
            if turn == 4:
                raise
            time.sleep(0.01)
        except (KeyError, TypeError) as e:
            raise ValueError("not a list of tokens") from e
    if not isinstance(found, list) or not all(isinstance(t, dict) and t.get("id") and t.get("hash") for t in found):
        raise ValueError("not a list of tokens")
    return found


# ---- for the desktop app

def listed(data_dir: Path) -> list[dict[str, Any]]:
    """The named tokens without their hashes, with when they were last used."""
    try:
        used = json.loads((folder(data_dir) / "used.json").read_text(encoding="utf-8"))
        used = used if isinstance(used, dict) else {}
    except (OSError, ValueError):
        used = {}
    now = time.time()
    found = []
    for one in [{"id": MAIN}, *_read(folder(data_dir) / "tokens.json")]:
        ends = one.get("expires")
        found.append({**{k: v for k, v in one.items() if k != "hash"}, "expired": bool(ends and ends <= now),
                      "last_used": (used.get(one["id"]) or {}).get("at"), "calls": (used.get(one["id"]) or {}).get("calls", 0)})
    return found


def create(data_dir: Path, name: str, days: float | None = None) -> tuple[str, dict[str, Any]]:
    """(the token, what is kept of it). The token is told this once."""
    name = " ".join(name.split())[:60]
    if not name:
        raise ValueError("Give the token a name.")
    if days is not None and not 0 < days <= 3650:
        raise ValueError("A token lasts between one day and ten years.")
    path = folder(data_dir) / "tokens.json"
    with _files:
        known = _read(path)
        if any(t.get("name", "").lower() == name.lower() for t in known):
            raise ValueError(f"There is a token named {name} already.")
        token, now = PREFIX + secrets.token_urlsafe(32), time.time()
        row = {"id": secrets.token_hex(6), "name": name, "hint": token[-4:], "created": now,
               "expires": now + days * 86400 if days else None, "hash": _digest(token)}
        write_json(path, {"tokens": [*known, row]})
    return token, {k: v for k, v in row.items() if k != "hash"}


def revoke(data_dir: Path, token_id: str) -> bool:
    path = folder(data_dir) / "tokens.json"
    with _files:
        known = _read(path)
        left = [t for t in known if t["id"] != token_id]
        if len(left) == len(known):
            return False
        write_json(path, {"tokens": left})
    return True


def control_key(data_dir: Path) -> str:
    """The key of /control, made on first use. Whoever comes second takes the first one's."""
    path = folder(data_dir) / "control.key"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(path, "x", encoding="ascii") as file:
            file.write(secrets.token_urlsafe(32))
    except FileExistsError:
        pass
    for _ in range(20):
        key = path.read_text(encoding="ascii").strip()
        if key:
            return key
        time.sleep(0.01)                    # the other one is writing it now
    raise OSError(f"{path} is empty: delete it")


def settings_print(values: dict[str, str]) -> str:
    """A short print of .env's settings without the main token: another one than the server started with means that it
    has to be started again to follow them."""
    told = {name: value for name, value in values.items() if value and name != MAIN_NAME}
    return hashlib.sha256(json.dumps(told, sort_keys=True).encode("utf-8")).hexdigest()[:16]


# ---- for the server

class Gatekeeper:
    """Says whose a token is. `main` is the main token at the start; when it is .env's, a new one there counts at once."""

    def __init__(self, data_dir: Path, main: str, env_file: Path | None = None):
        self._data_dir, self._main = Path(data_dir), main
        self._path = folder(data_dir) / "tokens.json"
        self._env = env_file if env_file and self._env_token(env_file) == main else None
        self._env_seen = _stamp(env_file) if self._env else None
        self._seen: Any = 0                 # no stamp yet
        self._named: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._used: dict[str, dict[str, Any]] = {}
        self._written = time.monotonic()
        self.refused = 0                    # requests without a right token since the start
        self.refused_at: float | None = None
        try:
            told = json.loads((folder(data_dir) / "used.json").read_text(encoding="utf-8"))
            self._used = {k: v for k, v in told.items() if isinstance(v, dict)}
        except (OSError, ValueError, AttributeError):
            pass

    @staticmethod
    def _env_token(path: Path) -> str:
        from dotenv import dotenv_values

        try:
            return (dotenv_values(path, encoding="utf-8-sig").get(MAIN_NAME) or "").strip()
        except (OSError, ValueError):
            return ""

    def _look(self) -> None:
        if self._env is not None:
            stamp = _stamp(self._env)
            if stamp and stamp != self._env_seen:
                new = self._env_token(self._env)
                if new:                     # none: the file is half written or was emptied. The old one stays
                    self._main, self._env_seen = new, stamp
        stamp = _stamp(self._path)
        if stamp != self._seen:
            try:
                self._named = _read(self._path)
                self._seen = stamp
            except (OSError, ValueError) as e:      # none of the named ones counts until it is mended
                self._named = []
                self._seen = stamp
                logger.error("The named tokens cannot be read, only the main one counts: %s", e)

    def whose(self, provided: str) -> str | None:
        """The id of the token's row, "main", or None when it may not come in."""
        found = None
        with self._lock:
            self._look()
            if provided and self._main and hmac.compare_digest(provided.encode("utf-8"), self._main.encode("utf-8")):
                found = MAIN
            elif provided:
                digest, now = _digest(provided), time.time()
                for one in self._named:
                    if hmac.compare_digest(digest, str(one["hash"])) and not (one.get("expires") and one["expires"] <= now):
                        found = one["id"]
            if found is None:
                self.refused += 1
                self.refused_at = time.time()
                return None
            row = self._used.setdefault(found, {"calls": 0})
            row["at"], row["calls"] = time.time(), row.get("calls", 0) + 1
            due = time.monotonic() - self._written > _USED_EVERY or row["calls"] == 1
        if due:
            self.save()
        return found

    def save(self) -> None:
        with self._lock:
            self._written = time.monotonic()
            told = {name: dict(row) for name, row in self._used.items()}
        try:
            write_json(folder(self._data_dir) / "used.json", told)
        except OSError as e:
            logger.warning("When the tokens were used could not be kept: %s", e)
