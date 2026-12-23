"""The Agent screen's viewer: a window on the user's own desktop that shows live what the agent does there, with a
button to take the Agent screen over.

Watching changes nothing for the agent: the window shows the film (AgentScreen.pictures in service.py), and no
click or key in it goes to the Agent screen. "Take over" puts the user's real screen, mouse and keyboard on the
Agent screen, as push_screen does (_agent_screen_push in windows/controller/service.py, with its guard and its
white button to hand it back), but the user asks for it, not the agent. The agent waits meanwhile (turns.py).

It lives in the process that has the Agent screen, on a thread of its own, and is reached by nothing but the
mouse: no port, no page. It opens with the Agent screen when AUTOCUA_AGENT_SCREEN_VIEWER=1 (the MCP server sets
that), without taking the keyboard. Closed, it is only hidden, and costs nothing: `show()` brings it back, and
so does, from any terminal,

    python -m AutoCua.agent_screen.windows.viewer
"""
import atexit
import ctypes
import logging
import threading
from ctypes import wintypes

logger = logging.getLogger(__name__)

_CLASS = "AutoCuaAgentScreenViewer"
_TITLE = "Agent Screen (live)"
_TAKE_OVER = 100                    # the button's id (1 would be what Enter presses anywhere in the window)
_WM_SHOW, _WM_END = 0x8001, 0x8002  # WM_APP + ...: show the window; end it
_BAR = 44                           # the height of the bar under the picture, at 100%
_PATIENCE = 10.0                    # seconds the agent's action going on gets to end before the user has the screen

_WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class _WindowClass(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("style", wintypes.UINT), ("lpfnWndProc", _WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HANDLE),
                ("hIcon", wintypes.HANDLE), ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HANDLE),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR), ("hIconSm", wintypes.HANDLE)]


class _Paint(ctypes.Structure):
    _fields_ = [("hdc", wintypes.HANDLE), ("fErase", wintypes.BOOL), ("rcPaint", wintypes.RECT),
                ("fRestore", wintypes.BOOL), ("fIncUpdate", wintypes.BOOL), ("rgbReserved", ctypes.c_byte * 32)]


# Its own copies of the libraries, for its own argument types.
_user32, _gdi32 = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("gdi32")
_kernel32 = ctypes.WinDLL("kernel32")
_H, _I, _U, _B, _S = wintypes.HANDLE, ctypes.c_int, wintypes.UINT, wintypes.BOOL, wintypes.LPCWSTR
_W, _L, _RECT = wintypes.WPARAM, wintypes.LPARAM, ctypes.POINTER(wintypes.RECT)
for _dll, _name, _gives, _takes in (
        (_user32, "RegisterClassExW", wintypes.ATOM, (ctypes.POINTER(_WindowClass),)),
        (_user32, "UnregisterClassW", _B, (_S, _H)),
        (_user32, "CreateWindowExW", _H, (wintypes.DWORD, _S, _S, wintypes.DWORD, _I, _I, _I, _I, _H, _H, _H, _H)),
        (_user32, "DefWindowProcW", ctypes.c_ssize_t, (_H, _U, _W, _L)),
        (_user32, "DestroyWindow", _B, (_H,)),
        (_user32, "ShowWindow", _B, (_H, _I)),
        (_user32, "IsWindowVisible", _B, (_H,)),
        (_user32, "IsIconic", _B, (_H,)),
        (_user32, "SetForegroundWindow", _B, (_H,)),
        (_user32, "SetWindowPos", _B, (_H, _H, _I, _I, _I, _I, _U)),
        (_user32, "GetClientRect", _B, (_H, _RECT)),
        (_user32, "InvalidateRect", _B, (_H, _RECT, _B)),
        (_user32, "BeginPaint", _H, (_H, ctypes.POINTER(_Paint))),
        (_user32, "EndPaint", _B, (_H, ctypes.POINTER(_Paint))),
        (_user32, "FillRect", _I, (_H, _RECT, _H)),
        (_user32, "SetTimer", ctypes.c_size_t, (_H, ctypes.c_size_t, _U, _H)),
        (_user32, "PostMessageW", _B, (_H, _U, _W, _L)),
        (_user32, "SendMessageW", ctypes.c_ssize_t, (_H, _U, _W, _L)),
        (_user32, "PostQuitMessage", None, (_I,)),
        (_user32, "GetMessageW", _I, (ctypes.POINTER(wintypes.MSG), _H, _U, _U)),
        (_user32, "IsDialogMessageW", _B, (_H, ctypes.POINTER(wintypes.MSG))),
        (_user32, "TranslateMessage", _B, (ctypes.POINTER(wintypes.MSG),)),
        (_user32, "DispatchMessageW", ctypes.c_ssize_t, (ctypes.POINTER(wintypes.MSG),)),
        (_user32, "SetWindowTextW", _B, (_H, _S)),
        (_user32, "EnableWindow", _B, (_H, _B)),
        (_user32, "LoadCursorW", _H, (_H, _H)),
        (_user32, "GetDpiForWindow", _U, (_H,)),
        (_user32, "GetDpiForSystem", _U, ()),
        (_user32, "SystemParametersInfoW", _B, (_U, _U, ctypes.c_void_p, _U)),
        (_user32, "SetThreadDpiAwarenessContext", _H, (_H,)),
        (_user32, "FindWindowExW", _H, (_H, _H, _S, _S)),
        (_user32, "GetWindowThreadProcessId", wintypes.DWORD, (_H, ctypes.POINTER(wintypes.DWORD))),
        (_user32, "AllowSetForegroundWindow", _B, (wintypes.DWORD,)),
        (_gdi32, "CreateFontW", _H, (_I,) * 5 + (wintypes.DWORD,) * 8 + (_S,)),
        (_gdi32, "DeleteObject", _B, (_H,)),
        (_gdi32, "GetStockObject", _H, (_I,)),
        (_gdi32, "SetDIBitsToDevice", _I, (_H, _I, _I, wintypes.DWORD, wintypes.DWORD, _I, _I, _U, _U, ctypes.c_char_p,
                                           ctypes.c_void_p, _U)),
        (_kernel32, "GetModuleHandleW", _H, (_S,)),
):
    _function = getattr(_dll, _name)
    _function.restype, _function.argtypes = _gives, list(_takes)


def _fitted(size, room):
    """The place of a picture of `size` in `room`, as large as it goes with its shape kept, in the middle:
    (left, top, width, height)."""
    scale = min(room[0] / size[0], room[1] / size[1])
    width, height = max(1, int(size[0] * scale)), max(1, int(size[1] * scale))
    return (room[0] - width) // 2, (room[1] - height) // 2, width, height


def _words(on, whose, problem):
    """(what the bar says, what the button says, whether it can be pressed)."""
    if not on:
        return "The Agent Screen is off", "Take over", False
    if whose == "user":
        return "You have the Agent Screen. Click the white button to hand it back.", "Yours now", False
    if whose == "taking":
        return "Waiting for the agent's current action to end", "Taking over", False
    if problem:
        return problem, "Take over", True
    return "The agent is working" if whose == "working" else "The agent is not acting right now", "Take over", True


class _Viewer:
    """The window, on a thread of its own; a second thread fetches the film while the window is on show."""

    def __init__(self):
        self.hwnd = self._button = self._label = self._font = None
        self._room = (1, 1)             # the picture's room in the window, in pixels
        self._picture = None            # what it shows: (pixels, width, height)
        self._said = None               # what the bar and the button say now
        self._problem = ""              # why the last take over did not happen
        self._ended = False
        self._ready = threading.Event()
        self._look = threading.Event()  # the window is on show again, or ends
        self._proc = _WNDPROC(self._message)        # kept: Windows calls it as long as the window is there
        self.thread = threading.Thread(target=self._run, name="autocua-viewer", daemon=True)
        self.thread.start()
        self._ready.wait(10)

    # ---- the window's thread

    def _run(self):
        try:
            self._make()
        except Exception as e:
            logger.warning("Agent screen: the viewer could not be shown: %r", e)
            self._ended = True
            return
        finally:
            self._ready.set()
        threading.Thread(target=self._film, name="autocua-viewer-film", daemon=True).start()
        message = wintypes.MSG()
        while _user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            if not _user32.IsDialogMessageW(self.hwnd, ctypes.byref(message)):      # Tab and Space reach the button
                _user32.TranslateMessage(ctypes.byref(message))
                _user32.DispatchMessageW(ctypes.byref(message))
        self._ended = True
        self._look.set()
        if self._font:
            _gdi32.DeleteObject(self._font)
        _user32.UnregisterClassW(_CLASS, _kernel32.GetModuleHandleW(None))      # it would call this one's _proc

    def _make(self):
        _user32.SetThreadDpiAwarenessContext(-4)
        instance = _kernel32.GetModuleHandleW(None)
        kind = _WindowClass(ctypes.sizeof(_WindowClass), 0x0003, self._proc, 0, 0, instance, None,
                            _user32.LoadCursorW(None, 32512), 16, None, _CLASS, None)       # 16: a button's grey
        if not _user32.RegisterClassExW(ctypes.byref(kind)):
            raise ctypes.WinError(ctypes.get_last_error())
        area = wintypes.RECT()
        _user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(area), 0)      # the main monitor, without its taskbar
        wide = (area.right - area.left) * 2 // 5
        high = wide * 10 // 16
        gap = (_user32.GetDpiForSystem() or 96) // 6
        self.hwnd = _user32.CreateWindowExW(0, _CLASS, _TITLE, 0x02CF0000, area.right - wide - gap,       # WS_OVERLAPPEDWINDOW,
                                            area.bottom - high - gap, wide, high, None, None, instance, None)  # WS_CLIPCHILDREN
        if not self.hwnd:
            error = ctypes.get_last_error()
            _user32.UnregisterClassW(_CLASS, instance)
            raise ctypes.WinError(error)
        self._label = _user32.CreateWindowExW(0, "STATIC", "", 0x50004200, 0, 0, 0, 0, self.hwnd, None, instance, None)
        self._button = _user32.CreateWindowExW(0, "BUTTON", "Take over", 0x50010000, 0, 0, 0, 0, self.hwnd, _TAKE_OVER,
                                               instance, None)
        self._lay_out(True)
        self._say()
        _user32.SetTimer(self.hwnd, 1, 250, None)
        _user32.ShowWindow(self.hwnd, 4)            # shown, and the user's window keeps the keyboard
        self._look.set()

    def _lay_out(self, font=False):
        scale = (_user32.GetDpiForWindow(self.hwnd) or 96) / 96.0
        if font:
            old, self._font = self._font, _gdi32.CreateFontW(-round(13 * scale), 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0,
                                                             "Segoe UI")
            for part in (self._label, self._button):
                _user32.SendMessageW(part, 0x0030, self._font, 1)
            if old:
                _gdi32.DeleteObject(old)
        box = wintypes.RECT()
        _user32.GetClientRect(self.hwnd, ctypes.byref(box))
        if box.right <= 0 or box.bottom <= 0:
            return                                  # minimized
        bar, gap, button = round(_BAR * scale), round(8 * scale), round(110 * scale)
        self._room = (box.right, max(1, box.bottom - bar))
        _user32.SetWindowPos(self._label, None, gap * 2, box.bottom - bar + gap, max(1, box.right - button - gap * 4),
                             bar - gap * 2, 0x0014)
        _user32.SetWindowPos(self._button, None, box.right - button - gap, box.bottom - bar + gap, button, bar - gap * 2,
                             0x0014)
        _user32.InvalidateRect(self.hwnd, None, True)

    def _say(self):
        from . import service, turns
        on = service.running() is not None
        said = _words(on, turns.state(), self._problem)
        if not on and self._picture is not None:
            self._picture = None
            _user32.InvalidateRect(self.hwnd, None, False)
        if said != self._said:
            self._said = said
            _user32.SetWindowTextW(self._label, said[0])
            _user32.SetWindowTextW(self._button, said[1])
            _user32.EnableWindow(self._button, said[2])

    def _draw(self):
        paint = _Paint()
        dc = _user32.BeginPaint(self.hwnd, ctypes.byref(paint))
        black, (wide, high), picture = _gdi32.GetStockObject(4), self._room, self._picture
        x = y = width = height = 0
        if picture is not None:
            pixels, width, height = picture
            x, y = (wide - width) // 2, (high - height) // 2
            header = (ctypes.c_uint32 * 10)(40, width, -height & 0xFFFFFFFF, 1 | 32 << 16)
            _gdi32.SetDIBitsToDevice(dc, x, y, width, height, 0, 0, 0, height, pixels, ctypes.byref(header), 0)
        # Black only around the picture: under it, each new one would flicker.
        for part in ((0, 0, wide, y), (0, y + height, wide, high), (0, y, x, y + height), (x + width, y, wide, y + height)):
            _user32.FillRect(dc, ctypes.byref(wintypes.RECT(*part)), black)
        _user32.EndPaint(self.hwnd, ctypes.byref(paint))

    def _message(self, hwnd, message, wparam, lparam):
        try:
            if self.hwnd == hwnd:                   # not while it is being made
                if message == 0x000F:               # draw yourself
                    self._draw()
                    return 0
                if message == 0x0005 and self._button:      # a new size
                    self._lay_out()
                    return 0
                if message == 0x02E0:               # on a monitor with another scale: Windows gives the new place
                    box = ctypes.cast(lparam, _RECT).contents
                    _user32.SetWindowPos(hwnd, None, box.left, box.top, box.right - box.left, box.bottom - box.top, 0x0014)
                    self._lay_out(True)
                    return 0
                if message == 0x0113:               # the timer
                    self._say()
                    self._look.set()
                    return 0
                if message == 0x0111 and wparam & 0xFFFF == _TAKE_OVER and wparam >> 16 == 0:       # the button
                    self._problem = ""
                    threading.Thread(target=self._take_over, name="autocua-take-over", daemon=True).start()
                    return 0
                if message == 0x0010:               # its Close button: hidden, for show() to bring back
                    _user32.ShowWindow(hwnd, 0)
                    return 0
                if message == _WM_SHOW:
                    front = bool(wparam)
                    if _user32.IsIconic(hwnd) or not _user32.IsWindowVisible(hwnd):
                        _user32.ShowWindow(hwnd, 9 if front else 4)
                    if front:
                        _user32.SetForegroundWindow(hwnd)
                    self._look.set()
                    return 0
                if message == _WM_END:
                    _user32.DestroyWindow(hwnd)
                    return 0
                if message == 0x0002:               # it is gone
                    _user32.PostQuitMessage(0)
                    return 0
        except Exception as e:
            logger.warning("Agent screen: the viewer: %r", e)
        return _user32.DefWindowProcW(hwnd, message, wparam, lparam)

    # ---- its other threads

    def _shows(self):
        return not self._ended and bool(_user32.IsWindowVisible(self.hwnd)) and not _user32.IsIconic(self.hwnd)

    def _film(self):
        """The pictures, while the window is on show: hidden or minimized, nobody watches and none is taken."""
        from PIL import Image

        from . import service
        while not self._ended:
            self._look.clear()
            one = service.running()
            if one is None or not self._shows():
                self._look.wait(1.0)                # the window's timer sets it, too
                continue
            room = self._room
            film = one.pictures(max(room))
            try:
                for picture in film:
                    if not self._shows():
                        break
                    _, _, width, height = _fitted(picture.size, self._room)
                    if (width, height) != picture.size:
                        picture = picture.resize((width, height), Image.Resampling.BILINEAR)
                    self._picture = (picture.tobytes("raw", "BGRX"), width, height)
                    _user32.InvalidateRect(self.hwnd, None, False)
                    if self._room != room:          # a new size: the film comes in that one
                        break
            except Exception as e:
                logger.debug("Agent screen: the viewer's film stopped: %r", e)
                self._look.wait(1.0)
            finally:
                film.close()

    def _take_over(self):
        try:
            take_over()
        except Exception as e:
            logger.warning("Agent screen: not taken over: %r", e)
            self._problem = f"Not taken over: {e}"


def take_over(patience=_PATIENCE):
    """The user takes the Agent screen, and this returns once they have handed it back. An error, with the user
    on their own screen, when it could not be done."""
    from ...windows.controller import service as desk
    from . import service, turns
    if service.running() is None:
        raise RuntimeError("the Agent Screen is off")
    with turns.user_works(patience):
        logger.info("Agent screen: the user takes it over")
        desk._agent_screen_push(service.parked_front())
    logger.info("Agent screen: the user handed it back")


_viewer = None
_viewer_lock = threading.Lock()


def show(front=False):
    """Show this process's viewer, made on first use. With `front` it also gets the keyboard, where Windows
    allows that. Gives whether it is there."""
    global _viewer
    with _viewer_lock:
        if _viewer is None or not _viewer.thread.is_alive():
            _viewer = _Viewer()
        elif _viewer.hwnd:
            _user32.PostMessageW(_viewer.hwnd, _WM_SHOW, int(front), 0)
        return bool(_viewer.hwnd) and not _viewer._ended


def _end():
    """At this process's end: no window may call into a Python that is going away."""
    if _viewer is not None and _viewer.hwnd and _viewer.thread.is_alive():
        _user32.PostMessageW(_viewer.hwnd, _WM_END, 0, 0)
        _viewer.thread.join(2)


atexit.register(_end)


def main():
    """Bring back the viewer of every process that has one, hidden or not."""
    found, hwnd = 0, None
    while True:
        hwnd = _user32.FindWindowExW(None, hwnd, _CLASS, None)
        if not hwnd:
            break
        pid = wintypes.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        _user32.AllowSetForegroundWindow(pid.value)
        found += bool(_user32.PostMessageW(hwnd, _WM_SHOW, 1, 0))
    print("The viewer is on your screen." if found else
          "No viewer yet: it opens with the Agent Screen (agent_screen_start), where AUTOCUA_AGENT_SCREEN_VIEWER=1.")
    return 0 if found else 1


if __name__ == "__main__":
    raise SystemExit(main())
