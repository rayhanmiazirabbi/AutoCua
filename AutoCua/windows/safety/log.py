"""actions.db: one row for each tool call of the MCP server and each action of an agent's own run.

What is typed, a task or any other text a caller gives is never kept, only how long it was. Commands are kept, with what
looks like a password or key taken out. A row that cannot be written is reported and never stops the action."""
import contextvars
import json
import logging
import os
import re
import sqlite3
import threading
import time
from contextlib import closing
from urllib.parse import urlsplit

from . import state

logger = logging.getLogger(__name__)
KEEP_DAYS = 30
_PLAIN = {"action", "direction", "shortcut", "element_id", "app_id", "scan_id", "mode", "provider", "model", "speed", "thinking",
          "job_id", "session_id", "port", "tab_index", "x", "y", "end_x", "end_y", "clicks", "headless", "serial", "full",
          "ocr", "scan", "fps", "watch_id", "upload_id", "question_id", "printer", "window_state", "sort"}
_SECRET = re.compile(
    r"(?i)(\b[\w-]*(?:passw(?:or)?d|pwd|secret|token|api[_-]?key|authorization|credential)[\w-]*[\"']?\s*[:=\s]\s*(?:bearer\s+|basic\s+)?)"
    r"(\"[^\"]*\"|'[^']*'|[^\s\"']+)")
_KEYLIKE = re.compile(r"\b(?:sk-|ghp_|gho_|github_pat_|xox[abp]-|AKIA|AIza|eyJ)[\w\-.]{8,}")
_USERINFO = re.compile(r"(\w+://)[^/\s@]+@")
_lock = threading.Lock()
_enabled = _pruned = False
_record = contextvars.ContextVar("autocua_action", default=None)     # the row of the tool call going on


def enable():
    global _enabled
    _enabled = True


def without_secrets(text):
    return _USERINFO.sub(r"\1***@", _KEYLIKE.sub("***", _SECRET.sub(r"\1***", str(text))))


def safe_arguments(arguments):
    """The arguments as they are kept: none of the free text in them but commands."""
    kept = {}
    for name, value in (arguments or {}).items():
        if value is None:
            continue
        if name in ("command", "args"):
            kept[name] = without_secrets(" ".join(map(str, value)) if isinstance(value, list) else value)[:500]
        elif name in ("path", "paths", "to", "target", "cwd"):       # which files were changed
            kept[name] = without_secrets(", ".join(map(str, value)) if isinstance(value, list) else value)[:500]
        elif name == "url":
            try:
                kept[name] = urlsplit(str(value)).hostname or "?"       # the rest of an address can hold a key
            except ValueError:
                kept[name] = "?"
        elif isinstance(value, (bool, int, float)) or name in _PLAIN:
            kept[name] = value if isinstance(value, (bool, int, float)) else str(value)[:80]
        else:
            kept[f"{name}_length"] = len(value) if isinstance(value, (str, list)) else 1
    return kept


def _open():
    global _pruned
    state.folder().mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(state.folder() / "actions.db", timeout=2.0)
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
        db.execute("CREATE TABLE IF NOT EXISTS actions (id INTEGER PRIMARY KEY, at REAL NOT NULL, source TEXT, caller TEXT, "
                   "pid INTEGER, tool TEXT NOT NULL, action TEXT, app TEXT, status TEXT NOT NULL, verification TEXT, ms REAL, "
                   "error TEXT, arguments TEXT)")
        db.execute("CREATE INDEX IF NOT EXISTS actions_at ON actions (at)")
        if not _pruned:
            db.execute("DELETE FROM actions WHERE at < ?", (time.time() - KEEP_DAYS * 86400,))
            db.commit()
            _pruned = True
        return db
    except BaseException:
        db.close()
        raise


def write(tool, status, source="agent", caller="", action=None, app=None, verification=None, ms=None, error=None, arguments=None):
    if not _enabled:
        return
    try:
        with _lock, closing(_open()) as db, db:
            db.execute("INSERT INTO actions (at, source, caller, pid, tool, action, app, status, verification, ms, error, arguments) "
                       "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                       (time.time(), source, caller, os.getpid(), tool, action, app, status, verification, ms,
                        without_secrets(error)[:300] if error else None, json.dumps(arguments) if arguments else None))
    except (sqlite3.Error, OSError) as e:
        logger.warning("An action could not be logged: %r", e)


def begin():
    """The row of a tool call begins: what note() is told goes into it."""
    row = {}
    _record.set(row)
    return row


def note(**facts):
    """More on the tool call going on. False when there is none."""
    row = _record.get()
    if row is None:
        return False
    row.update({name: value for name, value in facts.items() if value is not None})
    return True


def _where(tool, app, status, minutes):
    parts, values = [], []
    if tool:
        parts.append("tool = ?")
        values.append(tool)
    if app:
        parts.append("instr(lower(app), lower(?)) > 0")
        values.append(app)
    if status:
        parts.append("status = ?")
        values.append(status)
    if minutes:
        parts.append("at >= ?")
        values.append(time.time() - minutes * 60)
    return (" WHERE " + " AND ".join(parts) if parts else ""), values


def _rows(query, values):
    if not (state.folder() / "actions.db").exists():
        return []
    with _lock, closing(_open()) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute(query, values)]


def read(tool=None, app=None, status=None, minutes=None, limit=50):
    """The newest rows first."""
    where, values = _where(tool, app, status, minutes)
    rows = _rows(f"SELECT * FROM actions{where} ORDER BY id DESC LIMIT ?", [*values, max(1, min(500, limit))])
    for row in rows:
        row["at"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(row["at"]))
        row["arguments"] = json.loads(row["arguments"]) if row["arguments"] else None
    return [{name: value for name, value in row.items() if value is not None} for row in rows]


def summary(tool=None, app=None, status=None, minutes=None):
    """How often each tool and action was used, failed, was refused or not verified: the most failed first."""
    where, values = _where(tool, app, status, minutes)
    return _rows("SELECT tool, action, COUNT(*) AS calls, SUM(status = 'error') AS failed, SUM(status = 'refused') AS refused, "
                 "SUM(COALESCE(verification, '') = 'unverified') AS unverified, ROUND(AVG(ms), 1) AS average_ms, "
                 f"ROUND(MAX(ms), 1) AS slowest_ms FROM actions{where} GROUP BY tool, action ORDER BY failed DESC, calls DESC", values)
