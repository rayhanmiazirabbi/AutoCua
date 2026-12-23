"""Programs on the user's own desktop: start one or open a file in it, see what runs, and end what was started here."""

from __future__ import annotations

import ctypes
import ntpath
import os
import re
import shutil
import subprocess
import threading
import time
from ctypes import wintypes
from typing import Any

import anyio
from mcp.types import CallToolResult

from . import jobs
from .core import STATE, _com_initialized, _tool_err, _tool_ok, mcp
from .files import _answer, _path, _when

_SHOW = {"normal": 1, "maximized": 3, "background": 4, "minimized": 7}      # 4 and 7 leave the window in front in front
_ITSELF = {".exe", ".com", ".scr", ".pif", ".bat", ".cmd"}
_started: dict[int, float] = {}         # process number: when it was made, so that a later one with that number is not meant
_started_lock = threading.Lock()


def _registered(name: str) -> str | None:
    """A program as Windows' Run box finds it: on the PATH, or by its name in the registry (chrome, winword)."""
    import winreg

    whole = ntpath.splitext(name)[1].lower() in _ITSELF
    for ending in ("",) if whole else (".exe", ".com", ".bat", ".cmd"):     # a file without an ending is no program here
        found = shutil.which(name + ending)
        if found:
            return os.path.abspath(found)
    key = name if whole else name + ".exe"
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            path = winreg.QueryValue(root, rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{key}")
            if path:
                return os.path.expandvars(path.strip('" '))
        except OSError:
            continue
    return None


def _opens(kind: str, verb: str | None = None) -> str:
    """The program that opens files of a kind (".pdf") or addresses ("http"). "" when Windows names none (a Store app)."""
    query = ctypes.WinDLL("shlwapi").AssocQueryStringW
    query.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.POINTER(wintypes.DWORD)]
    name, size = ctypes.create_unicode_buffer(2048), wintypes.DWORD(2048)
    return name.value if query(0, 2, kind, verb, name, ctypes.byref(size)) in (0, 1) else ""        # ASSOCSTR_EXECUTABLE


def _shortcut(path: str) -> tuple[str, str]:
    """Where a .lnk goes, and with what arguments. "" for one that goes to no file (a Store app)."""
    import pythoncom
    from win32com.shell import shell

    link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink)
    link.QueryInterface(pythoncom.IID_IPersistFile).Load(path)
    return os.path.expandvars(link.GetPath(0)[0]), link.GetArguments()


def _ask_rules(target: str, args: str) -> None:
    """The user's rules, by the program that will run. One that runs commands counts as the shell too."""
    from AutoCua.windows import safety

    if os.path.isdir(target):
        safety.guard.check_app(os.path.join(os.environ["SystemRoot"], "explorer.exe"), f"Open the folder {target}")
        return
    if target.lower().endswith(".lnk"):
        to, more = _shortcut(target)
        if to.lower().endswith(".lnk"):
            raise ValueError("This shortcut goes to another shortcut: name what it is for")
        if not to:
            safety.guard.check_app("", f"Open {target}")
            return
        target, args = to, f"{more} {args}".strip()
        if os.path.isdir(target):
            return _ask_rules(target, args)
    kind = ntpath.splitext(target)[1].lower()
    program = target if kind in _ITSELF else _opens(kind)
    if not program:
        safety.guard.check_app("", f"Open {target}")
        return
    line = f'"{target}" {args}' if program == target else f'"{program}" "{target}" {args}'
    safety.check_command(line.strip(), "Start a program" if program == target else f"Open {target}")


def _tree(pid: int) -> set[int]:
    import psutil

    try:
        return {pid, *(child.pid for child in psutil.Process(pid).children(recursive=True))}
    except psutil.Error:
        return {pid}


@mcp.tool()
async def desktop_launch(
    target: str, args: str | list[str] | None = None, cwd: str | None = None, window: str = "normal", wait_seconds: float = 5.0,
) -> CallToolResult:
    """Start a program on the user's own desktop, or open a file, folder or web page with the program that is set for it. `target`: a
    whole path, a program's name ("notepad", "chrome"), or an http(s) address.
    `window`: normal (it comes to the front), background (it opens, and the user's window stays in front), minimized, maximized.
    The user may be working: see `user_presence` first, and use minimized or background when they are. To work without them seeing any
    of it, use `agent_screen_launch`. Some programs open as they like; one that should be minimized and is not is minimized after.
    `windows` in the answer has the windows that came within `wait_seconds` (30 at most). `pid` is missing when a program that ran
    already took it over: that one is the user's, and `process_stop` leaves it alone."""

    def _run():
        import psutil
        import win32process
        from win32com.shell import shell

        from AutoCua.windows import safety
        from AutoCua.windows.engine import windowing

        how = window.strip().lower()
        if how not in _SHOW:
            raise ValueError("window is normal, background, minimized or maximized")
        given = target.strip().strip('"')
        line = subprocess.list2cmdline([str(a) for a in args]) if isinstance(args, list) else (args or "").strip()
        folder = _path(cwd) if cwd else None
        if folder and not os.path.isdir(folder):
            raise ValueError(f"{folder} is not a folder")
        with _com_initialized():
            if re.match(r"https?://[^\s]+$", given, re.I):
                if line:
                    raise ValueError("A web page takes no args")
                safety.check("browser", f"Open {given[:200]}")
                safety.guard.check_app(_opens("http"), "Open a web page")
            elif re.match(r"[a-z][a-z0-9+.-]+:", given, re.I):
                raise ValueError("Only http and https addresses can be opened")
            else:
                if os.path.isabs(os.path.expandvars(given)):
                    given = _path(given)
                    if not os.path.exists(given):
                        raise FileNotFoundError(f"{given} is not there")
                else:
                    found = None if re.search(r"[\\/]", given) else _registered(given)
                    if not found:
                        raise FileNotFoundError(f"No program {given!r} is known here: give its whole path (file_search finds it)")
                    given = found
                _ask_rules(given, line)
            before, began = set(windowing.shown()), time.time()
            # NOCLOSEPROCESS, NOASYNC, FLAG_NO_UI: an error comes back here, not as a window of Windows'
            more = {"lpParameters": line, "lpDirectory": folder or (os.path.dirname(given) if os.path.isfile(given) else "")}
            done = shell.ShellExecuteEx(fMask=0x40 | 0x100 | 0x400, lpFile=given, nShow=_SHOW[how],
                                        **{name: value for name, value in more.items() if value})
        pid = None
        if done.get("hProcess"):
            pid = win32process.GetProcessId(done["hProcess"])
            try:
                made = psutil.Process(pid).create_time()
                if made >= began - 2:
                    with _started_lock:
                        _started[pid] = made
            except psutil.Error:
                pass                        # it has ended already
        end, came = time.monotonic() + max(0.0, min(wait_seconds, 30.0)), []
        exe = ntpath.basename(given if ntpath.splitext(given)[1].lower() in _ITSELF else "").lower()
        while True:
            fresh = [hwnd for hwnd in windowing.shown() if hwnd not in before]
            its = _tree(pid) if pid else set()
            told = []
            for hwnd in fresh:
                try:
                    told.append(windowing.describe(hwnd))
                except Exception:           # it closed just now
                    continue
            came = [one for one in told if one["pid"] in its or (exe and one["program"].lower() == exe)] or ([] if pid else told)
            if came or time.monotonic() >= end:
                break
            time.sleep(0.1)
        if how == "minimized":
            for one in came:
                if one["state"] != "minimized":
                    try:
                        one.update(windowing.show(one["hwnd"], "minimize").get("window", {}))
                    except Exception as exc:
                        one["not_minimized"] = str(exc)
        running = bool(pid and psutil.pid_exists(pid))
        return {"target": given, **({"pid": pid, "running": running} if pid else {}), "windows": came}

    return await _answer(_run)


# ---- processes

def _is_ours(process: Any) -> bool:
    """Whether it was started by desktop_launch or a shell job, or by something that was."""
    import psutil

    if jobs.owns(process.pid):
        return True
    try:
        for one in (process, *process.parents()):
            if abs(_started.get(one.pid, -1.0) - one.create_time()) < 0.01:
                return True
    except psutil.Error:
        pass
    return False


@mcp.tool()
async def process_list(
    name: str | None = None, started_here: bool = False, sort: str = "memory", limit: int = 40,
) -> CallToolResult:
    """The programs that run: pid, name, path, memory, when each started, the titles of its windows, and `started_here` for those from
    `desktop_launch` or a shell job, which `process_stop` can end. `name`: a part of the name or a window's title. `started_here`: only
    those. `sort`: memory, cpu (measured for half a second), newest or name."""

    def _run():
        import psutil
        import win32gui
        import win32process

        how = sort.strip().lower()
        if how not in ("memory", "cpu", "newest", "name"):
            raise ValueError("sort is memory, cpu, newest or name")
        titles: dict[int, list[str]] = {}

        def each(hwnd, _):
            title = win32gui.GetWindowText(hwnd)
            if title and win32gui.IsWindowVisible(hwnd):
                titles.setdefault(win32process.GetWindowThreadProcessId(hwnd)[1], []).append(title[:120])
            return True

        win32gui.EnumWindows(each, None)
        found, handles = [], {}
        for process in psutil.process_iter(["pid", "name", "exe", "memory_info", "create_time"]):
            told = process.info
            if process.pid in (0, 4):
                continue
            own = titles.get(process.pid, [])
            if name and name.strip().lower() not in "\n".join([told["name"] or "", *own]).lower():
                continue
            handles[process.pid] = process
            found.append({"pid": process.pid, "name": told["name"], "path": told["exe"] or None, "began": told["create_time"] or 0,
                          "memory_mb": round(told["memory_info"].rss / 1048576, 1) if told["memory_info"] else None, "windows": own[:5]})
        if started_here:
            found = [one for one in found if _is_ours(handles[one["pid"]])]
        if how == "cpu":
            for turn in range(2):
                for one in found:
                    try:
                        one["cpu_percent"] = round(handles[one["pid"]].cpu_percent() / (psutil.cpu_count() or 1), 1)
                    except psutil.Error:
                        one["cpu_percent"] = 0.0
                if turn == 0:
                    time.sleep(0.5)
        found.sort(key={"memory": lambda one: -(one["memory_mb"] or 0), "cpu": lambda one: -one.get("cpu_percent", 0),
                        "newest": lambda one: -one["began"], "name": lambda one: (one["name"] or "").lower()}[how])
        shown = found[:max(1, min(limit, 500))]
        for one in shown:
            if started_here or _is_ours(handles[one["pid"]]):
                one["started_here"] = True
            one["began"] = _when(one["began"]) if one["began"] else None
        return {"total": len(found), "shown": len(shown),
                "processes": [{key: value for key, value in one.items() if value not in (None, [])} for one in shown]}

    return await _answer(_run)


@mcp.tool()
async def process_stop(pid: int, force: bool = False, wait_seconds: float = 5.0) -> CallToolResult:
    """End a program that `desktop_launch` or a shell job started. Any other is refused: it is the user's.
    Its windows are asked to close, as their X does. When it asks something ("Save changes?") it goes on running, and `dialog` has the
    words: nothing is answered. One without windows is ended at once, with what it started. `force` ends it whatever is open in it, and what is not
    saved is lost: only when the user said so."""

    def _run():
        import psutil

        from AutoCua.windows import safety
        from AutoCua.windows.engine import windowing

        try:
            process = psutil.Process(pid)
            name = process.name()
        except psutil.NoSuchProcess:
            return {"pid": pid, "ended": True, "observed": "it was not running"}
        if not _is_ours(process):
            raise safety.Refused("blocked", f"{name} ({pid}) was not started with these tools. Nothing was done: ask the user, or close its "
                                            "window with desktop_window.")
        try:
            path = process.exe()
        except psutil.Error:
            path = ""
        safety.guard.check_app(path, "End a program")
        wait = max(0.2, min(wait_seconds, 30.0))
        try:
            all_of_it = [process, *process.children(recursive=True)]
        except psutil.Error:
            all_of_it = [process]
        numbers = {one.pid for one in all_of_it}
        if not force:
            import win32process

            asked = False
            for hwnd in windowing.shown():
                if win32process.GetWindowThreadProcessId(hwnd)[1] not in numbers:
                    continue
                asked = True
                said = STATE.on_desktop(lambda hwnd=hwnd: windowing.close(hwnd, wait))
                if said["verification"] != "verified":
                    return {"pid": pid, "name": name, "ended": False, **said}
            if asked:                       # it saves its settings and goes by itself
                psutil.wait_procs(all_of_it, timeout=wait)
        left = [one for one in all_of_it if one.is_running()]
        for one in left:
            try:
                one.kill()
            except psutil.NoSuchProcess:
                pass
        _, alive = psutil.wait_procs(left, timeout=wait)
        if alive:
            raise RuntimeError(f"Still running: {', '.join(str(one.pid) for one in alive)}")
        return {"pid": pid, "name": name, "ended": True, "processes": len(all_of_it)}

    try:
        return _tool_ok({"ok": True, **await anyio.to_thread.run_sync(_run)})
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")
