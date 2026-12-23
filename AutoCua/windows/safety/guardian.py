"""The way to stop every agent at once: a hotkey, and an icon by the clock. A process of its own, so that it works while the
MCP server is busy or hangs. It is there as long as something that lets agents act is (state.clients).

    python -m AutoCua.windows.safety.guardian       (safety.start() does it)
"""
import ctypes
import logging
import os
import subprocess
import sys
from ctypes import wintypes

import psutil

from . import mutex_name, rules, state

logger = logging.getLogger(__name__)
HOTKEYS = (("Ctrl+Alt+F12", 0x4003, 0x7B), ("Ctrl+Alt+Shift+F12", 0x4007, 0x7B))    # MOD_NOREPEAT and the keys
_STOP, _RESUME, _RULES, _LOG = 1, 2, 3, 4
_ICON_MESSAGE = 0x8003
_AGENTS = {"python.exe", "pythonw.exe", "powershell.exe", "pwsh.exe", "cmd.exe"}
_SHELLS = {"powershell.exe", "pwsh.exe", "cmd.exe"}


def end_work(clients=None):
    """End agents' runs and the commands going on. A program they opened stays: there may be unsaved work in it."""
    mine = {os.getpid(), os.getppid()}
    ended = []
    for process, kind in state.clients() if clients is None else clients:
        try:
            below = process.children(recursive=True)
        except psutil.Error:
            below = []
        names = _AGENTS if kind == "job" else _SHELLS
        for one in ([process] if kind == "job" else []) + below:        # the run itself first: it starts no more
            try:
                if one.pid not in mine and (one is process or one.name().lower() in names):
                    one.kill()
                    ended.append(one.pid)
            except psutil.Error:
                pass
    return ended


def release_keys():
    """Nothing an agent held down stays down."""
    from ..engine import input as native_input

    try:
        native_input.release(0x10, 0x11, 0x12, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5)
        for button in ("left", "right"):
            if ctypes.windll.user32.GetAsyncKeyState({"left": 1, "right": 2}[button]) & 0x8000:
                native_input.button_up(button)
    except OSError as e:
        logger.warning("keys not released: %r", e)


def stop_all(by):
    try:
        state.stop(by)          # first: from here on nothing new begins
    finally:
        ended = end_work()
        release_keys()
    return ended


class Guardian:
    def __init__(self):
        from ...agent_screen.windows import viewer      # its declarations of Windows' functions and structures

        self.v = viewer
        self.user32, self.shell32, self.kernel32 = viewer._user32, viewer._shell32, viewer._kernel32
        self.hotkey, self.icon, self.was, self.lonely = None, None, None, 0

    def run(self):
        user32 = self.user32
        user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        self.proc = self.v._WNDPROC(self.message)
        kind = self.v._WindowClass(ctypes.sizeof(self.v._WindowClass), 0, self.proc, 0, 0, self.kernel32.GetModuleHandleW(None),
                                   None, None, None, None, "AutoCuaGuardian", None)
        user32.RegisterClassExW(ctypes.byref(kind))
        self.hwnd = user32.CreateWindowExW(0, "AutoCuaGuardian", "AutoCua guardian", 0, 0, 0, 0, 0, None, None, kind.hInstance, None)
        if not self.hwnd:
            raise OSError("the guardian's window could not be made")
        self.taskbar_made = user32.RegisterWindowMessageW("TaskbarCreated")
        for name, modifiers, key in HOTKEYS:
            if user32.RegisterHotKey(self.hwnd, 1, modifiers, key):
                self.hotkey = name
                break
        state.write_json(state.folder() / "guardian.json", {"pid": os.getpid(), "hotkey": self.hotkey})
        self.look()
        user32.SetTimer(self.hwnd, 1, 1000, None)
        waiting = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(waiting), None, 0, 0) > 0:
            user32.DispatchMessageW(ctypes.byref(waiting))
        self.no_icon()

    def look(self):
        """Once a second: is it still needed, and does the icon say what is so?"""
        self.lonely = 0 if state.clients() else self.lonely + 1
        if self.lonely >= 5:
            self.user32.PostQuitMessage(0)
            return
        stopped = bool(state.details()["stopped"])
        if self.icon is None or stopped != self.was:
            first, self.was = self.icon is None, stopped
            self.show_icon(stopped, notice=not first or stopped)

    def show_icon(self, stopped, notice):
        tip = "AutoCua is stopped. Right-click to resume." if stopped else \
            f"AutoCua: agents may act. {self.hotkey + ' stops them.' if self.hotkey else 'Right-click to stop them.'}"
        new = self.icon is None
        # Windows' own warning and shield pictures
        picture = self.user32.LoadIconW(None, 32513 if stopped else 32518)
        icon = self.v._Icon(ctypes.sizeof(self.v._Icon), self.hwnd, 1, 0x07 | (0x10 if notice else 0), _ICON_MESSAGE, picture, tip)
        if notice:
            icon.szInfoTitle = "AutoCua is stopped" if stopped else "AutoCua may act again"
            icon.szInfo = ("Agents can do nothing until you resume it: right-click the icon by the clock." if stopped
                           else "Agents can use this computer within your rules.")
            icon.dwInfoFlags = 0x10                 # no sound
        if self.shell32.Shell_NotifyIconW(0 if new else 1, ctypes.byref(icon)):
            self.icon = icon

    def no_icon(self):
        if self.icon is not None:
            self.shell32.Shell_NotifyIconW(2, ctypes.byref(self.icon))
            self.icon = None

    def menu(self):
        user32, at = self.user32, wintypes.POINT()
        menu, stopped = user32.CreatePopupMenu(), state.stopped()
        if stopped:
            user32.AppendMenuW(menu, 0, _RESUME, "Resume")
        else:
            user32.AppendMenuW(menu, 0, _STOP, "Stop everything" + (f"\t{self.hotkey}" if self.hotkey else ""))
        user32.AppendMenuW(menu, 0x800, 0, None)
        user32.AppendMenuW(menu, 0, _RULES, "Edit rules")
        user32.AppendMenuW(menu, 0, _LOG, "Open folder with rules and log")
        user32.GetCursorPos(ctypes.byref(at))
        user32.SetForegroundWindow(self.hwnd)
        chosen = user32.TrackPopupMenu(menu, 0x0182, at.x, at.y, 0, self.hwnd, None)
        user32.DestroyMenu(menu)
        if chosen == _STOP:
            self.stop("the icon by the clock")
        elif chosen == _RESUME:
            state.resume()
            self.look()
        elif chosen == _RULES:
            rules.write_default()
            subprocess.Popen(["notepad.exe", str(rules.path())])
        elif chosen == _LOG:
            os.startfile(str(state.folder()))

    def stop(self, by):
        stop_all(by)
        self.look()

    def message(self, hwnd, message, wparam, lparam):
        try:
            if message == 0x0312:                                   # WM_HOTKEY
                self.stop(self.hotkey)
                return 0
            if message == 0x0113:                                   # WM_TIMER
                self.look()
                return 0
            if message == _ICON_MESSAGE and lparam & 0xFFFF in (0x0202, 0x0205):      # a click, left or right
                self.menu()
                return 0
            if message == getattr(self, "taskbar_made", -1):        # Explorer was started again
                self.icon = None
                self.look()
                return 0
        except Exception:
            logger.exception("guardian")
        return self.user32.DefWindowProcW(hwnd, message, wparam, lparam)


def main():
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    only = kernel32.CreateMutexW(None, False, mutex_name())
    if not only or ctypes.get_last_error() == 183:                  # another one is there
        return 0
    logging.basicConfig(filename=str(state.folder() / "guardian.log"), level=logging.WARNING,
                        format="%(asctime)s %(levelname)s %(message)s")
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    Guardian().run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
