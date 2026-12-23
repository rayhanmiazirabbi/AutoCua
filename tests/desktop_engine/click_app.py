"""A disposable window that changes colour when it gets a left button press."""
import win32api
import win32con
import win32gui

colours = [win32api.RGB(255, 255, 255), win32api.RGB(0, 0, 0)]
state = [0]


def proc(hwnd, message, wparam, lparam):
    if message == win32con.WM_LBUTTONDOWN:
        state[0] ^= 1
        win32gui.InvalidateRect(hwnd, None, True)
        return 0
    if message == win32con.WM_ERASEBKGND:
        brush = win32gui.CreateSolidBrush(colours[state[0]])
        win32gui.FillRect(wparam, win32gui.GetClientRect(hwnd), brush)
        win32gui.DeleteObject(brush)
        return 1
    if message == win32con.WM_DESTROY:
        win32gui.PostQuitMessage(0)
        return 0
    return win32gui.DefWindowProc(hwnd, message, wparam, lparam)


wc = win32gui.WNDCLASS()
wc.lpszClassName, wc.lpfnWndProc = "AutoCuaClickTest", proc
win32gui.RegisterClass(wc)
window = win32gui.CreateWindow(wc.lpszClassName, "autocua-bench",
                               win32con.WS_OVERLAPPEDWINDOW | win32con.WS_VISIBLE, 0, 0, 900, 600, 0, 0, 0, None)
win32gui.PumpMessages()
