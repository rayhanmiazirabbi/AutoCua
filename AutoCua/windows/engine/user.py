"""The person at the computer: whether they are there and what they do, and a notice for them by the clock."""
import ctypes
import itertools
import threading
import time
from ctypes import wintypes

import win32gui

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_wts = ctypes.WinDLL("wtsapi32", use_last_error=True)
_wts.WTSQuerySessionInformationW.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p),
                                             ctypes.POINTER(wintypes.DWORD)]
_wts.WTSFreeMemory.argtypes = [ctypes.c_void_p]
_kernel32.GetTickCount.restype = wintypes.DWORD
# SHQueryUserNotificationState
_BUSY = {2: "a full-screen program", 3: "a full-screen game or video", 4: "a presentation"}
_NOTICE = 0x8004                # what the notice's icon sends its window
_SHOWN, _HIDDEN, _TIMEOUT, _CLICKED = 0x0402, 0x0403, 0x0404, 0x0405
_number = itertools.count(1)


class _LastInput(ctypes.Structure):
    _fields_ = [("size", wintypes.UINT), ("time", wintypes.DWORD)]


def idle_seconds():
    """Since the last key or mouse move, an agent's own on the user's desktop included."""
    told = _LastInput(ctypes.sizeof(_LastInput))
    if not _user32.GetLastInputInfo(ctypes.byref(told)):
        raise ctypes.WinError(ctypes.get_last_error())
    return ((_kernel32.GetTickCount() - told.time) & 0xFFFFFFFF) / 1000


def locked():
    """Whether the session is locked, None when Windows does not say."""
    data, size = ctypes.c_void_p(), wintypes.DWORD()
    if not _wts.WTSQuerySessionInformationW(None, 0xFFFFFFFF, 25, ctypes.byref(data), ctypes.byref(size)):      # WTSSessionInfoEx
        return None
    try:
        # WTSINFOEXW: the level, then (at 8) session id, state and flags
        flags = ctypes.cast(data, ctypes.POINTER(ctypes.c_int32))[4] if size.value >= 20 else -1
    finally:
        _wts.WTSFreeMemory(data)
    return {0: True, 1: False}.get(flags)


def presence():
    from ..safety.guard import prompt_up

    state = ctypes.c_int()
    ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state))
    idle, is_locked = idle_seconds(), locked()
    front = win32gui.GetForegroundWindow()
    return {"idle_seconds": round(idle, 1), "locked": is_locked, "active": not is_locked and idle < 60,
            "busy_with": _BUSY.get(state.value), "administrator_prompt": bool(not is_locked and prompt_up()),
            "in_front": win32gui.GetWindowText(front) if front else ""}


def notify(title, text, sound=False, stays=30.0):
    """A notice by the clock. Gives whether Windows showed it: it does not in quiet hours, and may not say so."""
    shown = threading.Event()
    failed = []
    threading.Thread(target=_notice, args=(title[:63], text[:255], sound, stays, shown, failed), name="autocua-notice",
                     daemon=True).start()
    came = shown.wait(3.0)
    if failed:
        raise failed[0]
    return came


def _notice(title, text, sound, stays, shown, failed):
    from ...agent_screen.windows import viewer as v       # its declarations of Windows' functions and structures

    name, hwnd, icon = f"AutoCuaNotice{next(_number)}", None, None
    instance, over = v._kernel32.GetModuleHandleW(None), []

    def message(window, number, wparam, lparam):
        if number == _NOTICE:
            if lparam & 0xFFFF == _SHOWN:
                shown.set()
            elif lparam & 0xFFFF in (_HIDDEN, _TIMEOUT, _CLICKED):
                over.append(True)
            return 0
        return v._user32.DefWindowProcW(window, number, wparam, lparam)

    proc = v._WNDPROC(message)
    try:
        kind = v._WindowClass(ctypes.sizeof(v._WindowClass), 0, proc, 0, 0, instance, None, None, None, None, name, None)
        if not v._user32.RegisterClassExW(ctypes.byref(kind)):
            raise ctypes.WinError(ctypes.get_last_error())
        hwnd = v._user32.CreateWindowExW(0, name, "AutoCua notice", 0, 0, 0, 0, 0, None, None, instance, None)
        if not hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        new = v._Icon(ctypes.sizeof(v._Icon), hwnd, 1, 0x17, _NOTICE, v._user32.LoadIconW(None, 32516), "AutoCua")   # INFO and its icon
        new.szInfoTitle, new.szInfo, new.dwInfoFlags = title, text, 0x01 | (0 if sound else 0x10)
        if not v._shell32.Shell_NotifyIconW(0, ctypes.byref(new)):
            raise OSError("the notice could not be shown: there is no taskbar")
        icon, end, waiting = new, time.monotonic() + stays, wintypes.MSG()
        while time.monotonic() < end and not over:
            while v._user32.PeekMessageW(ctypes.byref(waiting), None, 0, 0, 1):
                v._user32.DispatchMessageW(ctypes.byref(waiting))
            time.sleep(0.05)
    except Exception as e:
        failed.append(e)
        shown.set()
    finally:
        if icon is not None:
            v._shell32.Shell_NotifyIconW(2, ctypes.byref(icon))
        if hwnd:
            v._user32.DestroyWindow(hwnd)
        v._user32.UnregisterClassW(name, instance)
