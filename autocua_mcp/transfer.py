"""Files between this computer and the caller in parts, zip archives, checksums, and waiting for a new file in a folder."""

from __future__ import annotations

import atexit
import base64
import binascii
import fnmatch
import hashlib
import mimetypes
import os
import re
import secrets
import shutil
import threading
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anyio
from mcp.types import BlobResourceContents, CallToolResult, EmbeddedResource
from PIL import Image as PILImage

from .core import _json_text, _resize_image_to_jpeg_b64, _tool_err, _tool_ok, mcp
from .files import _answer, _bytes, _change_lock, _may_change, _part_of, _path, _patterns, _place, _when, _within

PART_MOST = 2 << 20             # bytes in one call: the server takes 4 MB, and base64 makes them a third more
HASH_MOST = 256 << 20           # up to this size file_download gives the checksum by itself
UPLOAD_KEPT = 3600.0            # seconds an upload may rest before what came of it is thrown away
WAIT_MOST = 50.0                # seconds, short of an MCP client's timeout
_UNFINISHED = (".crdownload", ".part", ".partial", ".tmp", ".download")


def _not_stopped() -> None:
    if os.name == "nt":
        from AutoCua.windows import safety

        safety.guard.not_stopped()


def _hash(path: str, how: str = "sha256") -> str:
    found = hashlib.new(how)
    with open(path, "rb") as file:
        while block := file.read(1 << 20):
            _not_stopped()
            found.update(block)
    return found.hexdigest()


def _version(path: str) -> str:
    told = os.stat(path)
    return f"{told.st_mtime_ns:x}-{told.st_size:x}"


# ---- to the caller

def _thumbnail(path: str, side: int) -> PILImage.Image:
    """The picture Explorer has for a file (PDF, AI, PSD, video): only where a program for it is installed that makes one."""
    import ctypes
    from ctypes import wintypes

    import pythoncom
    import pywintypes
    from win32com.shell import shell

    class Bitmap(ctypes.Structure):
        _fields_ = [("type", wintypes.LONG), ("width", wintypes.LONG), ("height", wintypes.LONG), ("line", wintypes.LONG),
                    ("planes", wintypes.WORD), ("bits", wintypes.WORD), ("data", ctypes.c_void_p)]

    gdi32, shell32, user32 = ctypes.WinDLL("gdi32"), ctypes.WinDLL("shell32"), ctypes.WinDLL("user32")
    pythoncom.CoInitialize()
    try:
        iid = (ctypes.c_byte * 16).from_buffer_copy(bytes(pywintypes.IID("{BCC18B79-BA16-442F-80C4-8A59C30C463B}")))
        factory = ctypes.c_void_p()
        shell32.SHCreateItemFromParsingName.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        code = shell32.SHCreateItemFromParsingName(path, None, ctypes.byref(iid), ctypes.byref(factory))
        if code or not factory:
            raise OSError(f"Windows gives no picture of this file ({code & 0xFFFFFFFF:#x})")
        table = ctypes.cast(ctypes.cast(factory, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
        handle = wintypes.HBITMAP()
        try:
            get = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wintypes.SIZE, ctypes.c_int, ctypes.POINTER(wintypes.HBITMAP))(table[3])
            code = get(factory, wintypes.SIZE(side, side), 0x09, ctypes.byref(handle))       # BIGGERSIZEOK, THUMBNAILONLY
        finally:
            ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table[2])(factory)
        if code or not handle:
            raise ValueError("There is no preview of this kind of file here. Get the file itself, without `preview`")
        try:
            told = Bitmap()
            gdi32.GetObjectW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p]
            gdi32.GetObjectW(handle, ctypes.sizeof(told), ctypes.byref(told))
            width, height = told.width, abs(told.height)
            header = (ctypes.c_uint32 * 10)(40, width, -height & 0xFFFFFFFF, 1 | 32 << 16)
            pixels = ctypes.create_string_buffer(width * height * 4)
            user32.GetDC.restype, user32.GetDC.argtypes = wintypes.HDC, [wintypes.HWND]
            user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
            gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p,
                                        wintypes.UINT]
            dc = user32.GetDC(None)
            try:
                gdi32.GetDIBits(dc, handle, 0, height, pixels, ctypes.byref(header), 0)
            finally:
                user32.ReleaseDC(None, dc)
        finally:
            gdi32.DeleteObject.argtypes = [wintypes.HANDLE]
            gdi32.DeleteObject(handle)
    finally:
        pythoncom.CoUninitialize()
    picture = PILImage.frombuffer("RGBA", (width, height), pixels.raw, "raw", "BGRA", 0, 1)
    if picture.getchannel("A").getextrema() == (0, 0):          # no see-through in it: the rest of each pixel is unused
        return picture.convert("RGB")
    return _on_white(picture)


def _on_white(picture: PILImage.Image) -> PILImage.Image:
    if picture.mode in ("RGB", "L", "CMYK"):
        return picture.convert("RGB")
    picture = picture.convert("RGBA")
    flat = PILImage.new("RGB", picture.size, "white")
    flat.paste(picture, mask=picture.getchannel("A"))
    return flat


def _preview(path: str, max_width: int) -> tuple[str, dict[str, Any]]:
    try:
        with PILImage.open(path) as picture:
            size, kind = list(picture.size), picture.format
            picture.draft("RGB", (max_width, max_width))        # a large JPEG is read at a smaller size at once
            picture = _on_white(picture)
    except (OSError, ValueError, PILImage.DecompressionBombError):          # no picture, or none that Pillow reads whole
        picture, size, kind = _thumbnail(path, min(max_width, 2048)), None, "thumbnail"
    encoded, width, height = _resize_image_to_jpeg_b64(picture, max_width=max_width)
    return encoded, {"preview": kind, **({"picture_size": size} if size else {}), "returned_size": [width, height]}


@mcp.tool()
async def file_download(
    path: str, offset: int = 0, length: str | int | None = None, version: str | None = None, preview: bool = False,
    max_width: int = 1600, form: str = "file",
) -> CallToolResult:
    """Get any file of this computer, byte for byte: a picture, PDF, font or archive. For text use `file_read`.
    `preview` gives a picture to look at instead (a JPEG at most `max_width` wide): of image files, and of PDF, AI, PSD or video
    files where this computer has previews for them. Use it when seeing is enough: it is far smaller than the file.
    Without it, a part of the file: `length` bytes ("500KB"; 2 MB at most and by itself) from `offset`. While `next_offset` is in the
    answer there is more: call again with it and with the `version` of the first answer, so that a file that changed meanwhile
    is noticed. `sha256` is that of the whole file.
    `form`: file (the part comes as an embedded resource), or text (base64 in `data`, for a client that shows no resources; 48 KB
    by itself, as it all goes through the conversation)."""

    def _run():
        whole, how = _path(path), form.strip().lower()
        if how not in ("file", "text"):
            raise ValueError("form is file or text")
        if os.path.isdir(whole):
            raise ValueError("This is a folder: zip it with file_archive first")
        kind = mimetypes.guess_type(whole)[0] or "application/octet-stream"
        now = _version(whole)
        if version is not None and version != now:
            raise RuntimeError("The file has changed since the first part. Begin again at offset 0")
        size = os.path.getsize(whole)
        told: dict[str, Any] = {"ok": True, "path": whole, "mime": kind, "size": size, "changed": _when(os.path.getmtime(whole))}
        if preview:
            picture, more = _preview(whole, max(64, min(max_width, 4096)))
            return _tool_ok({**told, **more}, picture)
        count = _bytes(length) if length is not None else 48 << 10 if how == "text" else PART_MOST
        if count < 1 or not 0 <= offset <= size:
            raise ValueError(f"offset is 0 to {size}, and length at least 1")
        count = min(count, PART_MOST)
        with open(whole, "rb") as file:
            file.seek(offset)
            part = file.read(count)
        if offset == 0 and size <= HASH_MOST:
            told["sha256"] = hashlib.sha256(part).hexdigest() if len(part) == size else _hash(whole)
        if _version(whole) != now:
            raise RuntimeError("The file is being changed. Try again when that has ended")
        told.update(version=now, offset=offset, length=len(part))
        if offset + len(part) < size:
            told["next_offset"] = offset + len(part)
        data = base64.b64encode(part).decode("ascii")
        if how == "text":
            return _tool_ok({**told, "data": data})
        address = Path(whole).as_uri() + (f"#bytes={offset}-{offset + len(part) - 1}" if len(part) < size else "")
        part_kind = kind if len(part) == size else "application/octet-stream"
        return CallToolResult(is_error=False, content=[_json_text(told), EmbeddedResource(
            type="resource", resource=BlobResourceContents(uri=address, mime_type=part_kind, blob=data))])

    try:
        return await anyio.to_thread.run_sync(_run)
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")


# ---- from the caller

@dataclass
class Upload:
    path: str
    part: str
    new: bool                   # nothing may be at its path
    size: int = 0
    digest: Any = field(default_factory=hashlib.sha256)
    touched: float = field(default_factory=time.monotonic)
    lock: threading.Lock = field(default_factory=threading.Lock)


_uploads: dict[str, Upload] = {}
_uploads_lock = threading.Lock()


def _forget(upload_id: str) -> None:
    with _uploads_lock:
        gone = _uploads.pop(upload_id, None)
    if gone is not None:
        try:
            os.remove(gone.part)
        except OSError:
            pass


def _forget_old(older_than: float = UPLOAD_KEPT) -> None:
    with _uploads_lock:
        old = [name for name, one in _uploads.items() if time.monotonic() - one.touched > older_than]
    for name in old:
        _forget(name)


atexit.register(_forget_old, -1.0)


@mcp.tool()
async def file_upload(
    data: str, path: str | None = None, upload_id: str | None = None, offset: int = 0, last: bool = True, mode: str = "create",
    sha256: str | None = None,
) -> CallToolResult:
    """Put any file on this computer, byte for byte, and make the folders it needs. For text use `file_write`.
    `data` is base64. A file of up to 2 MB goes in one call with `path`. A larger one goes in parts of at most 2 MB: the first call has
    `path` and `last` false, and gives an `upload_id`. The next ones have that, `offset` (the `next_offset` of the answer before) and
    their `data`; the last of them has `last` true. Until then nothing is at `path`; parts that are not carried on within an hour are
    thrown away.
    `mode`: create (an error if the file is there) or overwrite. `sha256` of the whole file, in the last call: with another one than
    what arrived, nothing is written."""

    def _run():
        try:
            raw = base64.b64decode(re.sub(r"\s+", "", data), validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError(f"data is not base64: {exc}. Nothing was written") from exc
        if len(raw) > PART_MOST:
            raise ValueError("A part has at most 2 MB. Nothing was written")
        _forget_old()
        name = upload_id
        if name is None:
            how = mode.strip().lower()
            if how not in ("create", "overwrite"):
                raise ValueError("mode is create or overwrite")
            if not path:
                raise ValueError("The first call needs `path`")
            if offset:
                raise ValueError("The first part begins at 0. For a later one give the upload_id")
            whole = _path(path)
            if os.path.isdir(whole):
                raise ValueError("This is a folder: give the file's name too")
            if how == "create" and os.path.lexists(whole):
                raise FileExistsError(f"{whole} is there already. Use mode overwrite")
            _may_change("Save a file", whole)
            os.makedirs(os.path.dirname(whole), exist_ok=True)
            real = os.path.realpath(whole)
            name, one = secrets.token_hex(6), Upload(real, _part_of(real), how == "create")
            with open(one.part, "xb"):
                pass
            with _uploads_lock:
                _uploads[name] = one
        else:
            with _uploads_lock:
                one = _uploads.get(name)
            if one is None:
                raise ValueError(f"No upload {name!r}: it has ended, or rested for over an hour. Begin again")
        try:
            with one.lock:
                if offset != one.size:
                    raise ValueError(f"This upload goes on at offset {one.size}, not {offset}. Nothing was added")
                with open(one.part, "ab") as file:
                    file.write(raw)
                    if last:
                        file.flush()
                        os.fsync(file.fileno())
                one.digest.update(raw)
                one.size, one.touched = one.size + len(raw), time.monotonic()
                if not last:
                    return {"upload_id": name, "path": one.path, "next_offset": one.size}
                found = one.digest.hexdigest()
                try:
                    if sha256 and sha256.strip().lower() != found:
                        raise ValueError(f"What arrived has the sha256 {found}, not {sha256}. Nothing was written: begin again")
                    with _change_lock:
                        _place(one.part, one.path, one.new)
                finally:
                    _forget(name)
                return {"path": one.path, "size": one.size, "sha256": found}
        except Exception:
            if upload_id is None:           # its caller never learns of it
                _forget(name)
            raise

    return await _answer(_run)


# ---- checksums and archives

@mcp.tool()
async def file_hash(paths: str | list[str], algorithm: str = "sha256") -> CallToolResult:
    """Checksums of files, to see whether two are the same or a copy is whole. One path or up to 100. `algorithm`: sha256, sha1 or md5."""

    def _run():
        how = algorithm.strip().lower().replace("-", "")
        if how not in ("sha256", "sha1", "md5"):
            raise ValueError("algorithm is sha256, sha1 or md5")
        given = [paths] if isinstance(paths, str) else list(paths)
        if not 1 <= len(given) <= 100:
            raise ValueError("Give 1 to 100 paths")
        found = []
        for one in given:
            try:
                whole = _path(one)
                if os.path.isdir(whole):
                    raise ValueError("This is a folder")
                found.append({"path": whole, "size": os.path.getsize(whole), how: _hash(whole, how)})
            except (OSError, ValueError) as exc:
                if len(given) == 1:
                    raise
                found.append({"path": one, "error": f"{type(exc).__name__}: {exc}"})
        return {"files": found}

    return await _answer(_run)


def _to_pack(sources: list[str], leave: str) -> list[tuple[str, str]]:
    """(path, name in the archive) of all in the sources. A link to another folder is not followed."""
    found = []
    for source in sources:
        base = os.path.basename(source)
        if not base:
            raise ValueError(f"{source} is a whole drive")
        if not os.path.isdir(source):
            found.append((source, base))
            continue
        for folder, below, names in os.walk(source):
            below[:] = [name for name in below if not os.path.isjunction(os.path.join(folder, name))
                        and not os.path.islink(os.path.join(folder, name))]
            inside = os.path.join(base, os.path.relpath(folder, source)) if folder != source else base
            found.append((folder, inside + "/"))
            found += [(os.path.join(folder, name), os.path.join(inside, name)) for name in names]
    return [(path, name) for path, name in found if os.path.normcase(path) != os.path.normcase(leave)]


_BAD_NAME = re.compile(r'[<>:"|?*\x00-\x1f]|[ .]$|^(con|prn|aux|nul|com\d|lpt\d)(\.|$)', re.I)


def _targets(archive: zipfile.ZipFile, folder: str) -> list[tuple[zipfile.ZipInfo, str]]:
    """Where each entry goes. An archive with a name that leads out of the folder is refused whole."""
    found, seen, real = [], set(), os.path.realpath(folder)
    for entry in archive.infolist():
        parts = [part for part in entry.filename.replace("\\", "/").split("/") if part not in ("", ".")]
        if not parts:
            continue
        if entry.filename.startswith(("/", "\\")) or ".." in parts or any(_BAD_NAME.search(part) for part in parts):
            raise ValueError(f"The archive has the name {entry.filename!r}, which is not safe here. Nothing was unpacked")
        target = os.path.join(folder, *parts)
        if not _within(os.path.realpath(target), real):
            raise ValueError(f"{entry.filename!r} would leave the folder through a link. Nothing was unpacked")
        if not entry.is_dir():
            if os.path.normcase(target) in seen:
                raise ValueError(f"The archive has {entry.filename!r} twice. Nothing was unpacked")
            seen.add(os.path.normcase(target))
            if os.path.lexists(target):
                raise FileExistsError(f"{target} is there already. Nothing was unpacked")
        found.append((entry, target))
    return found


@mcp.tool()
async def file_archive(action: str, paths: str | list[str], to: str | None = None) -> CallToolResult:
    """Zip archives. `action`:
    - zip: `paths` (files and folders, up to 500) into the new archive `to`
    - unzip: the archive `paths` into the folder `to`, by itself one beside it with its name. Nothing is ever written over, and an
      archive with names that lead out of the folder is refused.
    - list: what is in the archive `paths` (the first 500 names)
    Archives with a password cannot be opened."""

    def _run():
        act = action.strip().lower()
        if act not in ("zip", "unzip", "list"):
            raise ValueError("action is zip, unzip or list")
        given = [_path(p) for p in ([paths] if isinstance(paths, str) else paths)]
        if not 1 <= len(given) <= 500:
            raise ValueError("Give 1 to 500 paths")
        if act == "zip":
            return _zip(given, to)
        if len(given) != 1:
            raise ValueError(f"{act} takes one archive")
        with zipfile.ZipFile(given[0]) as archive:
            entries = archive.infolist()
            size = sum(entry.file_size for entry in entries)
            if act == "list":
                return {"path": given[0], "count": len(entries), "unpacked_size": size, "entries": [
                    {"name": e.filename, **({} if e.is_dir() else {"size": e.file_size})} for e in entries[:500]]}
            folder = _path(to) if to else os.path.splitext(given[0])[0]
            if os.path.isfile(folder):
                raise ValueError(f"{folder} is a file: give the folder in `to`. Nothing was unpacked")
            if any(entry.flag_bits & 1 for entry in entries):
                raise ValueError("The archive has a password. Nothing was unpacked")
            plan = _targets(archive, folder)
            there = folder
            while not os.path.isdir(there):
                there = os.path.dirname(there)
            if size > shutil.disk_usage(there).free - (1 << 30):
                raise ValueError(f"It would take {size} bytes, more than there is room for. Nothing was unpacked")
            _may_change("Unpack an archive into", folder)
            done = 0
            try:
                os.makedirs(folder, exist_ok=True)
                for entry, target in plan:
                    _not_stopped()
                    if entry.is_dir():
                        os.makedirs(target, exist_ok=True)
                        continue
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    with archive.open(entry) as source, open(target, "xb") as out:
                        shutil.copyfileobj(source, out, 1 << 20)
                    try:
                        when = time.mktime((*entry.date_time, 0, 0, -1))
                        os.utime(target, (when, when))
                    except (ValueError, OverflowError, OSError):
                        pass
                    done += 1
            except Exception as exc:
                raise RuntimeError(f"{type(exc).__name__}: {exc}. Unpacked before it: {done} files, in {folder}") from exc
        return {"path": given[0], "to": folder, "files": done, "size": size}

    return await _answer(_run)


def _zip(given: list[str], to: str | None) -> dict[str, Any]:
    if not to:
        raise ValueError("zip needs `to`, the archive's whole path")
    target = _path(to)
    if os.path.lexists(target):
        raise FileExistsError(f"{target} is there already. Nothing was done")
    for source in given:
        if not os.path.lexists(source):
            raise FileNotFoundError(f"{source} is not there. Nothing was done")
    if len({os.path.normcase(os.path.basename(source)) for source in given}) != len(given):
        raise ValueError("Two of the paths have the same name. Nothing was done")
    _may_change("Make an archive", target)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    part = _part_of(target)
    try:
        entries, files, size = _to_pack(given, part), 0, 0
        with zipfile.ZipFile(part, "x", zipfile.ZIP_DEFLATED, strict_timestamps=False) as archive:
            for path, name in entries:
                _not_stopped()
                archive.write(path, name)
                if not name.endswith("/"):
                    files, size = files + 1, size + os.path.getsize(path)
        with _change_lock:
            _place(part, target, new=True)
    finally:
        if os.path.exists(part):
            os.remove(part)
    return {"path": target, "files": files, "size": os.path.getsize(target), "unpacked_size": size}


# ---- waiting for files

class Watch:
    """What was in a folder at the last look, so that each new look tells what came since. Nothing runs between two looks."""

    MOST = 20_000
    SETTLED = 1.0               # seconds a file must stay as it is before it is told of: it is being written until then

    def __init__(self, folder: str, names: list[str], below: bool, kinds: set[str]):
        self.folder, self.names, self.below, self.kinds = folder, [n.lower() for n in names], below, kinds
        self.known = self._look()
        self.coming: dict[str, tuple[Any, float]] = {}
        self.used, self.lock = time.monotonic(), threading.Lock()

    def _wanted(self, name: str) -> bool:
        name = name.lower()
        if self.names:
            return any(fnmatch.fnmatchcase(name, pattern) for pattern in self.names)
        return not name.endswith(_UNFINISHED) and not name.startswith("~$")

    def _look(self) -> dict[str, Any]:
        """{path: (size, changed)}, None for a folder."""
        found: dict[str, Any] = {}
        waiting = [self.folder]
        while waiting:
            folder = waiting.pop()
            try:
                with os.scandir(folder) as entries:
                    for entry in entries:
                        inside = entry.is_dir(follow_symlinks=False) and not entry.is_junction()
                        if inside and self.below:
                            waiting.append(entry.path)
                        if self._wanted(entry.name):
                            told = None if inside else entry.stat(follow_symlinks=False)
                            found[entry.path] = told and (told.st_size, told.st_mtime_ns)
                        if len(found) + len(waiting) > self.MOST:
                            raise ValueError(f"There is too much in {self.folder} to watch: name a folder further in, or `names`")
            except OSError:
                if folder == self.folder:
                    raise
        return found

    def news(self) -> list[dict[str, Any]]:
        now, at, told = self._look(), time.monotonic(), []
        for path in [path for path in self.known if path not in now]:
            del self.known[path]
            if "gone" in self.kinds:
                told.append({"event": "gone", "path": path})
        self.coming = {path: seen for path, seen in self.coming.items() if path in now}
        for path, was in now.items():
            if path in self.known and self.known[path] == was:
                continue
            sign = was
            if was is not None:
                try:            # a folder's list can be behind for a file that is open
                    real = os.stat(path)
                    sign = (real.st_size, real.st_mtime_ns)
                except OSError:
                    continue
                before = self.coming.get(path)
                if before is None or before[0] != sign:
                    self.coming[path] = (sign, at)
                    if time.time() - real.st_mtime < self.SETTLED * 2 or before is not None:
                        continue
                elif at - before[1] < self.SETTLED:
                    continue
                if not _written(path):
                    continue
            self.coming.pop(path, None)
            kind = "changed" if path in self.known else "new"
            self.known[path] = was
            if kind in self.kinds:
                told.append({"event": kind, "path": path, **({"folder": True} if was is None else
                                                             {"size": sign[0], "changed": _when(sign[1] / 1e9)})})
        return told


def _written(path: str) -> bool:
    """Whether no program has the file open to write in it."""
    if os.name != "nt":
        return True
    import pywintypes
    import win32file

    try:
        win32file.CreateFile(path, win32file.GENERIC_READ, win32file.FILE_SHARE_READ | win32file.FILE_SHARE_DELETE, None,
                             win32file.OPEN_EXISTING, 0, None).Close()
    except pywintypes.error as exc:
        return exc.winerror != 32           # one that may not be read at all is told of
    return True


_watches: dict[str, Watch] = {}
_watches_lock = threading.Lock()


@mcp.tool()
async def file_watch(
    path: str | None = None, watch_id: str | None = None, names: str | None = None, events: str = "new", recursive: bool = False,
    wait_seconds: float = 30.0, stop: bool = False,
) -> CallToolResult:
    """Wait for new files in a folder: a download, an export, a scan. The first call has `path` and gives a `watch_id`. It waits up to
    `wait_seconds` (50 at most, 0 only begins) and answers as soon as something came. Call again with the `watch_id` to go on:
    what came between two calls is told too, so begin before you start the export. `stop` ends it; one that is not used for a day ends too.
    A file is told of when it is whole: no longer growing, and closed by the program that writes it. Unfinished downloads are left out.
    `names`: only like "*.pdf" or "png,jpg". `events`: new, changed, gone, or several ("new,changed"). `recursive`: folders below too."""

    def _run():
        nonlocal watch_id
        with _watches_lock:
            for name in [name for name, one in _watches.items() if time.monotonic() - one.used > 86400]:
                del _watches[name]
            watch = _watches.get(watch_id) if watch_id else None
            if stop:
                if watch is None:
                    raise ValueError("No such watch: give its watch_id")
                del _watches[watch_id]
                return {"watch_id": watch_id, "stopped": True}
        if watch_id and watch is None:
            raise ValueError(f"No watch {watch_id!r}: it has ended. Begin again with `path`")
        if watch is None:
            if not path:
                raise ValueError("Give `path`, or the `watch_id` of a watch")
            whole, kinds = _path(path), {kind for kind in re.split(r"[,;\s]+", events.lower()) if kind}
            if not os.path.isdir(whole):
                raise ValueError(f"{whole} is not a folder")
            if not kinds or kinds - {"new", "changed", "gone"}:
                raise ValueError("events is new, changed, gone, or several of them")
            watch = Watch(whole, _patterns(names), recursive, kinds)
            with _watches_lock:
                if len(_watches) >= 50:
                    raise RuntimeError("50 folders are watched already: stop one")
                watch_id = secrets.token_hex(4)
                _watches[watch_id] = watch
        end = time.monotonic() + max(0.0, min(wait_seconds, WAIT_MOST))
        with watch.lock:
            while True:
                _not_stopped()
                began = watch.used = time.monotonic()
                found = watch.news()
                if found or time.monotonic() >= end:
                    break
                pause = max(0.3, 4 * (time.monotonic() - began))
                time.sleep(max(0.0, min(pause, end - time.monotonic())))
        return {"watch_id": watch_id, "path": watch.folder, "count": len(found), "events": found[:500],
                **({"being_written": sorted(watch.coming)[:20]} if watch.coming else {})}

    return await _answer(_run)
