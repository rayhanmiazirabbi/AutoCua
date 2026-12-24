"""How the user learns of the Agent screen and gets to it: an icon by the clock, a notice, and what a click on them opens.

That is AutoCua Control (autocua_desktop), where it can run: its page of the Agent screens shows this one live, and the user
takes it over there (link.py, hands.py). Where it cannot (AutoCua alone, without the package or pywebview), it is the viewer:
a window of this process's own that shows live what the agent does there, with a button to take the Agent screen over.

Watching changes nothing for the agent: the window shows the film (AgentScreen.pictures in service.py), and no
click or key in it goes to the Agent screen. "Take over" puts the user's real screen, mouse and keyboard on the
Agent screen, as push_screen does (_agent_screen_push in windows/controller/service.py, with its guard and its
white button to hand it back), but the user asks for it, not the agent. The agent waits meanwhile (turns.py).

It lives in the process that has the Agent screen, on a thread of its own, and is reached by nothing but the
mouse: no port, no page. Neither window comes up by itself, not to get between the user's work. An icon by the clock is
there as long as the Agent screen is, whoever started it: its tip says which agent it is and what it does, a click
opens it, a right click offers to close the Agent screen. A silent notice says when an agent starts the
Agent screen, or comes back to one left open. Nothing is closed because it is idle: an agent may have left it open
to go on there later. AUTOCUA_AGENT_SCREEN_VIEWER=1 opens it each time, 0 shows nothing at all.

Closed, the window is only hidden, and costs nothing: `show()` brings it back, and so does, from any terminal,

    python -m AutoCua.agent_screen.windows.viewer
"""
import atexit
import ctypes
import functools
import importlib.util
import io
import logging
import os
import subprocess
import sys
import threading
import time
from ctypes import wintypes

logger = logging.getLogger(__name__)

_CLASS = "AutoCuaAgentScreenViewer"
_TITLE = "Agent Screen (live)"
_TAKE_OVER = 100                    # the button's id (1 would be what Enter presses anywhere in the window)
_CLOSE_IT = 101                     # and the other button's
_WATCH = 102                        # in the icon's menu
_WM_SHOW, _WM_END = 0x8001, 0x8002  # WM_APP + ...: show the window; end it
_WM_ICON = 0x8003                   # something was done with the icon by the clock
_NOTICE_AFTER = 1.5                 # seconds from an agent's start to its notice: what it does is known by then
_AWAY = 600.0                       # an agent heard of again after so many seconds has come back: a notice, too
_LOGO = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, os.pardir, "logo", "logo.png"))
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


class _Icon(ctypes.Structure):
    """NOTIFYICONDATAW."""
    _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT), ("uFlags", wintypes.UINT),
                ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HANDLE), ("szTip", wintypes.WCHAR * 128),
                ("dwState", wintypes.DWORD), ("dwStateMask", wintypes.DWORD), ("szInfo", wintypes.WCHAR * 256),
                ("uVersion", wintypes.UINT), ("szInfoTitle", wintypes.WCHAR * 64), ("dwInfoFlags", wintypes.DWORD),
                ("guidItem", ctypes.c_byte * 16), ("hBalloonIcon", wintypes.HANDLE)]


# Its own copies of the libraries, for its own argument types.
_user32, _gdi32 = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("gdi32")
_shell32 = ctypes.WinDLL("shell32")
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
        (_user32, "PeekMessageW", _B, (ctypes.POINTER(wintypes.MSG), _H, _U, _U, _U)),
        (_user32, "WindowFromPoint", _H, (wintypes.POINT,)),
        (_user32, "GetAncestor", _H, (_H, _U)),
        (_user32, "GetWindowRect", _B, (_H, _RECT)),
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
        (_user32, "RegisterWindowMessageW", _U, (_S,)),
        (_user32, "CreateIconFromResourceEx", _H, (ctypes.c_char_p, wintypes.DWORD, _B, wintypes.DWORD, _I, _I, _U)),
        (_user32, "DestroyIcon", _B, (_H,)),
        (_user32, "LoadIconW", _H, (_H, _H)),
        (_user32, "GetSystemMetrics", _I, (_I,)),
        (_user32, "CreatePopupMenu", _H, ()),
        (_user32, "AppendMenuW", _B, (_H, _U, ctypes.c_size_t, _S)),
        (_user32, "TrackPopupMenu", _I, (_H, _U, _I, _I, _I, _H, _H)),
        (_user32, "DestroyMenu", _B, (_H,)),
        (_user32, "GetCursorPos", _B, (ctypes.POINTER(wintypes.POINT),)),
        (_user32, "MessageBoxW", _I, (_H, _S, _S, _U)),
        (_shell32, "Shell_NotifyIconW", _B, (wintypes.DWORD, ctypes.POINTER(_Icon))),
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


def _long(seconds):
    minutes = int(seconds // 60)
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60} h {minutes % 60} min"


def _doing(told, working):
    """What the agent does, or how long it has done nothing, from turns.told()."""
    who, purpose, doing, quiet = told
    who = who or "The agent"
    if working or quiet < 60:
        return f"{who}: {doing or 'started'}"
    return f"{who} has done nothing for {_long(quiet)}" + (f" (last: {doing})" if doing else "")


def _notice(told, back):
    """(title, text) of the notice that an agent started the Agent screen, or came back to it."""
    who, purpose, doing, _ = told
    title = f"{who or 'An agent'} {'is back on' if back else 'started'} the Agent Screen"
    return title[:63], f"{(purpose or doing or 'It works there, away from your screen')[:200]}\nClick to watch or take over."


def _words(on, whose, problem, doing=""):
    """(what the bar says, what the button says, whether it can be pressed). `doing`: _doing's words."""
    if not on:
        return "The Agent Screen is off", "Take over", False
    if whose == "user":
        return "You have the Agent Screen. Click the white button to hand it back.", "Yours now", False
    if whose == "taking":
        return "Waiting for the agent's current action to end", "Taking over", False
    if problem:
        return problem, "Take over", True
    return doing or ("The agent is working" if whose == "working" else "The agent is not acting right now"), "Take over", True


class _Viewer:
    """The window, on a thread of its own; a second thread fetches the film while the window is on show."""

    def __init__(self, shown=True):
        self.hwnd = self._button = self._close = self._label = self._font = None
        self._shown = shown             # whether the window comes up, or only the icon
        self._icon = None               # the icon by the clock, while it is there
        self._logo = self._taskbar = None
        self._tip = ""                  # what the icon says
        self._screen = None             # the Agent screen the user was told of
        self._tell_at = None            # (when to give the notice, whether the agent came back)
        self._quiet = 0.0
        self._asking = False            # the question before closing the Agent screen is on show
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
        if self._logo:
            _user32.DestroyIcon(self._logo)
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
        self._close = _user32.CreateWindowExW(0, "BUTTON", "Close screen", 0x50010000, 0, 0, 0, 0, self.hwnd, _CLOSE_IT,
                                              instance, None)
        self._taskbar = _user32.RegisterWindowMessageW("TaskbarCreated")        # Explorer started again: its icons are gone
        try:
            self._logo = _logo(_user32.GetSystemMetrics(49) or 16)
        except Exception as e:
            logger.debug("Agent screen: the icon by the clock is Windows' own: %r", e)
        self._lay_out(True)
        self._say()
        _user32.SetTimer(self.hwnd, 1, 250, None)
        if self._shown:
            _user32.ShowWindow(self.hwnd, 4)        # shown, and the user's window keeps the keyboard
        self._look.set()

    def _lay_out(self, font=False):
        scale = (_user32.GetDpiForWindow(self.hwnd) or 96) / 96.0
        if font:
            old, self._font = self._font, _gdi32.CreateFontW(-round(13 * scale), 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0,
                                                             "Segoe UI")
            for part in (self._label, self._button, self._close):
                _user32.SendMessageW(part, 0x0030, self._font, 1)
            if old:
                _gdi32.DeleteObject(old)
        box = wintypes.RECT()
        _user32.GetClientRect(self.hwnd, ctypes.byref(box))
        if box.right <= 0 or box.bottom <= 0:
            return                                  # minimized
        bar, gap, button = round(_BAR * scale), round(8 * scale), round(110 * scale)
        self._room = (box.right, max(1, box.bottom - bar))
        _user32.SetWindowPos(self._label, None, gap * 2, box.bottom - bar + gap, max(1, box.right - button * 2 - gap * 5),
                             bar - gap * 2, 0x0014)
        _user32.SetWindowPos(self._close, None, box.right - button * 2 - gap * 2, box.bottom - bar + gap, button, bar - gap * 2,
                             0x0014)
        _user32.SetWindowPos(self._button, None, box.right - button - gap, box.bottom - bar + gap, button, bar - gap * 2,
                             0x0014)
        _user32.InvalidateRect(self.hwnd, None, True)

    def _say(self):
        from . import service, turns
        one = service.running()
        on, whose, told = one is not None, turns.state(), turns.told()
        doing = _doing(told, whose == "working")
        said = _words(on, whose, self._problem, doing)
        self._by_the_clock(one, told, said[0])
        if not on and self._picture is not None:
            self._picture = None
            _user32.InvalidateRect(self.hwnd, None, False)
        if said != self._said:
            self._said = said
            _user32.SetWindowTextW(self._label, said[0])
            _user32.SetWindowTextW(self._button, said[1])
            _user32.EnableWindow(self._button, said[2])
            _user32.EnableWindow(self._close, said[2])      # not while the user has the screen, either

    # ---- the icon by the clock

    def _by_the_clock(self, one, told, tip):
        """The icon while there is an Agent screen, its tip, and the notice when an agent starts or comes back."""
        if one is None:
            self._screen = self._tell_at = None
            self._no_icon()
            return
        now, was, self._quiet = time.monotonic(), self._quiet, told[3]
        if one is not self._screen:
            self._screen, self._tell_at = one, (now + _NOTICE_AFTER, False)
        elif was >= _AWAY and self._quiet < _AWAY:
            self._tell_at = (now + _NOTICE_AFTER, True)
        tip = f"Agent Screen\n{tip}"[:127]
        if self._icon is None:
            self._icon = _Icon(ctypes.sizeof(_Icon), self.hwnd, 1, 0x87, _WM_ICON,       # MESSAGE, ICON, TIP, SHOWTIP
                               self._logo or _user32.LoadIconW(None, 32512), tip)
            if not _shell32.Shell_NotifyIconW(0, ctypes.byref(self._icon)):
                self._icon = None                   # no taskbar yet: the next tick tries again
                return
            self._icon.uVersion = 4
            _shell32.Shell_NotifyIconW(4, ctypes.byref(self._icon))
            self._tip = tip
        elif tip != self._tip:
            self._tip = self._icon.szTip = tip
            self._icon.uFlags = 0x84
            _shell32.Shell_NotifyIconW(1, ctypes.byref(self._icon))
        if self._tell_at is not None and now >= self._tell_at[0]:
            back, self._tell_at = self._tell_at[1], None
            if not self._shows():                   # who watches knows already
                self._icon.szInfoTitle, self._icon.szInfo = _notice(told, back)
                self._icon.dwInfoFlags = 0x90 | (4 if self._logo else 1)     # no sound, not in quiet hours; the icon itself
                self._icon.hBalloonIcon = None
                self._icon.uFlags = 0x90            # INFO, SHOWTIP
                _shell32.Shell_NotifyIconW(1, ctypes.byref(self._icon))

    def _no_icon(self):
        icon, self._icon = self._icon, None
        if icon is not None:
            _shell32.Shell_NotifyIconW(2, ctypes.byref(icon))

    def _menu(self):
        at, menu = wintypes.POINT(), _user32.CreatePopupMenu()
        off = 0 if self._said and self._said[2] else 1          # MF_GRAYED
        _user32.AppendMenuW(menu, 0, _WATCH, "Watch or take over" if _app() else "Watch live")
        if not _app():
            _user32.AppendMenuW(menu, off, _TAKE_OVER, "Take over")
        _user32.AppendMenuW(menu, 0x800, 0, None)
        _user32.AppendMenuW(menu, off, _CLOSE_IT, "Close Agent Screen...")
        _user32.GetCursorPos(ctypes.byref(at))
        _user32.SetForegroundWindow(self.hwnd)      # or a click beside the menu would not close it
        chosen = _user32.TrackPopupMenu(menu, 0x0182, at.x, at.y, 0, self.hwnd, None)   # RIGHTBUTTON, NONOTIFY, RETURNCMD
        _user32.DestroyMenu(menu)
        if chosen == _WATCH:
            _user32.PostMessageW(self.hwnd, _WM_SHOW, 1, 0)
        elif chosen:
            _user32.PostMessageW(self.hwnd, 0x0111, chosen, 0)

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
                if message == 0x0111 and wparam & 0xFFFF == _CLOSE_IT and wparam >> 16 == 0:
                    if not self._asking:
                        self._asking = True
                        threading.Thread(target=self._close_screen, name="autocua-close", daemon=True).start()
                    return 0
                if message == _WM_ICON:
                    done = lparam & 0xFFFF
                    if done in (0x0400, 0x0401, 0x0405):        # a click, Enter, a click on the notice
                        _user32.PostMessageW(hwnd, _WM_SHOW, 1, 0)
                    elif done == 0x007B:            # a right click
                        self._menu()
                    return 0
                if message == self._taskbar:
                    self._icon = None               # the timer makes a new one
                    return 0
                if message == 0x0010:               # its Close button: hidden, for show() to bring back
                    _user32.ShowWindow(hwnd, 0)
                    return 0
                if message == _WM_SHOW:
                    front = bool(wparam)
                    if _app():
                        threading.Thread(target=open_app, name="autocua-open-app", daemon=True).start()
                        return 0
                    if _user32.IsIconic(hwnd) or not _user32.IsWindowVisible(hwnd):
                        _user32.ShowWindow(hwnd, 9 if front else 4)
                    if front:
                        _user32.SetForegroundWindow(hwnd)
                    self._look.set()
                    return 0
                if message == _WM_END:
                    self._no_icon()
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
        from . import link
        return bool(link.watcher()) or not self._ended and bool(_user32.IsWindowVisible(self.hwnd)) and not _user32.IsIconic(self.hwnd)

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

    def _close_screen(self):
        """The user closes the Agent screen, once they have said yes: what is not saved there is lost."""
        from . import service
        try:
            one = service.running()
            if one is None:
                return
            apps = ", ".join(one.opened()[:8])
            text = ((f"Open there: {apps}.\n\n" if apps else "") + f"{_doing(_told(), False)}.\n\n"
                    "Closing it ends those apps, and what is not saved in them is lost. Close the Agent Screen?")
            # YESNO, ICONWARNING, the second button chosen, in front
            if _user32.MessageBoxW(None, text, "Agent Screen", 0x00010134) != 6 or service.running() is not one:
                return
            logger.info("Agent screen: the user closes it")
            service.stop()
            _user32.ShowWindow(self.hwnd, 0)
        except Exception as e:
            logger.warning("Agent screen: not closed: %r", e)
            self._problem = f"Not closed: {e}"
        finally:
            self._asking = False

    def _take_over(self):
        try:
            take_over()
        except Exception as e:
            logger.warning("Agent screen: not taken over: %r", e)
            self._problem = f"Not taken over: {e}"


@functools.cache
def _app():
    """AutoCua Control's command, where it can run: its own package, and what its window needs."""
    try:
        found = importlib.util.find_spec("autocua_desktop")
        if not found or not importlib.util.find_spec("webview"):
            return None
    except (ImportError, ValueError):
        return None
    start = os.path.join(os.path.dirname(found.origin), "launch.pyw")
    python = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return [python, start] if os.path.isfile(start) and os.path.isfile(python) else None


def open_app():
    """AutoCua Control with this process's Agent screen: the one that is open, or a new one. It is started by a go-between,
    which ends at once: it must not end with this process, or with an agent's run."""
    from . import link
    link.serve()
    _user32.AllowSetForegroundWindow(0xFFFFFFFF)        # after the user's click this process may, and hands that on
    between = ("import subprocess, sys; quiet = subprocess.DEVNULL; "
               "subprocess.Popen(sys.argv[1:], creationflags=0x200, stdin=quiet, stdout=quiet, stderr=quiet)")
    command = [sys.executable, "-I", "-c", between, *_app(), "--screen", str(os.getpid())]
    for flags in (0x08000000 | 0x01000000, 0x08000000):     # no window; and out of this process's job, where allowed
        try:
            subprocess.Popen(command, creationflags=flags, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except PermissionError as e:
            logger.debug("Agent screen: the control app cannot leave this process's job: %r", e)
    raise RuntimeError("AutoCua Control could not be started")


def _told():
    from . import turns
    return turns.told()


def _logo(side):
    """The app's logo as an icon of `side` pixels."""
    from PIL import Image
    out = io.BytesIO()
    with Image.open(_LOGO) as picture:
        picture = picture.convert("RGBA")
        edge = picture.width // 13                  # its empty border
        picture = picture.crop((edge, edge, picture.width - edge, picture.height - edge))
        picture.resize((side, side), Image.Resampling.LANCZOS).save(out, "PNG")
    data = out.getvalue()
    return _user32.CreateIconFromResourceEx(data, len(data), True, 0x00030000, side, side, 0)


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
    """Show the user this process's Agent screen: in AutoCua Control, else in its viewer, made on first use. With `front`
    that also gets the keyboard, where Windows allows it. Gives whether it is there."""
    global _viewer
    if _app():
        wait_by_the_clock()
        open_app()
        return True
    with _viewer_lock:
        if _viewer is None or not _viewer.thread.is_alive():
            _viewer = _Viewer()
        elif _viewer.hwnd:
            _user32.PostMessageW(_viewer.hwnd, _WM_SHOW, int(front), 0)
        return bool(_viewer.hwnd) and not _viewer._ended


def hide():
    """Close the window, as its Close button does: the icon by the clock and the Agent screen stay. Gives whether it was
    there. Only this process's: another one's may be what the user is watching."""
    found = [hwnd for hwnd in _windows(os.getpid()) if _user32.IsWindowVisible(hwnd)]
    for hwnd in found:
        _user32.PostMessageW(hwnd, 0x0010, 0, 0)
    end = time.monotonic() + 2
    while any(_user32.IsWindowVisible(hwnd) for hwnd in found) and time.monotonic() < end:
        time.sleep(0.02)
    return bool(found)


def status():
    """Whether the user can see this process's Agent screen now, in its viewer or in AutoCua Control. `share`: how much of
    that window is on the screen with nothing over it, 0 to 1."""
    from . import link
    hwnd = next((h for h in _windows(os.getpid()) if _user32.IsWindowVisible(h)), None) or link.watcher()
    if hwnd is None:
        return {"open": False}
    if _user32.IsIconic(hwnd):
        return {"open": True, "minimized": True, "share": 0.0}
    box, before = wintypes.RECT(), _user32.SetThreadDpiAwarenessContext(-4)
    try:
        _user32.GetWindowRect(hwnd, ctypes.byref(box))
        points = [wintypes.POINT(box.left + (box.right - box.left) * x // 10, box.top + (box.bottom - box.top) * y // 10)
                  for x in range(1, 10) for y in range(1, 10)]
        seen = sum(_user32.GetAncestor(_user32.WindowFromPoint(point), 2) == hwnd for point in points)
    finally:
        _user32.SetThreadDpiAwarenessContext(before)
    return {"open": True, "minimized": False, "share": round(seen / len(points), 2)}


def _windows(only=None):
    """Every process's viewer on this desktop, or that of the process `only`."""
    hwnd, pid = None, wintypes.DWORD()
    while True:
        hwnd = _user32.FindWindowExW(None, hwnd, _CLASS, None)
        if not hwnd:
            return
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if only in (None, pid.value):
            yield hwnd


def wait_by_the_clock():
    """Only the icon and the notice, without the window; one that is there already stays as it is."""
    global _viewer
    with _viewer_lock:
        if _viewer is None or not _viewer.thread.is_alive():
            _viewer = _Viewer(shown=False)


def _end():
    """At this process's end: no window may call into a Python that is going away."""
    if _viewer is not None and _viewer.hwnd and _viewer.thread.is_alive():
        _user32.PostMessageW(_viewer.hwnd, _WM_END, 0, 0)
        _viewer.thread.join(2)


atexit.register(_end)


def main():
    """Bring back the viewer of every process that has one, hidden or not."""
    found = 0
    for hwnd in _windows():
        pid = wintypes.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        _user32.AllowSetForegroundWindow(pid.value)
        found += bool(_user32.PostMessageW(hwnd, _WM_SHOW, 1, 0))
    print("The viewer is on your screen." if found else
          "No viewer yet: it comes with the Agent Screen (agent_screen_start).")
    return 0 if found else 1


if __name__ == "__main__":
    raise SystemExit(main())
