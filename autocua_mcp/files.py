"""Files: find them by name on whole drives at once, find text in them, read, write and edit them, copy, move and delete.

The index behind the search is AutoCua/windows/files/index.rs."""

from __future__ import annotations

import ctypes
import os
import re
import shutil
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import anyio
from mcp.types import CallToolResult

from .core import DATA_DIR, _tool_err, _tool_ok, logger, mcp

INDEX_DIR = DATA_DIR / "file_index"
READ_MOST = 100_000             # characters in an answer of file_read
EDIT_MOST = 50 << 20
_index: Any = None
_index_lock = threading.Lock()
_change_lock = threading.Lock()     # one change of files at a time


def index():
    """The index, which starts to fill at the first call. AUTOCUA_FILE_INDEX=0 indexes no drive: each search then walks."""
    global _index
    with _index_lock:
        if _index is None:
            if sys.platform != "win32":
                raise RuntimeError("file_search and file_grep need Windows")
            try:
                from AutoCua.agent_native.windows.files import FileIndex
            except ImportError as exc:
                raise RuntimeError("AutoCua's compiled module is older than this tool: build it again") from exc
            _index = FileIndex(str(INDEX_DIR), [] if os.environ.get("AUTOCUA_FILE_INDEX") == "0" else None)
        return _index


def start() -> None:
    """Called by a server that stays: so the index is there before the first search."""
    if sys.platform == "win32":
        try:
            index()
        except Exception as exc:
            logger.warning("No file index: %s", exc)


async def _answer(work) -> CallToolResult:
    try:
        return _tool_ok({"ok": True, **await anyio.to_thread.run_sync(work)})
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")


# ---- helpers

def _path(path: str) -> str:
    """The whole path. One that is not whole would depend on where the server was started."""
    given = os.path.expandvars(os.path.expanduser(str(path).strip().strip('"')))
    if not os.path.isabs(given) or (sys.platform == "win32" and not os.path.splitdrive(given)[0]):
        raise ValueError(f"Give the whole path, like C:\\folder\\file.txt, not {path!r}")
    return os.path.normpath(given)


def _patterns(names: str | None) -> list[str]:
    """"*.py, .rs md" as patterns for a whole name."""
    found = [n for n in re.split(r"[,;|\s]+", names or "") if n]
    return [n if "*" in n or "?" in n else f"*.{n.lstrip('.')}" if n.startswith(".") or "." not in n else n for n in found]


def _when(seconds: float) -> str:
    return datetime.fromtimestamp(seconds).strftime("%Y-%m-%d %H:%M:%S")


def _bytes(size: str | int | None) -> int | None:
    if size is None or isinstance(size, int):
        return size
    told = re.fullmatch(r"\s*([\d.]+)\s*([kmgt]?)i?b?\s*", str(size), re.I)
    if not told:
        raise ValueError(f"A size is like 500, 20KB, 1.5MB or 2GB, not {size!r}")
    return int(float(told[1]) * 1024 ** " kmgt".index(told[2].lower() or " "))


def _within(path: str, folder: str) -> bool:
    path, folder = os.path.normcase(path), os.path.normcase(folder)
    return path == folder or path.startswith(folder.rstrip("\\/") + os.sep)


def _may_change(tool_action: str, *paths: str) -> None:
    """The user's rule for files, and never what holds the rules themselves."""
    if sys.platform != "win32":
        return
    from AutoCua.windows import safety

    own = os.path.realpath(safety.state.folder())
    for path in paths:
        real = os.path.realpath(path)
        if _within(real, own) or _within(own, real):
            raise safety.Refused("blocked", f"{path} holds the user's rules for AutoCua. Only they change it.")
    safety.check("files", f"{tool_action}: {', '.join(paths[:4])}{' ...' if len(paths) > 4 else ''}")


def _decode(raw: bytes) -> tuple[str, str]:
    """The text and its encoding, by which it can be written back byte for byte."""
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig"), "utf-8-sig"
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        kind = "utf-16-le" if raw[0] == 0xFF else "utf-16-be"
        return raw.decode(kind), kind            # its mark stays, as the first character
    if b"\0" in raw[:8192]:
        raise ValueError("This is not a text file")
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        try:
            return raw.decode("cp1252"), "cp1252"
        except UnicodeDecodeError:
            return raw.decode("latin-1"), "latin-1"


def _put(path: str, raw: bytes) -> None:
    """All of it or nothing: written beside the file, then put in its place."""
    path = os.path.realpath(path)
    part = _part_of(path)
    try:
        with open(part, "xb") as out:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
        _place(part, path)
    finally:
        if os.path.exists(part):
            os.remove(part)


def _part_of(path: str) -> str:
    return f"{path}.{uuid.uuid4().hex[:8]}.part"


def _place(part: str, path: str, new: bool = False) -> None:
    """A written file in the place of another, with the old one's rights kept. `new`: an error if there is one."""
    if new:
        os.rename(part, path)           # on Windows it never writes over
    elif sys.platform == "win32" and os.path.exists(path):
        replace = ctypes.WinDLL("kernel32", use_last_error=True).ReplaceFileW
        replace.argtypes = [ctypes.c_wchar_p] * 3 + [ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p]
        if not replace(path, part, None, 0, None, None):
            raise ctypes.WinError(ctypes.get_last_error())
    else:
        os.replace(part, path)


# ---- find

@mcp.tool()
async def file_search(
    query: str = "",
    path: str | None = None,
    ext: str | None = None,
    kind: str = "any",
    recursive: bool = True,
    min_size: str | int | None = None,
    max_size: str | int | None = None,
    changed_within_days: float | None = None,
    changed_before_days: float | None = None,
    sort: str = "best",
    regex: bool = False,
    limit: int = 50,
    timeout_seconds: float = 20.0,
) -> CallToolResult:
    """Find files and folders by name, on all fixed drives at once, in milliseconds. Use this, not a shell command that walks
    the drive. It is up to date: a file made a moment ago is found.
    `query`: words that must all be in the name, in any order, upper or lower case. "words in quotes" stay together; `*.pdf`
    or `inv?ice*` fits the whole name; `!word` must not be in it; a word with `\\` in it (`projects\\*\\src`) is looked for in
    the path. Empty: everything, for `ext`, sizes, dates or a folder's list. With `regex` it is a regex for the name.
    `path`: only in this folder; with `recursive` false only directly in it. `ext`: "pdf" or "mp4,mkv". `kind`: any, file, folder.
    Sizes like "20MB". `changed_within_days` 1 is the last 24 hours, `changed_before_days` 365 is older than a year.
    `sort`: best (the closest name, the user's own files before programs' files, then the newest), newest, oldest, largest,
    smallest, name. `total` counts all that fit, `results` has the first `limit`."""

    def _run():
        began, now = time.perf_counter(), time.time()
        low, high = _bytes(min_size), _bytes(max_size)
        what = kind.strip().lower()
        if what == "any" and (low is not None or high is not None or ext):
            what = "file"           # a folder has no size and no ending
        since = 0 if changed_within_days is None else max(0, int(now - changed_within_days * 86400))
        until = 2**32 - 1 if changed_before_days is None else max(0, int(now - changed_before_days * 86400))
        found = index().search(
            query, _path(path) if path else None, _patterns(ext), what, regex, recursive,
            (low or 0, 2**64 - 1 if high is None else high), (since, until), sort.strip().lower(), max(1, min(limit, 2000)),
            timeout_seconds)
        results = [{"path": hit["path"], **({"folder": True} if hit["folder"] else {"size": hit["size"]}),
                    "changed": _when(hit["changed"])} for hit in found["results"]]
        return {"total": found["total"], "shown": len(results), "ms": round((time.perf_counter() - began) * 1000, 1),
                **({"notes": found["notes"]} if found["notes"] else {}), "results": results}

    return await _answer(_run)


@mcp.tool()
async def file_grep(
    pattern: str,
    path: str,
    files: str | None = None,
    regex: bool = True,
    ignore_case: bool = False,
    context: int = 0,
    limit: int = 100,
    per_file: int = 20,
    everything: bool = False,
    timeout_seconds: float = 20.0,
) -> CallToolResult:
    """Find lines of text in the files of a folder and all below it, or in one file, very fast. Files changed last come first.
    `pattern` is a regex, or plain text with `regex` false. `files`: only names like "*.py" or "py,rs,toml".
    `context`: lines to give before and after each. `limit`: lines in all; `per_file`: lines of one file (`count` has them all).
    Left out are files that are no text or over 50 MB and, unless `everything`, folders like node_modules, .git, venv and target.
    `more` says that there is more than was given."""

    def _run():
        began = time.perf_counter()
        found = index().grep(
            pattern if regex else re.sub(r"([\\.+*?()|\[\]{}^$#&\-~])", r"\\\1", pattern), _path(path), _patterns(files), ignore_case,
            max(0, min(context, 20)), max(1, min(limit, 2000)), max(1, min(per_file, 2000)), everything, 50 << 20, timeout_seconds)
        if not found["notes"]:
            del found["notes"]
        return {"ms": round((time.perf_counter() - began) * 1000, 1), "searched_files": found.pop("searched"),
                "of_files": found.pop("of"), **found}

    return await _answer(_run)


@mcp.tool()
async def file_index(rebuild: bool = False) -> CallToolResult:
    """The index behind `file_search`: each drive with its files and folders, and whether it is `ready`. The first time a drive is
    read whole, which can take minutes on a hard disk; what was found so far can be searched meanwhile. `rebuild` reads all
    again: only for an index that is wrong."""

    def _run():
        if rebuild:
            index().rebuild()
        return {"drives": index().status(), "kept_in": str(INDEX_DIR)}

    return await _answer(_run)


# ---- read and write

def _read(path: str, first: int, count: int, tail: int | None, room: int) -> dict[str, Any]:
    whole = _path(path)
    told: dict[str, Any] = {"path": whole}
    if os.path.isdir(whole):
        raise ValueError("This is a folder: list it with file_search, `path` and `recursive` false")
    size = os.path.getsize(whole)
    told["size"], told["changed"] = size, _when(os.path.getmtime(whole))
    with open(whole, "rb") as file:
        head = file.read(8192)
        wide = head.startswith((b"\xff\xfe", b"\xfe\xff"))
        if b"\0" in head and not wide:
            raise ValueError(f"This is not a text file ({size} bytes)")
        if tail is not None and not wide and size > 4 << 20:
            # The end of a large file, without the rest: read back until there are lines enough.
            block, at = b"", size
            while at > 0 and block.count(b"\n") <= tail and len(block) < 4 * room:
                step = min(1 << 18, at)
                at -= step
                file.seek(at)
                block = file.read(step) + block
            lines = block.splitlines()[-tail:] if tail else []
            text = "\n".join(line.decode("utf-8", "replace") for line in lines)
            told["last_lines"] = len(lines)
            return _cut(told, text[-room:], len(text) > room)
        file.seek(0)
        if wide or size <= 4 << 20:
            if size > EDIT_MOST:
                raise ValueError("This file is too large: find what you need with file_grep")
            text, told["encoding"] = _decode(file.read())
            lines = re.split(r"\r\n|\n|\r", text.lstrip("\ufeff"))
            if lines and not lines[-1]:
                lines.pop()
            told["lines"] = len(lines)
            if tail is not None:
                first, count = max(1, len(lines) - tail + 1), tail
            some = lines[first - 1:first - 1 + count]
        else:
            some, used = [], 0
            for number, line in enumerate(file, 1):         # never all of it in memory
                if number >= first:
                    some.append(line.rstrip(b"\r\n").decode("utf-8", "replace"))
                    used += len(line)
                if len(some) >= count or used > 2 * room:
                    break
    told["first_line"] = first
    text = "\n".join(some)
    if len(text) > room:
        text = text[:room]
        told["next_line"] = first + max(text.count("\n"), 0)
        return _cut(told, text, True)
    if first - 1 + len(some) < told.get("lines", 0) or ("lines" not in told and len(some) >= count):
        told["next_line"] = first + len(some)
    return _cut(told, text, False)


def _cut(told: dict[str, Any], text: str, cut: bool) -> dict[str, Any]:
    return {**told, **({"cut": True} if cut else {}), "text": text}


@mcp.tool()
async def file_read(
    paths: str | list[str], first_line: int = 1, lines: int = 2000, tail: int | None = None,
) -> CallToolResult:
    """Read text files: one path, or a list of up to 50 to read at once. `first_line` and `lines` pick a part, `tail` the last
    lines, at once in a log of any size too. `next_line` in the answer is where to go on when there is more. One that cannot be
    read has an `error`, and the others are read all the same."""

    def _run():
        given = [paths] if isinstance(paths, str) else list(paths)
        if not 1 <= len(given) <= 50:
            raise ValueError("Give 1 to 50 paths")
        if first_line < 1 or lines < 1 or (tail is not None and tail < 1):
            raise ValueError("first_line, lines and tail start at 1")
        room = max(4000, READ_MOST // len(given))
        if len(given) == 1:
            return _read(given[0], first_line, lines, tail, room)
        found = []
        for one in given:
            try:
                found.append(_read(one, first_line, lines, tail, room))
            except Exception as exc:
                found.append({"path": one, "error": f"{type(exc).__name__}: {exc}"})
        return {"files": found}

    return await _answer(_run)


@mcp.tool()
async def file_write(path: str, content: str, mode: str = "create") -> CallToolResult:
    """Write a text file (UTF-8), and the folders it needs. `mode`: create (an error if the file is there), overwrite, append.
    To change a part of a file, use `file_edit`."""

    def _run():
        whole, how = _path(path), mode.strip().lower()
        if how not in ("create", "overwrite", "append"):
            raise ValueError("mode is create, overwrite or append")
        with _change_lock:
            there = os.path.lexists(whole)
            if os.path.isdir(whole):
                raise ValueError("This is a folder")
            if there and how == "create":
                raise FileExistsError(f"{whole} is there already. Use mode overwrite or append, or file_edit")
            _may_change(f"{how.capitalize()} a file", whole)
            os.makedirs(os.path.dirname(whole), exist_ok=True)
            if how == "append" and there:
                with open(whole, "rb") as file:
                    head = file.read(2)
                kind = {b"\xff\xfe": "utf-16-le", b"\xfe\xff": "utf-16-be"}.get(head, "utf-8")
                with open(whole, "ab") as file:
                    file.write(content.encode(kind))
            else:
                _put(whole, content.encode("utf-8"))
        return {"path": whole, "size": os.path.getsize(whole), "was_there": there}

    return await _answer(_run)


@mcp.tool()
async def file_edit(path: str, edits: list[dict[str, Any]]) -> CallToolResult:
    """Change parts of a text file. `edits` is a list of {"old": text, "new": text}, done in order, all or none. `old` must be in the
    file exactly once, spaces included: give the lines around it when it is not, or add "all": true to change each one.
    The file's encoding and line ends stay as they are."""

    def _run():
        whole = _path(path)
        if not edits:
            raise ValueError("Give at least one edit")
        with _change_lock:
            if os.path.getsize(whole) > EDIT_MOST:
                raise ValueError("This file is too large to edit")
            before = Path(whole).read_bytes()
            text, encoding = _decode(before)
            # Lines may end in both ways: only what is put in follows the most of them.
            ends = "\r\n" if text.count("\r\n") * 2 > text.count("\n") else "\n"
            changed = 0
            for number, edit in enumerate(edits, 1):
                old, new = edit.get("old"), edit.get("new")
                if not isinstance(old, str) or not isinstance(new, str) or not old:
                    raise ValueError(f"Edit {number} needs `old`, not empty, and `new`")
                old, new = (part.replace("\r\n", "\n") for part in (old, new))
                pattern = re.compile(r"\r?\n".join(re.escape(line) for line in old.split("\n")))
                count = len(pattern.findall(text))
                if count == 0:
                    raise ValueError(f"Edit {number}: `old` is not in the file. Nothing was changed")
                if count > 1 and not edit.get("all"):
                    raise ValueError(f"Edit {number}: `old` is in the file {count} times. Nothing was changed")
                put = new.replace("\n", ends)
                text = pattern.sub(lambda _: put, text)
                changed += count
            after = text.encode(encoding)
            _may_change("Edit a file", whole)
            if Path(whole).read_bytes() != before:      # the user's answer to a question can take a while
                raise RuntimeError("The file was changed by something else meanwhile. Nothing was changed: read it again")
            if after != before:
                _put(whole, after)
        return {"path": whole, "changes": changed, "size": len(after)}

    return await _answer(_run)


# ---- copy, move, delete

def _to_bin(paths: list[str]) -> None:
    """To the Recycle Bin, or not at all: Windows would otherwise delete for good what does not fit or has no bin."""
    import pythoncom
    from win32com.server.policy import DesignatedWrapPolicy
    from win32com.shell import shell, shellcon

    class Sink(DesignatedWrapPolicy):
        _com_interfaces_ = [shell.IID_IFileOperationProgressSink]
        _public_methods_ = ["StartOperations", "FinishOperations", "PreRenameItem", "PostRenameItem", "PreMoveItem", "PostMoveItem",
                            "PreCopyItem", "PostCopyItem", "PreDeleteItem", "PostDeleteItem", "PreNewItem", "PostNewItem",
                            "UpdateProgress", "ResetTimer", "PauseTimer", "ResumeTimer"]

        def __init__(self):
            self._wrap_(self)
            self.no_bin = False

        def PreDeleteItem(self, flags, item):
            if not flags & 0x80:                # TSF_DELETE_RECYCLE_IF_POSSIBLE
                self.no_bin = True
                return -2147467260              # E_ABORT
            return 0

        def __getattr__(self, name):
            if name in self._public_methods_:
                return lambda *_: 0
            raise AttributeError(name)

    pythoncom.CoInitialize()
    try:
        sink = Sink()
        operation = pythoncom.CoCreateInstance(shell.CLSID_FileOperation, None, pythoncom.CLSCTX_ALL, shell.IID_IFileOperation)
        operation.SetOperationFlags(shellcon.FOF_ALLOWUNDO | shellcon.FOF_NOCONFIRMATION | shellcon.FOF_SILENT
                                    | shellcon.FOF_NOERRORUI | 0x00080000)      # FOFX_RECYCLEONDELETE
        for path in paths:
            operation.DeleteItem(shell.SHCreateItemFromParsingName(path, None, shell.IID_IShellItem), None)
        operation.Advise(pythoncom.WrapObject(sink, shell.IID_IFileOperationProgressSink))
        failed = None
        try:
            operation.PerformOperations()
        except pythoncom.com_error as exc:
            failed = exc
        left = [path for path in paths if os.path.lexists(path)]
        if left and sink.no_bin:
            raise RuntimeError(f"Not deleted, as it cannot go to the Recycle Bin: {', '.join(left[:5])}")
        if left:
            raise RuntimeError(f"Not deleted (in use, or no right to): {', '.join(left[:5])}" + (f" ({failed})" if failed else ""))
    finally:
        pythoncom.CoUninitialize()


@mcp.tool()
async def file_manage(action: str, paths: str | list[str], to: str | None = None, overwrite: bool = False) -> CallToolResult:
    """Copy, move, rename or delete files and folders, or make a folder. `paths`: one, or a list of up to 500. `action`:
    - copy, move: into the folder `to`, which is made if need be. With one path, `to` can also be its whole new path: it is taken
      as a folder if it is one, ends with `\\`, or there are several paths.
    - rename: `to` is the new name only.
    - delete: to the Recycle Bin, from where the user can take it back. What cannot go there is not deleted.
    - mkdir: makes the folders.
    What is there already is never written over, unless `overwrite`, which puts the old file in the Recycle Bin first. Folders are
    not merged. All is looked at before anything is done; `done` has what was."""

    def _run():
        act = action.strip().lower()
        if act not in ("copy", "move", "rename", "delete", "mkdir"):
            raise ValueError("action is copy, move, rename, delete or mkdir")
        given = [_path(p) for p in ([paths] if isinstance(paths, str) else paths)]
        if not 1 <= len(given) <= 500:
            raise ValueError("Give 1 to 500 paths")
        if len({os.path.normcase(p) for p in given}) != len(given):
            raise ValueError("The same path is given twice")
        with _change_lock:
            if act == "mkdir":
                _may_change("Make a folder", *given)
                for path in given:
                    os.makedirs(path, exist_ok=True)
                return {"action": act, "done": [{"path": p} for p in given]}
            for path in given:
                if not os.path.lexists(path):
                    raise FileNotFoundError(f"{path} is not there. Nothing was done")
                if os.path.dirname(path) == path:
                    raise ValueError(f"{path} is a whole drive. Nothing was done")
            if act == "delete":
                _may_change("Delete", *given)
                _to_bin(given)
                return {"action": act, "recycle_bin": True, "done": [{"path": p} for p in given]}
            pairs = _pairs(act, given, to)
            there = []
            for source, target in pairs:
                same = os.path.normcase(source) == os.path.normcase(target)
                if same and (act == "copy" or source == target):
                    raise ValueError(f"{source} is where it should go. Nothing was done")
                if not same and _within(os.path.realpath(target), os.path.realpath(source)) and os.path.isdir(source):
                    raise ValueError(f"{source} cannot go into itself. Nothing was done")
                if not same and os.path.lexists(target):
                    if not overwrite:
                        raise FileExistsError(f"{target} is there already. Nothing was done")
                    if os.path.isdir(target) or os.path.isdir(source):
                        raise FileExistsError(f"{target} is there already, and folders are not written over. Nothing was done")
                    if os.path.samefile(source, target):
                        raise ValueError(f"{source} and {target} are the same file. Nothing was done")
                    there.append(target)
            _may_change(act.capitalize(), *(p for pair in pairs for p in pair))
            if there:
                _to_bin(there)
            done = []
            for source, target in pairs:
                try:
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    if act == "copy" and os.path.isdir(source) and not os.path.islink(source):
                        shutil.copytree(source, target, symlinks=True)
                    elif act == "copy":
                        shutil.copy2(source, target)
                    else:
                        shutil.move(source, target)
                except Exception as exc:
                    said = f"{type(exc).__name__}: {exc}"
                    raise RuntimeError(f"{source}: {said}. Done before it: {len(done)} of {len(pairs)}, in the order given") from exc
                done.append({"path": source, "to": target})
        return {"action": act, "done": done}

    return await _answer(_run)


def _pairs(act: str, given: list[str], to: str | None) -> list[tuple[str, str]]:
    """Each path with where it goes."""
    if not to or not to.strip():
        raise ValueError(f"{act} needs `to`")
    if act == "rename":
        if len(given) != 1:
            raise ValueError("rename takes one path")
        if re.search(r'[\\/:*?"<>|]', to) or to in (".", ".."):
            raise ValueError("For rename, `to` is a name only. Use move for another folder")
        return [(given[0], os.path.join(os.path.dirname(given[0]), to))]
    target = _path(to)
    if len(given) > 1 or to.rstrip().endswith(("\\", "/")) or os.path.isdir(target):
        if os.path.isfile(target):
            raise ValueError(f"{target} is a file, not a folder. Nothing was done")
        pairs = [(path, os.path.join(target, os.path.basename(path))) for path in given]
        if len({os.path.normcase(t) for _, t in pairs}) != len(pairs):
            raise ValueError("Two of the paths have the same name. Nothing was done")
        return pairs
    return [(given[0], target)]
