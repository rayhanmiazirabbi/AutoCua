"""A disposable program with a window on the desktop it is started on and one on the user's own, as an app of one copy has
when it is opened on both. `both_app.py TITLE [alone]`. It keeps each window until that is asked to close."""
import ctypes
import sys
import threading

import win32con
import win32gui

user32 = ctypes.WinDLL("user32")
user32.OpenDesktopW.restype = ctypes.c_void_p
user32.OpenDesktopW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_int, ctypes.c_uint]
user32.SetThreadDesktop.argtypes = [ctypes.c_void_p]


def proc(hwnd, message, wparam, lparam):
    if message == win32con.WM_DESTROY:
        win32gui.PostQuitMessage(0)
        return 0
    return win32gui.DefWindowProc(hwnd, message, wparam, lparam)


wc = win32gui.WNDCLASS()
wc.lpszClassName, wc.lpfnWndProc = "AutoCuaBothTest", proc
win32gui.RegisterClass(wc)


def window(title, desktop=None):
    if desktop and not user32.SetThreadDesktop(user32.OpenDesktopW(desktop, 0, False, 0x10000000)):
        raise ctypes.WinError()
    hwnd = win32gui.CreateWindowEx(win32con.WS_EX_NOACTIVATE, wc.lpszClassName, title, win32con.WS_OVERLAPPEDWINDOW,
                                   40, 40, 420, 200, 0, 0, 0, None)
    win32gui.ShowWindow(hwnd, 4)        # shown, and not made the active one
    win32gui.PumpMessages()


others = []
if "alone" not in sys.argv:
    others.append(threading.Thread(target=window, args=(sys.argv[1] + "-users", "Default")))
    others[0].start()
window(sys.argv[1])
for other in others:
    other.join()
