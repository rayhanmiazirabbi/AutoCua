"""Voice types and presses keys in the program in front. Standard library only."""

from __future__ import annotations

import ctypes
import time
from ctypes import wintypes

from .hotkey import OURS, Keys

_KEYS = {"ctrl": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B, "enter": 0x0D, "tab": 0x09, "esc": 0x1B, "space": 0x20, "backspace": 0x08,
         "delete": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23, "page up": 0x21, "page down": 0x22, "left": 0x25, "up": 0x26,
         "right": 0x27, "down": 0x28, "print screen": 0x2C, "volume up": 0xAF, "volume down": 0xAE, "volume mute": 0xAD,
         "next track": 0xB0, "previous track": 0xB1, "stop media": 0xB2, "play": 0xB3, "plus": 0xBB, "minus": 0xBD,
         **{f"f{i}": 0x6F + i for i in range(1, 25)}, **{c: ord(c.upper()) for c in "abcdefghijklmnopqrstuvwxyz0123456789"}}
_EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2C, 0x2D, 0x2E, 0x5B, 0x5C, 0xA3, 0xA5, *range(0xAD, 0xB4)}


def keys_of(text: str) -> list[int]:
    """The keys of "Ctrl+Shift+T", in this order. ValueError when there is one that is not known."""
    names = [" ".join(part.lower().split()) for part in text.split("+")]
    for name in names:
        if name not in _KEYS:
            raise ValueError(f"The key {name or text!r} is not known. Say it like Ctrl+Shift+T, F5, Enter, Page Down, Volume Up or Play.")
    if any(name not in ("ctrl", "alt", "shift", "win") for name in names[:-1]):
        raise ValueError("Before the last key there can only be Ctrl, Alt, Shift and Win.")
    return [_KEYS[name] for name in names]


class _Key(ctypes.Structure):
    _fields_ = [("key", wintypes.WORD), ("scan", wintypes.WORD), ("flags", wintypes.DWORD), ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


class _Input(ctypes.Structure):
    class _Any(ctypes.Union):
        _fields_ = [("key", _Key), ("room", ctypes.c_byte * 32)]        # a mouse input is the largest
    _anonymous_ = ("any",)
    _fields_ = [("type", wintypes.DWORD), ("any", _Any)]


def _send(events: list[tuple[int, int, int]]) -> None:
    """(key, scan, flags) of each."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    made = (_Input * len(events))()
    for one, (key, scan, flags) in zip(made, events):
        one.type, one.key = 1, _Key(key, scan, flags, 0, OURS)
    if user32.SendInput(len(events), made, ctypes.sizeof(_Input)) != len(events):
        raise RuntimeError("Windows did not let Voice type here.")


def _event(key: int, up: bool) -> tuple[int, int, int]:
    return key, ctypes.windll.user32.MapVirtualKeyW(key, 0), (1 if key in _EXTENDED else 0) | (2 if up else 0)


class Keyboard:
    def __init__(self, keys: Keys):
        self.keys, self._seen = keys, 0

    def moved(self) -> bool:
        """Whether the user, or a program, pressed a key or a mouse button since this was last asked."""
        state = ctypes.WinDLL("user32").GetAsyncKeyState
        state.restype = ctypes.c_ushort
        clicked = [state(button) & 0x8001 for button in (1, 2)]     # is down, or was since the last time
        before, self._seen = self._seen, self.keys.presses
        return any(clicked) or before != self._seen

    def front(self) -> int:
        """The window that gets what is typed."""
        user32 = ctypes.WinDLL("user32")
        user32.GetForegroundWindow.restype = wintypes.HWND
        return user32.GetForegroundWindow() or 0

    def program(self, window: int) -> str:
        """The program it belongs to, by its file: winword."""
        kernel32, number = ctypes.WinDLL("kernel32"), wintypes.DWORD()
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        ctypes.WinDLL("user32").GetWindowThreadProcessId(wintypes.HWND(window), ctypes.byref(number))
        process = kernel32.OpenProcess(0x1000, False, number)
        if not process:
            return ""
        path, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        found = kernel32.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(size))
        kernel32.CloseHandle(process)
        return path.value.rsplit("\\", 1)[-1].removesuffix(".exe").removesuffix(".EXE") if found else ""

    def free(self, wait: float = 0.0) -> None:
        """The shortcut's Ctrl or Alt may still be down, and would make other keys of what is typed."""
        end = time.monotonic() + wait
        while self.keys.modifiers() and time.monotonic() < end:
            time.sleep(0.01)
        if down := self.keys.free():
            _send([_event(key, True) for key in down])

    def type(self, text: str) -> None:
        for line, part in enumerate(text.replace("\r\n", "\n").split("\n")):
            if line:
                self.press([0x0D])
            units = part.encode("utf-16-le")
            codes = [int.from_bytes(units[i:i + 2], "little") for i in range(0, len(units), 2)]
            for i in range(0, len(codes), 20):          # some programs lose keys that come all at once
                if i:
                    time.sleep(0.005)
                _send([(0, code, flags) for code in codes[i:i + 20] for flags in (4, 6)])

    def back(self, count: int) -> None:
        for at in range(0, count, 20):
            if at:
                time.sleep(0.005)
            _send([_event(0x08, up) for _ in range(min(20, count - at)) for up in (False, True)])

    def press(self, keys: list[int]) -> None:
        _send([_event(key, False) for key in keys] + [_event(key, True) for key in reversed(keys)])

    def copy(self, text: str) -> None:
        user32, kernel32 = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
        kernel32.GlobalAlloc.restype, kernel32.GlobalAlloc.argtypes = ctypes.c_void_p, [wintypes.UINT, ctypes.c_size_t]
        kernel32.GlobalLock.restype, kernel32.GlobalLock.argtypes = ctypes.c_void_p, [ctypes.c_void_p]
        kernel32.GlobalUnlock.argtypes = kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
        user32.SetClipboardData.restype, user32.SetClipboardData.argtypes = ctypes.c_void_p, [wintypes.UINT, ctypes.c_void_p]
        data = text.encode("utf-16-le") + b"\0\0"
        for _ in range(20):                             # another program may have it open
            if user32.OpenClipboard(None):
                break
            time.sleep(0.02)
        else:
            raise RuntimeError("Another program holds the clipboard.")
        try:
            user32.EmptyClipboard()
            room = kernel32.GlobalAlloc(2, len(data))
            ctypes.memmove(kernel32.GlobalLock(room), data, len(data))
            kernel32.GlobalUnlock(room)
            if not user32.SetClipboardData(13, room):
                kernel32.GlobalFree(room)
                raise RuntimeError("The text could not be copied.")
        finally:
            user32.CloseClipboard()

    def clipboard(self) -> str:
        """Its text, "" when it has none."""
        user32, kernel32 = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
        user32.GetClipboardData.restype = ctypes.c_void_p
        kernel32.GlobalLock.restype, kernel32.GlobalLock.argtypes = ctypes.c_void_p, [ctypes.c_void_p]
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        for _ in range(20):
            if user32.OpenClipboard(None):
                break
            time.sleep(0.02)
        else:
            return ""
        try:
            room = user32.GetClipboardData(13)
            if not room or not (at := kernel32.GlobalLock(room)):
                return ""
            text = ctypes.wstring_at(at)
            kernel32.GlobalUnlock(room)
            return text.replace("\r\n", "\n")
        finally:
            user32.CloseClipboard()
