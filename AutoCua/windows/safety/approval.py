"""AutoCua's question to the user: may the agent do this?

ask() shows it in a process of its own (this file, run by itself) and waits. Only a hand on a real mouse answers it: the
window has no buttons a program could press, takes no messages and no keys as an answer, and drops clicks that programs
make (SendInput marks them so). The guard refuses an agent's click on it besides. The price: it cannot be answered through
remote control programs, which click the same way. No answer in time is a no.

Question shows an agent's own question in the same way, with the agent's answers as buttons. It is at the top of the screen
and says who asks: it cannot be taken for the one above, and its answer allows nothing."""
import ctypes
import json
import os
import subprocess
import sys
import threading
import time
from ctypes import wintypes

CLASS = "AutoCuaQuestion"
WAIT = 45                   # seconds, short of an MCP client's timeout
SAYS = {10: "once", 11: "always"}
_BUTTONS = (("Allow once", 10), ("Always allow", 11), ("Don't allow", 12))
_OWN = 20                   # the code of the first of an agent's own choices
_EARLY = 0.7                # seconds in which a click was meant for what was there before
_one = threading.Lock()


def ask(what, wait=WAIT):
    """ "once", "always", or "" for no. One question at a time."""
    if not _one.acquire(timeout=wait):
        return ""
    try:
        done = subprocess.run([sys.executable, "-I", os.path.abspath(__file__), json.dumps({"what": what, "wait": wait})],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=wait + 15, creationflags=0x08000000)
        return SAYS.get(done.returncode, "")
    except (OSError, subprocess.SubprocessError):
        return ""
    finally:
        _one.release()


class Question:
    """An agent's question on the user's screen, with `choices` and "Not now" to answer it. It waits for nobody: look at
    `answer`. It goes with an answer, after `stays` seconds, and when the user stops everything."""

    def __init__(self, who, text, choices, stays):
        self.choices, self.ended = [*choices, None], threading.Event()
        self.answer = self.why = None           # why there is no answer: "not now", "no answer", "stopped" or "failed"
        self._shown = subprocess.Popen(
            [sys.executable, "-I", os.path.abspath(__file__),
             json.dumps({"what": text, "wait": stays, "title": f"{who or 'The agent'} asks", "choices": [*choices, "Not now"]})],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000)
        threading.Thread(target=self._watch, name="autocua-question", daemon=True).start()

    def _watch(self):
        from . import state

        while True:
            try:
                code = self._shown.wait(0.25)
                break
            except subprocess.TimeoutExpired:
                if state.stopped():
                    self.why = "stopped"
                    self._shown.kill()
        if self.why is None:
            number = code - _OWN
            if 0 <= number < len(self.choices):
                self.answer = self.choices[number]
                self.why = "not now" if self.answer is None else None
            else:
                self.why = "no answer" if code == 0 else "failed"
        self.ended.set()

    def close(self):
        if self._shown.poll() is None:
            self.why = "closed"
            self._shown.kill()


class Press:
    """Which button a real mouse pressed: down and up again on the same one."""

    def __init__(self, button_at, since):
        self.button_at, self.since, self.down = button_at, since, None

    def event(self, message, at, injected, now):
        """The answer's code, or None."""
        if injected or now - self.since < _EARLY:
            return None
        if message == 0x0201:                       # WM_LBUTTONDOWN
            self.down = self.button_at(*at)
        elif message == 0x0202:                     # WM_LBUTTONUP
            down, self.down = self.down, None
            if down is not None and down == self.button_at(*at):
                return down
        return None


def _show(what, wait, asks="Allow AutoCua's agent to do this?", choices=None):
    user32, gdi32 = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("gdi32")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    H, U, I, L, W = wintypes.HANDLE, wintypes.UINT, ctypes.c_int, wintypes.LPARAM, wintypes.WPARAM
    PROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, H, U, W, L)
    HOOK = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, I, W, L)

    class Class(ctypes.Structure):
        _fields_ = [("size", U), ("style", U), ("proc", PROC), ("a", I), ("b", I), ("instance", H), ("icon", H), ("cursor", H),
                    ("back", H), ("menu", wintypes.LPCWSTR), ("name", wintypes.LPCWSTR), ("small", H)]

    class Paint(ctypes.Structure):
        _fields_ = [("dc", H), ("erase", wintypes.BOOL), ("rect", wintypes.RECT), ("c", wintypes.BOOL), ("d", wintypes.BOOL),
                    ("e", ctypes.c_byte * 32)]

    class Mouse(ctypes.Structure):
        _fields_ = [("pt", wintypes.POINT), ("data", wintypes.DWORD), ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("extra", ctypes.c_size_t)]

    RECT = ctypes.POINTER(wintypes.RECT)
    for dll, name, gives, takes in (
            (kernel32, "GetModuleHandleW", H, (wintypes.LPCWSTR,)),
            (user32, "RegisterClassExW", wintypes.ATOM, (ctypes.POINTER(Class),)),
            (user32, "CreateWindowExW", H, (wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, I, I, I, I, H, H, H, H)),
            (user32, "DefWindowProcW", ctypes.c_ssize_t, (H, U, W, L)),
            (user32, "ShowWindow", wintypes.BOOL, (H, I)),
            (user32, "SetWindowPos", wintypes.BOOL, (H, H, I, I, I, I, U)),
            (user32, "BeginPaint", H, (H, ctypes.POINTER(Paint))),
            (user32, "EndPaint", wintypes.BOOL, (H, ctypes.POINTER(Paint))),
            (user32, "FillRect", I, (H, RECT, H)),
            (user32, "DrawTextW", I, (H, wintypes.LPCWSTR, I, RECT, U)),
            (user32, "GetDC", H, (H,)),
            (user32, "ReleaseDC", I, (H, H)),
            (user32, "SetTimer", ctypes.c_size_t, (H, ctypes.c_size_t, U, H)),
            (user32, "InvalidateRect", wintypes.BOOL, (H, RECT, wintypes.BOOL)),
            (user32, "GetMessageW", I, (ctypes.POINTER(wintypes.MSG), H, U, U)),
            (user32, "DispatchMessageW", ctypes.c_ssize_t, (ctypes.POINTER(wintypes.MSG),)),
            (user32, "PostQuitMessage", None, (I,)),
            (user32, "SetWindowsHookExW", H, (I, HOOK, H, wintypes.DWORD)),
            (user32, "CallNextHookEx", ctypes.c_ssize_t, (H, I, W, L)),
            (user32, "WindowFromPoint", H, (wintypes.POINT,)),
            (user32, "LoadCursorW", H, (H, H)),
            (user32, "GetDpiForSystem", U, ()),
            (user32, "SetProcessDpiAwarenessContext", wintypes.BOOL, (H,)),
            (user32, "SystemParametersInfoW", wintypes.BOOL, (U, U, ctypes.c_void_p, U)),
            (gdi32, "CreateFontW", H, (I,) * 5 + (wintypes.DWORD,) * 8 + (wintypes.LPCWSTR,)),
            (gdi32, "CreateSolidBrush", H, (wintypes.DWORD,)),
            (gdi32, "SelectObject", H, (H, H)),
            (gdi32, "SetTextColor", wintypes.DWORD, (H, wintypes.DWORD)),
            (gdi32, "SetBkMode", I, (H, I)),
    ):
        function = getattr(dll, name)
        function.restype, function.argtypes = gives, list(takes)

    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    scale = user32.GetDpiForSystem() / 96
    px = lambda n: round(n * scale)
    font = lambda size, weight: gdi32.CreateFontW(-px(size), 0, 0, 0, weight, 0, 0, 0, 1, 0, 0, 5, 0, "Segoe UI")
    title, plain = font(17, 600), font(14, 400)
    WORDS = 0x0810 | 0x2000                         # DT_WORDBREAK, DT_NOPREFIX, DT_EDITCONTROL: long paths break, too
    wide, gap = px(440), px(16)
    room = wintypes.RECT(0, 0, wide - 2 * gap, 0)
    dc = user32.GetDC(None)
    gdi32.SelectObject(dc, plain)
    user32.DrawTextW(dc, what, -1, ctypes.byref(room), WORDS | 0x0400)      # DT_CALCRECT
    user32.ReleaseDC(None, dc)
    text_high = min(room.bottom, px(200))
    buttons = [(name, _OWN + n) for n, name in enumerate(choices)] if choices else _BUTTONS
    rows = len(buttons) if choices else 1           # an agent's choices can be long: one below the other
    high = gap + px(26) + px(8) + text_high + gap + rows * px(36) + (rows - 1) * px(6) + px(8) + px(20) + px(8)
    area = wintypes.RECT()
    user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(area), 0)
    left, top = area.right - wide - gap, area.top + gap if choices else area.bottom - high - gap
    each = (wide - 4 * gap) // 3
    row = gap + px(26) + px(8) + text_high + gap
    boxes = [(gap + n * (each + gap), row, gap + n * (each + gap) + each, row + px(36)) for n in range(3)]
    if choices:
        boxes = [(gap, row + n * px(42), wide - gap, row + n * px(42) + px(36)) for n in range(rows)]
    began, answer = time.monotonic(), [0]

    def button_at(x, y):
        if user32.WindowFromPoint(wintypes.POINT(x, y)) != hwnd:
            return None                             # another window lies over it
        return next((code for box, (_, code) in zip(boxes, buttons)
                     if box[0] <= x - left < box[2] and box[1] <= y - top < box[3]), None)

    def paint():
        ps = Paint()
        dc = user32.BeginPaint(hwnd, ctypes.byref(ps))

        def fill(box, colour):
            brush = gdi32.CreateSolidBrush(colour)
            user32.FillRect(dc, ctypes.byref(wintypes.RECT(*box)), brush)
            gdi32.DeleteObject(brush)

        def write(text, box, how, with_font, colour):
            gdi32.SelectObject(dc, with_font)
            gdi32.SetTextColor(dc, colour)
            user32.DrawTextW(dc, text, -1, ctypes.byref(wintypes.RECT(*box)), how)

        gdi32.SetBkMode(dc, 1)
        fill((0, 0, wide, high), 0x2B2B2B)
        write(asks, (gap, gap, wide - gap, gap + px(26)), 0, title, 0xFFFFFF)
        write(what, (gap, gap + px(34), wide - gap, gap + px(34) + text_high), WORDS, plain, 0xE0E0E0)
        for box, (name, code) in zip(boxes, buttons):
            fill(box, 0x8A5A2B if code == 12 else 0x4A4A4A)
            write(name, (box[0] + px(6), box[1], box[2] - px(6), box[3]), 0x8825, plain, 0xFFFFFF)   # centred, one line, cut with ...
        left_over = max(0, round(wait - (time.monotonic() - began)))
        write(f"Click with your mouse. It goes away in {left_over // 60}:{left_over % 60:02}." if choices else
              f"Click with your mouse. No answer in {left_over} s means no.",
              (gap, high - px(28), wide - gap, high - px(4)), 0, plain, 0xA0A0A0)
        user32.EndPaint(hwnd, ctypes.byref(ps))

    def message(window, number, wparam, lparam):
        if number == 0x000F:                        # WM_PAINT
            paint()
            return 0
        if number == 0x0014:                        # WM_ERASEBKGND: paint() fills it all
            return 1
        if number == 0x0021:                        # WM_MOUSEACTIVATE: the user's window keeps the keyboard
            return 3
        if number == 0x0113:                        # WM_TIMER
            if time.monotonic() - began >= wait:
                user32.PostQuitMessage(0)
            user32.SetWindowPos(window, ctypes.c_void_p(-1), 0, 0, 0, 0, 0x0013)
            user32.InvalidateRect(window, None, False)
            return 0
        if number == 0x0010:                        # WM_CLOSE: nobody closes it but its answer and its time
            return 0
        return user32.DefWindowProcW(window, number, wparam, lparam)

    gdi32.DeleteObject.argtypes = [H]
    instance, proc = kernel32.GetModuleHandleW(None), PROC(message)
    user32.RegisterClassExW(ctypes.byref(Class(ctypes.sizeof(Class), 0, proc, 0, 0, instance, None,
                                               user32.LoadCursorW(None, 32512), None, None, CLASS, None)))
    hwnd = user32.CreateWindowExW(0x08000088, CLASS, "AutoCua asks", 0x80000000, left, top, wide, high, None, None, instance, None)
    if not hwnd:                                    # NOACTIVATE, TOOLWINDOW, TOPMOST; a popup
        return 1
    press = Press(button_at, began)

    def mouse(code, wparam, lparam):
        if code == 0:
            told = ctypes.cast(lparam, ctypes.POINTER(Mouse)).contents
            injected = bool(told.flags & 0x03)      # by a program, or by one with fewer rights
            if injected and wparam != 0x0200 and user32.WindowFromPoint(told.pt) == hwnd:
                return 1                            # it never arrives
            said = press.event(wparam, (told.pt.x, told.pt.y), injected, time.monotonic())
            if said is not None:
                answer[0] = said
                user32.PostQuitMessage(0)
        return user32.CallNextHookEx(None, code, wparam, lparam)

    hook = HOOK(mouse)
    if not user32.SetWindowsHookExW(14, hook, instance, 0):         # WH_MOUSE_LL
        return 1
    user32.ShowWindow(hwnd, 4)
    user32.SetTimer(hwnd, 1, 500, None)
    waiting = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(waiting), None, 0, 0) > 0:
        user32.DispatchMessageW(ctypes.byref(waiting))
    return answer[0]


if __name__ == "__main__":
    told = json.loads(sys.argv[1])
    sys.exit(_show(told["what"], told["wait"], told["title"], told["choices"]) if told.get("choices") else _show(told["what"], told["wait"]))
