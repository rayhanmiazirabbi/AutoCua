"""Clipboard checks, run in a window station of their own: its clipboard is not the user's."""
import ctypes
import sys
from ctypes import wintypes
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import conftest  # noqa: E402,F401  (the source tree, and the built module when named)

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.CreateWindowStationW.restype = wintypes.HANDLE
user32.CreateWindowStationW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
user32.SetProcessWindowStation.argtypes = [wintypes.HANDLE]
user32.CreateDesktopW.restype = wintypes.HANDLE
user32.CreateDesktopW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p, wintypes.DWORD,
                                  wintypes.DWORD, ctypes.c_void_p]
user32.SetThreadDesktop.argtypes = [wintypes.HANDLE]

# Imported while still on the user's station: these libraries look at the screen on import.
from AutoCua.windows.controller import service  # noqa: E402

station = user32.CreateWindowStationW(None, 0, 0x37F, None)
if not station or not user32.SetProcessWindowStation(station):
    print("NO-STATION", ctypes.get_last_error())
    sys.exit(0)
desk = user32.CreateDesktopW("clip", None, None, 0, 0x10000000, None)

import threading  # noqa: E402

TEXT = 13
results = []


def read():
    with service._own_clipboard():
        data = dict(service._save_clipboard())
    return data.get(TEXT, b"").decode("utf-16-le").rstrip("\0")


def put(*formats):
    with service._own_clipboard():
        service._user32.EmptyClipboard()
        for fmt, data in formats:
            service._write_clipboard_format(fmt, data)


def text(value):
    return (TEXT, value.encode("utf-16-le") + b"\0\0")


def checks():
    user32.SetThreadDesktop(desk)
    custom = service._user32.RegisterClipboardFormatW("AutoCuaTest")
    put(text("mine"), (custom, b"\1\2\3\4"))
    with service._own_clipboard():
        saved = service._save_clipboard()

    put(text("agent"))
    service._restore_clipboard(saved, only_if_sequence=service._user32.GetClipboardSequenceNumber())
    with service._own_clipboard():
        now = dict(service._save_clipboard())
    results.append(("restores_every_format", read() == "mine" and now.get(custom, b"")[:4] == b"\1\2\3\4"))

    put(text("agent"))
    ours = service._user32.GetClipboardSequenceNumber()
    put(text("user copied meanwhile"))
    service._restore_clipboard(saved, only_if_sequence=ours)
    results.append(("keeps_concurrent_copy", read() == "user copied meanwhile"))

    # A paste that fails must still give the clipboard back.
    put(text("mine"))

    class Broken:
        def type_keys(self, *_a, **_k):
            raise RuntimeError("window gone")

    try:
        service.ControllerService._paste_text(None, "secret", element=Broken())
    except RuntimeError:
        pass
    results.append(("restores_after_failed_paste", read() == "mine"))


thread = threading.Thread(target=checks)          # a new thread owns no window, so it may change desktop
thread.start()
thread.join()
for name, ok in results:
    print(name, "OK" if ok else "FAIL")
