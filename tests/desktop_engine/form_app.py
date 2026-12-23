"""A disposable window with a text box and a button. Neither touches the clipboard."""
import win32api
import win32con
import win32gui


def proc(hwnd, message, wparam, lparam):
    if message == win32con.WM_DESTROY:
        win32gui.PostQuitMessage(0)
        return 0
    return win32gui.DefWindowProc(hwnd, message, wparam, lparam)


wc = win32gui.WNDCLASS()
wc.lpszClassName, wc.lpfnWndProc = "AutoCuaFormTest", proc
wc.hbrBackground = win32con.COLOR_WINDOW
win32gui.RegisterClass(wc)
window = win32gui.CreateWindow(wc.lpszClassName, "autocua-form", win32con.WS_OVERLAPPEDWINDOW | win32con.WS_VISIBLE,
                               0, 0, 600, 300, 0, 0, 0, None)
child = win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.WS_TABSTOP
win32gui.CreateWindow("EDIT", "", child | win32con.WS_BORDER, 20, 20, 400, 30, window, 1, 0, None)
win32gui.CreateWindow("BUTTON", "Select", child, 20, 80, 120, 40, window, 2, 0, None)
win32gui.UpdateWindow(window)
win32gui.PumpMessages()
