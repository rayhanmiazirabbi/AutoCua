"""The shortcut, held or tapped, and Esc while listening.

A keyboard hook and not RegisterHotKey: that one does not tell when the key is let go, nor whether a program pressed it.
Presses made by programs (SendInput) do not count, so an agent does not open the microphone this way."""

from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes
from typing import Callable

DEFAULT = "Ctrl+Shift+Space"    # Ctrl+Alt+Space is often another program's
_ESC = 0x1B
# name: (its keys, the one to ask Windows for, RegisterHotKey's number)
_MODIFIERS = {"ctrl": ({0x11, 0xA2, 0xA3}, 0x11, 2), "alt": ({0x12, 0xA4, 0xA5}, 0x12, 1), "shift": ({0x10, 0xA0, 0xA1}, 0x10, 4),
              "win": ({0x5B, 0x5C}, 0x5B, 8)}
_OF = {key: name for name, (keys, _, _) in _MODIFIERS.items() for key in keys}
_INJECTED = 0x10


class Shortcut:
    def __init__(self, text: str = DEFAULT):
        *modifiers, last = [part.strip().lower() for part in text.split("+")]
        if last == "space":
            self.key = 0x20
        elif len(last) == 1 and last.isascii() and last.isalnum():
            self.key = ord(last.upper())
        elif last[:1] == "f" and last[1:].isdigit() and 1 <= int(last[1:]) <= 24:
            self.key = 0x6F + int(last[1:])
        else:
            raise RuntimeError(f"The shortcut {text} must end with Space, a letter, a digit or F1 to F24.")
        if not set(modifiers) & {"ctrl", "alt", "win"} or not set(modifiers) <= set(_MODIFIERS):
            raise RuntimeError(f"The shortcut {text} needs Ctrl, Alt or Win before its last key.")
        self.modifiers = frozenset(modifiers)
        self.name = "+".join([name.title() for name in _MODIFIERS if name in modifiers] + [last.title()])

    def taken(self) -> bool:
        """Whether another program has it already: that one would not get it any more."""
        user32 = ctypes.windll.user32
        if user32.RegisterHotKey(None, 1, 0x4000 | sum(_MODIFIERS[name][2] for name in self.modifiers), self.key):
            user32.UnregisterHotKey(None, 1)
            return False
        return True


class Keys:
    """What the presses mean. `press` gives True for one that no other program shall see."""

    def __init__(self, tell: Callable[[str, float], None], listening: Callable[[], bool], programs: bool = False,
                 held: Callable[[int], bool] = lambda key: True, shortcut: Shortcut | None = None):
        self.tell, self.listening, self.programs, self.held = tell, listening, programs, held
        self.shortcut = shortcut or Shortcut()
        self._down: set[int] = set()
        self._on = self._esc = False

    def press(self, key: int, down: bool, injected: bool, at: float) -> bool:
        if injected and not self.programs:
            return False
        if key in _OF:
            (self._down.add if down else self._down.discard)(key)
            return False
        if key == self.shortcut.key:
            if not down:
                was, self._on = self._on, False
                if was:
                    self.tell("up", at)
                return was
            if self._on:                    # the key repeats
                return True
            # `held` asks Windows too: a key let go at the lock screen was not told here
            want = self.shortcut.modifiers
            if {_OF[one] for one in self._down} == want and all(self.held(_MODIFIERS[name][1]) for name in want):
                self._on = True
                self.tell("down", at)
                return True
        elif key == _ESC:
            if down and (self._esc or self.listening()):
                if not self._esc:
                    self.tell("cancel", at)
                self._esc = True
                return True
            if not down:
                was, self._esc = self._esc, False
                return was
        return False


class _Key(ctypes.Structure):
    _fields_ = [("key", wintypes.DWORD), ("scan", wintypes.DWORD), ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("extra", ctypes.c_size_t)]


class Hotkey:
    """The hook, on a thread of its own: Windows waits for its answer at every key."""

    def __init__(self, keys: Keys):
        self.keys = keys
        self._thread = threading.Thread(target=self._run, name="hotkey", daemon=True)
        self._ready, self._id, self._error = threading.Event(), 0, 0

    def start(self) -> None:
        self._thread.start()
        self._ready.wait(5)
        if self._error:
            raise ctypes.WinError(self._error)

    def stop(self) -> None:
        ctypes.windll.user32.PostThreadMessageW(self._id, 0x0012, 0, 0)     # WM_QUIT
        self._thread.join(2)

    def _run(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.GetModuleHandleW.restype, kernel32.GetModuleHandleW.argtypes = wintypes.HMODULE, [wintypes.LPCWSTR]
        proc_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        user32.SetWindowsHookExW.restype = wintypes.HHOOK
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, proc_type, wintypes.HINSTANCE, wintypes.DWORD]
        user32.CallNextHookEx.restype = ctypes.c_ssize_t
        user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
        user32.GetAsyncKeyState.restype = ctypes.c_short
        self.keys.held = lambda key: user32.GetAsyncKeyState(key) < 0

        def seen(code, what, where):
            if code == 0:
                key = ctypes.cast(where, ctypes.POINTER(_Key)).contents
                down = what in (0x0100, 0x0104)
                if self.keys.press(key.key, down, bool(key.flags & _INJECTED), time.monotonic()):
                    if down:
                        user32.PostThreadMessageW(self._id, 0x8000, 0, 0)
                    return 1
            return user32.CallNextHookEx(None, code, what, where)

        proc = proc_type(seen)
        self._id = kernel32.GetCurrentThreadId()
        hook = user32.SetWindowsHookExW(13, proc, kernel32.GetModuleHandleW(None), 0)      # WH_KEYBOARD_LL
        if not hook:
            self._error = ctypes.get_last_error() or 1
        self._ready.set()
        message = wintypes.MSG()
        while hook and user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            if message.message == 0x8000:
                # A key without a meaning. Windows saw only Ctrl and Shift, or Alt, and would change the keyboard's language or
                # open a menu when they are let go.
                user32.keybd_event(0xE8, 0, 0, 0)
                user32.keybd_event(0xE8, 0, 2, 0)
        if hook:
            user32.UnhookWindowsHookEx(hook)
