"""Printers, what waits at them, and sending a file to one."""

from __future__ import annotations

import os
import threading
import time
from typing import Any

from mcp.types import CallToolResult

from .apps import _opens
from .core import _com_initialized, mcp
from .files import _answer, _path

_PICTURES = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp", ".gif"}
_STATES = {0x1: "paused", 0x2: "error", 0x8: "paper jam", 0x10: "out of paper", 0x40: "paper problem", 0x80: "offline", 0x400: "printing",
           0x20000: "toner low", 0x40000: "no toner", 0x100000: "needs the user", 0x400000: "door open"}
_JOB_STATES = {0x1: "paused", 0x2: "error", 0x4: "deleting", 0x8: "spooling", 0x10: "printing", 0x20: "offline", 0x40: "out of paper",
               0x80: "printed", 0x200: "blocked", 0x400: "needs the user"}
_ours: set[tuple[str, int]] = set()         # (printer, job) that print_file sent
_lock = threading.Lock()


def _words(states: dict[int, str], bits: int) -> list[str]:
    return [word for bit, word in states.items() if bits & bit]


def _jobs(printer: str) -> list[dict[str, Any]]:
    import win32print

    handle = win32print.OpenPrinter(printer)
    try:
        return list(win32print.EnumJobs(handle, 0, 100, 1))
    finally:
        win32print.ClosePrinter(handle)


def _named(printer: str | None) -> str:
    """The printer that is meant, never a guess between several."""
    import win32print

    names = [one[2] for one in win32print.EnumPrinters(win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS)]
    if not printer:
        return win32print.GetDefaultPrinter()
    want = printer.strip().lower()
    found = [n for n in names if n.lower() == want] or [n for n in names if want in n.lower()]
    if len(found) != 1:
        raise ValueError(f"{len(found) or 'No'} printers have {printer!r} in their name. There are: {', '.join(names)}")
    return found[0]


@mcp.tool()
async def print_status(printer: str | None = None, cancel_job: int | None = None) -> CallToolResult:
    """The printers with their state and what waits at each, or only those of one `printer` (its name or a part of it). `cancel_job` takes a
    job of `print_file` off its `printer` again; those of the user are left alone."""

    def _run():
        import win32print

        if cancel_job is not None:
            if not printer:
                raise ValueError("Name the printer too")
            name = _named(printer)
            if (name, cancel_job) not in _ours:
                raise ValueError(f"Job {cancel_job} was not sent with print_file. Nothing was done")
            handle = win32print.OpenPrinter(name)
            try:
                win32print.SetJob(handle, cancel_job, 0, None, win32print.JOB_CONTROL_DELETE)
            finally:
                win32print.ClosePrinter(handle)
            return {"printer": name, "cancelled": cancel_job}
        names = [_named(printer)] if printer else [one[2] for one in win32print.EnumPrinters(
            win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS)]
        try:
            usual = win32print.GetDefaultPrinter()
        except Exception:
            usual = None
        found = []
        for name in names:
            told: dict[str, Any] = {"name": name, **({"default": True} if name == usual else {})}
            try:
                handle = win32print.OpenPrinter(name)
                try:
                    info = win32print.GetPrinter(handle, 2)
                finally:
                    win32print.ClosePrinter(handle)
                state = _words(_STATES, info["Status"]) + (["offline"] if info["Attributes"] & 0x400 else [])
                told.update(state=sorted(set(state)) or ["ready"], jobs=[
                    {"job": j["JobId"], "document": j["pDocument"], "state": _words(_JOB_STATES, j["Status"]) or ["waiting"],
                     "pages": j["TotalPages"], **({"sent_here": True} if (name, j["JobId"]) in _ours else {})} for j in _jobs(name)])
            except Exception as exc:
                told["error"] = str(exc)
            found.append(told)
        return {"count": len(found), "printers": found}

    return await _answer(_run)


def _print_picture(path: str, printer: str, copies: int, output: str | None = None) -> int:
    """One picture on one page, as large as the page takes it, turned if that fits better. `output`: a file, for a printer that makes one."""
    import win32ui
    from PIL import Image, ImageOps, ImageWin

    from .transfer import _on_white

    with Image.open(path) as picture:
        picture = _on_white(ImageOps.exif_transpose(picture))
    dc = win32ui.CreateDC()
    dc.CreatePrinterDC(printer)
    try:
        wide, high = dc.GetDeviceCaps(8), dc.GetDeviceCaps(10)          # HORZRES, VERTRES: what can be printed on
        if (picture.width > picture.height) != (wide > high):
            picture = picture.rotate(90, expand=True)
        # The dots of a printer need not be square.
        across, down = dc.GetDeviceCaps(88), dc.GetDeviceCaps(90)
        scale = min(wide / across / picture.width, high / down / picture.height)
        width, height = round(picture.width * scale * across), round(picture.height * scale * down)
        left, top = (wide - width) // 2, (high - height) // 2
        dib = ImageWin.Dib(picture)
        number = dc.StartDoc(os.path.basename(path), output) if output else dc.StartDoc(os.path.basename(path))
        try:
            for _ in range(copies):
                dc.StartPage()
                dib.draw(dc.GetHandleOutput(), (left, top, left + width, top + height))
                dc.EndPage()
        except BaseException:
            dc.AbortDoc()
            raise
        dc.EndDoc()
        return number or 0
    finally:
        dc.DeleteDC()


@mcp.tool()
async def print_file(path: str, printer: str | None = None, copies: int = 1) -> CallToolResult:
    """Print a file on paper. Ask the user first, unless they told you to print it. `printer`: its name or a part of it, by itself the usual
    one; `print_status` has them. A picture is fitted to one page. Other files (PDF, Word) are printed by the program that is set for them, with
    its settings: one that cannot is an error, and it may open its window. `jobs` has what came to the printer within some seconds, empty when
    nothing was seen yet: look at `print_status` before you print it again."""

    def _run():
        from win32com.shell import shell

        from AutoCua.windows import safety

        whole = _path(path)
        if not os.path.isfile(whole):
            raise FileNotFoundError(f"{whole} is not a file")
        if not 1 <= copies <= 20:
            raise ValueError("copies is 1 to 20")
        name = _named(printer)
        if name.lower() in ("microsoft print to pdf", "microsoft xps document writer"):
            raise ValueError(f"{name} asks for a file name in a window. Name a real printer; it is only the usual one when none is given")
        kind = os.path.splitext(whole)[1].lower()
        program = None if kind in _PICTURES else _opens(kind, "printto")
        if program == "":
            raise ValueError(f"No program here prints {kind or 'such'} files by itself. Open it with desktop_launch and print it there")
        if program:
            safety.check_command(f'"{program}" "{whole}"', f"Print {whole}")
        safety.check("print", f"Print {copies} x {whole} on {name}")
        with _lock:
            before = {job["JobId"] for job in _jobs(name)}
            if program is None:
                number = _print_picture(whole, name, copies)
                found = {number} if number > 0 else set()
            else:
                with _com_initialized():
                    for _ in range(copies):
                        shell.ShellExecuteEx(fMask=0x100 | 0x400, lpVerb="printto", lpFile=whole, lpParameters=f'"{name}"',
                                             lpDirectory=os.path.dirname(whole), nShow=7)
                found, end = set(), time.monotonic() + 15
                base = os.path.basename(whole).lower()
                while len(found) < copies and time.monotonic() < end:
                    found |= {job["JobId"] for job in _jobs(name) if job["JobId"] not in before
                              and os.path.splitext(base)[0] in (job["pDocument"] or "").lower()}
                    time.sleep(0.1)
            _ours.update((name, number) for number in found)
        return {"path": whole, "printer": name, "copies": copies, "jobs": sorted(found)}

    return await _answer(_run)
