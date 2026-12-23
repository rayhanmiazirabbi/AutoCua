"""A disposable window that prints each mouse and key message it gets, one a line. `input_app.py X Y`.
It asks for the focus once, prints READY and its handle, and closes on WM_CLOSE or after 150 s."""
import ctypes
import sys
import time

import win32con
import win32gui

NAMES = {win32con.WM_LBUTTONDOWN: "ldown", win32con.WM_LBUTTONUP: "lup", win32con.WM_RBUTTONDOWN: "rdown",
         win32con.WM_RBUTTONUP: "rup", win32con.WM_LBUTTONDBLCLK: "ldouble", win32con.WM_MOUSEWHEEL: "wheel",
         0x020E: "hwheel", win32con.WM_KEYDOWN: "down", win32con.WM_KEYUP: "up", win32con.WM_SYSKEYDOWN: "sysdown",
         win32con.WM_CHAR: "char", win32con.WM_MOUSEMOVE: "move"}
closed = []


def signed(v):
    return ctypes.c_short(v & 0xFFFF).value


def proc(hwnd, message, wparam, lparam):
    name = NAMES.get(message)
    if name in ("wheel", "hwheel"):
        print(name, signed(wparam >> 16), flush=True)
    elif name in ("down", "up", "sysdown"):
        print(name, hex(wparam), "ext" if lparam >> 24 & 1 else "", flush=True)
    elif name == "char":
        print(name, hex(wparam), flush=True)
    elif name:
        print(name, signed(lparam), signed(lparam >> 16), "held" if wparam & 1 else "", flush=True)
    if message == win32con.WM_CLOSE:
        closed.append(1)
        return 0
    return win32gui.DefWindowProc(hwnd, message, wparam, lparam)


ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
wc = win32gui.WNDCLASS()
wc.style = win32con.CS_DBLCLKS
wc.lpszClassName, wc.lpfnWndProc = "AutoCuaInputTest", proc
win32gui.RegisterClass(wc)
window = win32gui.CreateWindowEx(win32con.WS_EX_TOPMOST | win32con.WS_EX_TOOLWINDOW, wc.lpszClassName, "autocua-input",
                                 win32con.WS_POPUP | win32con.WS_VISIBLE, int(sys.argv[1]), int(sys.argv[2]), 400, 300,
                                 0, 0, 0, None)
print("READY", int(window), flush=True)
start = time.monotonic()
while not closed and time.monotonic() - start < 150:
    win32gui.PumpWaitingMessages()
    ctypes.windll.user32.MsgWaitForMultipleObjects(0, None, False, 50, 0x04FF)
