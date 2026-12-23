"""Which processes and windows belong to an agent session.

A window is owned only when its process was launched by the session, or descends
from one that was, and did not exist when the session began. Appearing during the
session is not enough. A process is named by (pid, creation time), so a reused
pid is never mistaken for the one that ended.
"""
import ctypes
import os
import time
from ctypes import wintypes
from dataclasses import dataclass

import psutil

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_ENUM = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_user32.EnumWindows.argtypes = [_ENUM, wintypes.LPARAM]
_user32.IsWindow.argtypes = [wintypes.HWND]
_user32.IsWindowVisible.argtypes = [wintypes.HWND]
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]

_WM_CLOSE = 0x0010


@dataclass(frozen=True)
class ProcessId:
    pid: int
    created: float


@dataclass(frozen=True)
class WindowId:
    hwnd: int
    process: ProcessId
    desktop: str


def process_id(pid):
    """The identity of a running process, or None."""
    try:
        return ProcessId(pid, psutil.Process(pid).create_time())
    except psutil.Error:
        return None


def window_pid(hwnd):
    pid = wintypes.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def visible_windows():
    """Visible top-level windows of the calling thread's desktop."""
    found = []

    def each(hwnd, _):
        if _user32.IsWindowVisible(hwnd):
            found.append(hwnd)
        return True

    _user32.EnumWindows(_ENUM(each), 0)
    return found


class OwnershipRegistry:
    """One session's owned processes. Make it before the session starts anything."""

    def __init__(self, desktop="Default"):
        self.desktop = desktop
        self.started = time.time()
        self._baseline = {p for p in (process_id(pid) for pid in psutil.pids()) if p}
        self._launched = set()

    def register_launch(self, pid):
        """Record a process the session itself started. False if it is gone or older than the session."""
        identity = process_id(pid)
        if identity is None or identity in self._baseline:
            return False
        self._launched.add(identity)
        return True

    def owns_process(self, pid):
        identity = process_id(pid)
        if identity is None or identity in self._baseline or pid == os.getpid():
            return False
        seen = set()
        while identity is not None and identity not in seen:
            if identity in self._launched:
                return True
            seen.add(identity)
            try:
                parent = process_id(psutil.Process(identity.pid).ppid())
            except psutil.Error:
                return False
            # A parent cannot be younger than its child: then the pid was reused.
            if parent is None or parent.created > identity.created:
                return False
            identity = parent
        return False

    def identify(self, hwnd):
        identity = process_id(window_pid(hwnd))
        return WindowId(int(hwnd), identity, self.desktop) if identity else None

    def owns_window(self, hwnd):
        return bool(_user32.IsWindow(hwnd)) and self.owns_process(window_pid(hwnd))

    def close_window(self, hwnd):
        """Ask an owned window to close, as its Close button does. Refuses any other; never terminates."""
        if not self.owns_window(hwnd):
            return False
        return bool(_user32.PostMessageW(hwnd, _WM_CLOSE, 0, 0))

    def close_all(self):
        """Ask every owned window on this thread's desktop to close; gives the handles asked."""
        return [hwnd for hwnd in visible_windows() if self.close_window(hwnd)]
