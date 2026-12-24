"""Asked before each action: is everything stopped, and may this be done in this program?"""
import ctypes
import functools
import ntpath
import re
import shutil
import threading
import time
from ctypes import wintypes

from . import approval, log, rules, state

STOPPED = ("The user has stopped AutoCua. Nothing was done, and nothing will be until they resume it at its icon by the "
           "clock. Do not try another way: tell them, and wait.")
CONTROL = "AutoCuaControl"  # a property of the desktop app's window (autocua_desktop), which no agent may use
UAC_WAIT = 45.0             # seconds the user gets to answer Windows' prompt, short of an MCP client's timeout
_SHELLS = {"cmd.exe", "powershell.exe", "pwsh.exe", "wt.exe", "wsl.exe", "bash.exe", "wscript.exe", "cscript.exe", "mshta.exe",
           "rundll32.exe", "regsvr32.exe", "msiexec.exe", "conhost.exe", "forfiles.exe", "python.exe", "pythonw.exe", "py.exe",
           "node.exe"}

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_ENUM = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
for _dll, _name, _gives, _takes in (
        (_user32, "WindowFromPoint", wintypes.HWND, (wintypes.POINT,)),
        (_user32, "GetAncestor", wintypes.HWND, (wintypes.HWND, wintypes.UINT)),
        (_user32, "GetForegroundWindow", wintypes.HWND, ()),
        (_user32, "GetPropW", wintypes.HANDLE, (wintypes.HWND, wintypes.LPCWSTR)),
        (_user32, "GetClassNameW", ctypes.c_int, (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)),
        (_user32, "GetWindowThreadProcessId", wintypes.DWORD, (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))),
        (_user32, "EnumChildWindows", wintypes.BOOL, (wintypes.HWND, _ENUM, wintypes.LPARAM)),
        (_user32, "OpenInputDesktop", wintypes.HANDLE, (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)),
        (_user32, "CloseDesktop", wintypes.BOOL, (wintypes.HANDLE,)),
        (_kernel32, "OpenProcess", wintypes.HANDLE, (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)),
        (_kernel32, "CloseHandle", wintypes.BOOL, (wintypes.HANDLE,)),
        (_kernel32, "QueryFullProcessImageNameW", wintypes.BOOL,
         (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))),
):
    _function = getattr(_dll, _name)
    _function.restype, _function.argtypes = _gives, list(_takes)

_inside = threading.local()     # an action that is made of others is asked about once


class Refused(RuntimeError):
    """`why`: "stopped", "blocked", "denied" (the user said no, or nothing) or "uac"."""

    def __init__(self, why, message):
        super().__init__(message)
        self.why = why
        log.note(status="refused")        # in the row of the tool call it ends, if there is one

    def result(self, action):
        return {"status": "stopped" if self.why == "stopped" else "error", "action": action, "refused": self.why, "message": str(self)}


# ---- which program

def _pid(hwnd):
    pid = wintypes.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _path(pid):
    process = _kernel32.OpenProcess(0x1000, False, pid) if pid else None    # QUERY_LIMITED_INFORMATION: elevated ones too
    if not process:
        return ""
    try:
        name, size = ctypes.create_unicode_buffer(32768), wintypes.DWORD(32768)
        return name.value if _kernel32.QueryFullProcessImageNameW(process, 0, name, ctypes.byref(size)) else ""
    finally:
        _kernel32.CloseHandle(process)


def is_control(root):
    """Whether this top-level window is the desktop app's."""
    return bool(_user32.GetPropW(root, CONTROL))


def exe_of(hwnd):
    """The path of the program a window is of, "" when Windows does not say. A Store app's frame is Windows' own: the app
    is the one with a window in it."""
    if not hwnd:
        return ""
    root = _user32.GetAncestor(hwnd, 2) or hwnd
    kind = ctypes.create_unicode_buffer(64)
    _user32.GetClassNameW(root, kind, 64)
    if kind.value == approval.CLASS:
        raise Refused("blocked", "That is AutoCua's own question to the user. Nothing was done: only they answer it.")
    if is_control(root):
        raise Refused("blocked", "That is AutoCua's own control window: its rules, tokens and stop are the user's. Nothing was done.")
    pid = _pid(root)
    path = _path(pid)
    if ntpath.basename(path).lower() == "applicationframehost.exe":
        others = []

        def each(child, _):
            if _pid(child) != pid:
                others.append(_pid(child))
            return not others

        _user32.EnumChildWindows(root, _ENUM(each), 0)
        if others:
            path = _path(others[0]) or path
    return path


def exe_at(x, y):
    return exe_of(_user32.WindowFromPoint(wintypes.POINT(int(x), int(y))))


# ---- the answers

def _rules():
    try:
        return rules.load()
    except rules.BadRules as e:
        raise Refused("blocked", f"Nothing was done: AutoCua's rules have a mistake in them, so everything is blocked. {e}") from e


def not_stopped():
    if state.stopped():
        raise Refused("stopped", STOPPED)


def uac_allowed():
    return _rules()["uac"] == "allow"


def prompt_up():
    """Whether Windows' administrator prompt, or the lock screen, has the user's screen."""
    desk = _user32.OpenInputDesktop(0, False, 0x0001)
    if desk:
        _user32.CloseDesktop(desk)
    return not desk


def leave_prompt_to_user(wait=UAC_WAIT, up=prompt_up):
    """An agent wants to say yes to Windows' prompt: the user does, or does not. Gives whether they answered it."""
    end = time.monotonic() + wait
    while time.monotonic() < end:
        not_stopped()
        if not up():
            return True
        time.sleep(0.2)
    return False


def _answer(answer, kind, name, what):
    if answer == "allow":
        return
    if answer == "ask":
        said = approval.ask(what)
        not_stopped()               # they may have stopped it all while it asked
        if said == "always" and name:
            rules.always(kind, name)
        if said in ("once", "always"):
            return
        raise Refused("denied", f"The user did not allow this: {what}. Nothing was done. Do not try another way: ask them.")
    raise Refused("blocked", f"The user's rules do not allow this: {what}. Nothing was done. Do not try another way.")


def check(kind, what):
    """May this kind of tool (rules.TOOLS) be used now? Raises Refused."""
    not_stopped()
    _answer(_rules()["tools"][kind], "tools", kind, what)


def check_app(exe, what):
    """May something be done in this program now? Raises Refused."""
    not_stopped()
    found = _rules()
    if ntpath.basename(exe).lower() == "consent.exe" and found["uac"] != "allow":
        raise Refused("uac", "This is Windows' administrator prompt. Nothing was done: the user answers it themselves.")
    _answer(rules.for_app(found, exe), "apps", exe, f"{what} in {exe or 'a program Windows does not name'}")


def check_window(hwnd, what):
    exe = exe_of(hwnd)
    log.note(app=exe)
    check_app(exe, what)


def program_of(command):
    """The path or name of the program a command line starts."""
    command = command.strip()
    quoted = re.match(r'"([^"]*)"', command)
    if quoted:
        first = quoted.group(1)
    else:       # as Windows reads it: a path without quotes may have spaces in it
        whole = re.match(r"(?i)(.+?\.(?:exe|com|bat|cmd|lnk|msc))(?=\s|$)", command)
        first = whole.group(1) if whole else (command.split() or [""])[0]
    if first and not ntpath.splitext(first)[1]:
        first += ".exe"              # as Windows does: a script of that name is another program
    return shutil.which(first) or first


def check_command(command, what="Start a program"):
    """May this command line be started? Raises Refused. One that can run others counts as the shell as well."""
    program = program_of(command)
    name = ntpath.basename(program).lower()
    log.note(app=program)
    if name in _SHELLS or name.endswith((".bat", ".cmd")):
        check("shell", f"Run a command: {log.without_secrets(command)[:200]}")
    check_app(program, what)


# ---- the controller's actions

def guarded(action, targets, agent_screen=lambda self: self.agent_screen, what=None):
    """Before a method of the controller that acts: its rules. After it: the log. `targets(self, ...)` gives the paths of
    the programs it would act in, none when the method itself will say what is wrong; what it raises is the answer."""

    def wrap(method):
        @functools.wraps(method)
        def run(self, *args, **kwargs):
            if getattr(_inside, "on", False):
                return method(self, *args, **kwargs)
            _inside.on = True
            began, exes = time.perf_counter(), []
            try:
                try:
                    not_stopped()
                    if not agent_screen(self) and prompt_up() and not uac_allowed():
                        raise Refused("uac", "Windows' administrator prompt or the lock screen is up. Nothing was done: the user "
                                             "answers it themselves. Wait, then look at the screen again.")
                    exes = targets(self, *args, **kwargs)
                    for exe in exes:
                        check_app(exe, what or action.replace("_", " ").capitalize())
                    if exes and time.perf_counter() - began > 1.0 and targets(self, *args, **kwargs) != exes:
                        raise Refused("denied", "Another program came in front while the user was asked. Nothing was done: look "
                                                "at the screen again.")
                except Refused as e:
                    result = e.result(action)
                else:
                    result = method(self, *args, **kwargs)
            finally:
                _inside.on = False
            note_action(action, exes, result, began, args)
            return result
        return run
    return wrap


def note_action(action, exes, result, began, args):
    if not isinstance(result, dict):
        return
    status = "refused" if result.get("refused") else str(result.get("status") or "success")
    error = str(result.get("message") or "") if status != "success" else None
    for given in args:              # a text it was to type may be in what it says
        if error and isinstance(given, str) and len(given) > 2:
            error = error.replace(given, "...")
    facts = {"app": exes[0] if exes else None, "status": status, "verification": result.get("verification"), "error": error}
    if not log.note(action=action, **facts):
        log.write("controller", action=action, ms=round((time.perf_counter() - began) * 1000, 1), **{**facts, "status": status})
