"""Whether everything is stopped, and which processes act for agents. Files, so that every process sees the same and a
stop outlives them all: only the user ends it, at the icon by the clock."""
import json
import os
import threading
import time
from pathlib import Path

import psutil

from ... import data_root

_FRESH = 0.05               # seconds an answer of stopped() is good for: some loops ask at every character
_lock = threading.Lock()
_seen = (0.0, None, False)  # when, of which file, the answer


def folder() -> Path:
    return data_root() / "safety"


def read_json(path):
    """What is in the file, {} when there is none. Raises ValueError or OSError when it cannot be read."""
    for turn in range(5):
        try:
            found = json.loads(path.read_bytes().decode("utf-8-sig"))       # Notepad may have added a byte order mark
            if not isinstance(found, dict):
                raise ValueError("not a JSON object")
            return found
        except FileNotFoundError:
            return {}
        except PermissionError:             # it is being replaced at this moment
            if turn == 4:
                raise
            time.sleep(0.01)


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    new = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.new")
    new.write_bytes(json.dumps(value, indent=2).encode("utf-8"))
    for turn in range(20):
        try:
            os.replace(new, path)
            return
        except PermissionError:             # it is being read at this moment
            if turn == 19:
                new.unlink(missing_ok=True)
                raise
            time.sleep(0.01)


def details():
    """{"stopped", "at", "by", "last_stop"}. A file that cannot be read counts as stopped."""
    try:
        return {"stopped": False, **read_json(folder() / "state.json")}
    except (OSError, ValueError) as e:
        return {"stopped": True, "by": f"state.json cannot be read: {e}"}


def stopped():
    global _seen
    now, where = time.monotonic(), folder()
    at, of, was = _seen
    if of == where and now - at < _FRESH:
        return was
    answer = bool(details()["stopped"])
    _seen = (now, where, answer)
    return answer


def stop(by):
    global _seen
    with _lock:
        now = time.time()
        write_json(folder() / "state.json", {"stopped": True, "at": now, "by": by, "last_stop": now})
        _seen = (0.0, None, False)


def resume():
    global _seen
    with _lock:
        try:
            last = read_json(folder() / "state.json").get("last_stop")
        except (OSError, ValueError):
            last = None
        write_json(folder() / "state.json", {"stopped": False, "at": time.time(), "last_stop": last})
        _seen = (0.0, None, False)


class StopFlag:
    """A threading.Event, the caller's own if it has one, that is also set while everything is stopped."""

    def __init__(self, event=None):
        self.event = threading.Event() if event is None else event

    def is_set(self):
        return self.event.is_set() or stopped()

    def set(self):
        self.event.set()

    def clear(self):
        self.event.clear()

    def wait(self, timeout=None):
        end = None if timeout is None else time.monotonic() + timeout
        while not self.is_set():
            left = 0.1 if end is None else min(0.1, end - time.monotonic())
            if left <= 0:
                return False
            self.event.wait(left)
        return True


# ---- the processes that act for agents

def register(pid, kind):
    """`kind`: "server", or "job" for an agent's run, which a stop ends."""
    try:
        created = psutil.Process(pid).create_time()
    except psutil.Error:
        return
    write_json(folder() / "clients" / f"{pid}.json", {"pid": pid, "created": created, "kind": kind})


def clients():
    """[(process, kind)] of those that still run. The others' files go."""
    found = []
    try:
        files = list((folder() / "clients").glob("*.json"))
    except OSError:
        return found
    for file in files:
        try:
            told = read_json(file)
            process = psutil.Process(told["pid"])
            if abs(process.create_time() - told["created"]) < 0.01:         # else another process has the number now
                found.append((process, told["kind"]))
                continue
        except (psutil.NoSuchProcess, KeyError, ValueError, TypeError):
            pass
        except (psutil.Error, OSError):
            continue
        try:
            file.unlink(missing_ok=True)
        except OSError:
            pass
    return found
