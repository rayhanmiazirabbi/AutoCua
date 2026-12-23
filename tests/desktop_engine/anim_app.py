"""A disposable window that shows its frame number, for proving that captured frames are new ones.

    anim_app.py X Y [--still] [--seconds N]

320x160, no frame, on top, never takes the focus. The top row is 16 squares of 16 pixels: the frame number in
binary, white for 1. The square under it changes between red and green with each left button press (posted to
it: the mouse is not needed). A bar moves below. --still: it is drawn again only after a press.
It prints its handle, then "END frames seconds".
"""
import ctypes
import sys
import time

import win32api
import win32con
import win32gui

WIDTH, HEIGHT, CELL, BITS = 320, 160, 16, 16


def read_number(pixel):
    """The frame number from `pixel(x, y)` -> (r, g, b), the window's own places."""
    return sum(1 << i for i in range(BITS) if pixel(i * CELL + CELL // 2, CELL // 2)[1] > 127)


def read_pressed(pixel):
    return pixel(CELL, CELL + CELL)[1] > 127        # green


def main():
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    still, state = "--still" in sys.argv, {"frame": 0, "pressed": False, "open": True}
    seconds = float(sys.argv[sys.argv.index("--seconds") + 1]) if "--seconds" in sys.argv else 60.0

    def draw(hwnd):
        screen = win32gui.GetDC(hwnd)
        dc = win32gui.CreateCompatibleDC(screen)
        picture = win32gui.CreateCompatibleBitmap(screen, WIDTH, HEIGHT)
        before = win32gui.SelectObject(dc, picture)

        def fill(left, top, right, bottom, colour):
            brush = win32gui.CreateSolidBrush(colour)
            win32gui.FillRect(dc, (left, top, right, bottom), brush)
            win32gui.DeleteObject(brush)

        fill(0, 0, WIDTH, HEIGHT, win32api.RGB(40, 40, 60))
        for i in range(BITS):
            fill(i * CELL, 0, (i + 1) * CELL, CELL, win32api.RGB(*(255,) * 3) if state["frame"] >> i & 1 else 0)
        fill(0, CELL, CELL * 2, CELL * 3, win32api.RGB(0, 200, 0) if state["pressed"] else win32api.RGB(200, 0, 0))
        at = state["frame"] * 4 % WIDTH
        fill(at, 80, at + 24, 150, win32api.RGB(230, 180, 40))
        win32gui.BitBlt(screen, 0, 0, WIDTH, HEIGHT, dc, 0, 0, win32con.SRCCOPY)
        win32gui.SelectObject(dc, before)
        win32gui.DeleteObject(picture)
        win32gui.DeleteDC(dc)
        win32gui.ReleaseDC(hwnd, screen)

    def proc(hwnd, message, wparam, lparam):
        if message == win32con.WM_LBUTTONDOWN:
            state["pressed"] = not state["pressed"]
            state["frame"] += still
            draw(hwnd)
            return 0
        if message == win32con.WM_MOUSEACTIVATE:
            return 3                    # MA_NOACTIVATE
        if message == win32con.WM_CLOSE:
            state["open"] = False
            return 0
        return win32gui.DefWindowProc(hwnd, message, wparam, lparam)

    wc = win32gui.WNDCLASS()
    wc.lpszClassName, wc.lpfnWndProc = "AutoCuaAnimation", proc
    win32gui.RegisterClass(wc)
    hwnd = win32gui.CreateWindowEx(win32con.WS_EX_TOPMOST | win32con.WS_EX_NOACTIVATE | win32con.WS_EX_TOOLWINDOW,
                                   wc.lpszClassName, "autocua-animation", win32con.WS_POPUP, int(sys.argv[1]),
                                   int(sys.argv[2]), WIDTH, HEIGHT, 0, 0, 0, None)
    win32gui.ShowWindow(hwnd, win32con.SW_SHOWNOACTIVATE)
    draw(hwnd)
    print(int(hwnd), flush=True)
    start = time.perf_counter()
    while state["open"] and time.perf_counter() - start < seconds:
        win32gui.PumpWaitingMessages()
        if still:
            ctypes.windll.user32.MsgWaitForMultipleObjects(0, None, False, 50, 0x04FF)
        else:
            state["frame"] = (state["frame"] + 1) & 0xFFFF
            draw(hwnd)
            ctypes.windll.dwmapi.DwmFlush()         # until the screen has shown it
    print("END", state["frame"], round(time.perf_counter() - start, 3), flush=True)


if __name__ == "__main__":
    main()
