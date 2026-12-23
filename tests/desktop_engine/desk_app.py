"""A disposable Win32 window with an icon by the clock, for tests/desktop_engine/windows_check.py. `desk_app.py [fixed]`.
Closing it asks "Save changes?"; only No closes it. It prints what happens to it, a line each, and ends after 120 s."""
import sys
import threading

import win32api
import win32con
import win32gui

ICON = win32con.WM_APP + 1


def say(*words):
    print(*words, flush=True)


def proc(hwnd, message, wparam, lparam):
    if message == win32con.WM_CLOSE:
        say("asked")
        if win32gui.MessageBox(hwnd, "Save changes to the test?", "Unsaved work", win32con.MB_YESNOCANCEL) == win32con.IDNO:
            win32gui.DestroyWindow(hwnd)
        return 0
    if message == win32con.WM_COMMAND and wparam & 0xFFFF == 202:
        say("pressed")
        win32gui.SetWindowText(label, "Pressed it")
    if message == ICON and lparam in (win32con.WM_LBUTTONUP, win32con.WM_RBUTTONUP):
        say("icon", "left" if lparam == win32con.WM_LBUTTONUP else "right")
        win32gui.ShowWindow(popup, win32con.SW_SHOWNOACTIVATE)
    if message == win32con.WM_DESTROY and hwnd == window:
        win32gui.PostQuitMessage(0)
    return win32gui.DefWindowProc(hwnd, message, wparam, lparam)


wc = win32gui.WNDCLASS()
wc.lpszClassName, wc.lpfnWndProc, wc.hbrBackground = "AutoCuaDeskTest", proc, win32con.COLOR_WINDOW
win32gui.RegisterClass(wc)
style = win32con.WS_OVERLAPPEDWINDOW & ~(win32con.WS_THICKFRAME | win32con.WS_MAXIMIZEBOX) if "fixed" in sys.argv else win32con.WS_OVERLAPPEDWINDOW
window = popup = 0
window = win32gui.CreateWindow("AutoCuaDeskTest", "autocua-desk", style, 60, 60, 500, 260, 0, 0, 0, None)
popup = win32gui.CreateWindow("AutoCuaDeskTest", "autocua-desk popup", win32con.WS_POPUP | win32con.WS_CAPTION, 60, 400, 300, 100, 0, 0, 0, None)
child = win32con.WS_CHILD | win32con.WS_VISIBLE
label = win32gui.CreateWindow("STATIC", "Nothing yet", child, 20, 10, 300, 24, window, 200, 0, None)
win32gui.CreateWindow("EDIT", "", child | win32con.WS_BORDER, 20, 40, 300, 28, window, 201, 0, None)
win32gui.CreateWindow("EDIT", "hidden words", child | win32con.WS_BORDER | win32con.ES_PASSWORD, 20, 80, 300, 28, window, 203, 0, None)
win32gui.CreateWindow("BUTTON", "Do it", child, 20, 120, 100, 34, window, 202, 0, None)
win32gui.CreateWindow("BUTTON", "Twin", child, 140, 120, 80, 34, window, 204, 0, None)
win32gui.CreateWindow("BUTTON", "Twin", child, 230, 120, 80, 34, window, 205, 0, None)
win32gui.ShowWindow(window, win32con.SW_SHOW)
icon = (window, 1, win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP, ICON, win32gui.LoadIcon(0, win32con.IDI_QUESTION), "Disposable test icon")
if "fixed" not in sys.argv:
    win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, icon)
main = win32api.GetCurrentThreadId()
threading.Timer(120, lambda: win32api.PostThreadMessage(main, win32con.WM_QUIT, 0, 0)).start()
say("READY", window)
win32gui.PumpMessages()
if "fixed" not in sys.argv:
    win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, icon)
import os  # noqa: E402

os._exit(0)
