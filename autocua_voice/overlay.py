"""What is heard, at the bottom of the screen. It never takes the keyboard or a click from another program."""

from __future__ import annotations

import ctypes
import logging
import queue
import tkinter as tk
from ctypes import wintypes
from tkinter import font as fonts

from .glow import Glow
from .listener import Shown

logger = logging.getLogger("autocua_voice")

_BACK, _TEXT, _DIM, _QUIET = "#15171a", "#f4f3ee", "#9aa0a6", "#3a3e44"
_DOT = {"opening": "#d6a531", "listening": "#e5534b", "ask": "#d6a531", "done": "#3fb68b", "told": "#3fb68b", "error": "#e5534b"}
_STAYS = {"done": 2500, "told": 5000, "nothing": 1500, "error": 6000, "cancelled": 0}         # ms
_SAYS = {"opening": "Opening the microphone", "listening": "Listening"}


class _Monitor(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("whole", wintypes.RECT), ("work", wintypes.RECT), ("flags", wintypes.DWORD)]


class Overlay:
    def __init__(self, glow: str = "off", seen: bool = False) -> None:
        """`glow`: of the edges of the screen, see glow.py. `seen`: in screenshots, too."""
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except OSError:
            pass                            # it is set already
        self.root = root = tk.Tk()
        self.scale = scale = root.winfo_fpixels("1i") / 96
        self._given: queue.SimpleQueue[Shown | None] = queue.SimpleQueue()
        self._hide_at: str | None = None
        self.visible = False
        self.state = ""
        root.title("AutoCua Voice")
        root.overrideredirect(True)
        root.configure(bg=_BACK)
        # Shown by its opacity and not by mapping it, which would activate it.
        root.attributes("-alpha", 0.0, "-topmost", True)
        self.wide = int(640 * scale)
        body = tk.Frame(root, bg=_BACK, padx=int(18 * scale), pady=int(14 * scale))
        body.pack(fill="both", expand=True)
        self.dot = tk.Canvas(body, width=int(14 * scale), height=int(26 * scale), bg=_BACK, highlightthickness=0)
        self.dot.pack(side="left", anchor="n", padx=(0, int(12 * scale)))
        self.text = tk.Text(body, bg=_BACK, fg=_TEXT, bd=0, highlightthickness=0, wrap="word", height=1, cursor="arrow",
                            font=fonts.Font(family="Segoe UI", size=14))
        self.text.pack(side="left", fill="both", expand=True)
        self.text.tag_configure("dim", foreground=_DIM)
        root.update_idletasks()
        user32 = ctypes.windll.user32
        user32.GetAncestor.restype, user32.GetAncestor.argtypes = wintypes.HWND, [wintypes.HWND, wintypes.UINT]
        user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        user32.SetPropW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.HANDLE]
        self.handle = user32.GetAncestor(root.winfo_id(), 2)
        # layered, transparent to the mouse, not activated, not in the taskbar
        user32.SetWindowLongPtrW(self.handle, -20, user32.GetWindowLongPtrW(self.handle, -20) | 0x80000 | 0x20 | 0x08000000 | 0x80)
        user32.SetPropW(self.handle, "AutoCuaControl", 1)       # AutoCua/windows/safety/guard.py: no agent uses it
        self.glow = Glow(glow, scale, seen) if glow != "off" else None
        root.after(30, self._look)

    def show(self, what: Shown) -> None:
        """From any thread."""
        self._given.put(what)

    def close(self) -> None:
        self._given.put(None)

    def run(self) -> None:
        self.root.mainloop()

    def _look(self) -> None:
        latest = None
        while not self._given.empty():
            latest = self._given.get()
            if latest is None:
                if self.glow:
                    self.glow.close()
                self.root.destroy()
                return
        if latest is not None:
            self._draw(latest)
            if self.glow:
                self._light(latest)
        self.root.after(30, self._look)

    def _light(self, what: Shown) -> None:
        glow, was = self.glow, self.glow.on
        if what.state in ("listening", "ask"):
            try:
                if not glow.wanted:
                    whole = self._monitor().whole
                    glow.start((whole.left, whole.top, whole.right, whole.bottom), "command")
                glow.kind = "ask" if what.state == "ask" else "dictation" if what.typing else "command"
                glow.hear(what.level)
            except Exception:               # listening goes on without it
                logger.exception("the glow")
                self.glow = None
                return
        elif what.state != "opening":
            glow.stop()
        if glow.on and not was:
            self._shine()

    def _shine(self) -> None:
        if self.glow and self.glow.on:
            try:
                self.glow.step()
            except Exception:
                logger.exception("the glow")
                self.glow.close()
                self.glow = None
                return
            self.root.after(33, self._shine)

    def _draw(self, what: Shown) -> None:
        if self._hide_at:
            self.root.after_cancel(self._hide_at)
            self._hide_at = None
        self.state = what.state
        if what.idle and self.glow:         # the edges tell that it listens, and what is under the overlay can be seen
            if self.visible:
                self._hide()
            return
        text = self.text
        text.configure(state="normal")
        text.delete("1.0", "end")
        if what.final and what.note.strip():
            text.insert("end", what.final)
            text.insert("end", "\n" + what.note, "dim")
        elif what.note.strip() or not (what.final or what.open):
            text.insert("end", what.note or _SAYS.get(what.state, ""), "dim")
        else:
            text.insert("end", what.final)
            text.insert("end", (" " if what.final and what.open else "") + what.open, "dim")
        text.configure(state="disabled")
        size = int(14 * self.scale)
        self.dot.delete("all")
        loud = min(1.0, what.level * 4) if what.state == "listening" else 0.4
        r, x, y = size * (0.28 + 0.22 * loud), size / 2, 13 * self.scale
        self.dot.create_oval(x - r, y - r, x + r, y + r, fill=_DOT.get(what.state, _QUIET), outline="")
        if not self.visible and what.state in _STAYS and _STAYS[what.state] == 0:
            return
        self._place()
        if what.state in _STAYS:
            self._hide_at = self.root.after(_STAYS[what.state], self._hide)

    def _monitor(self) -> _Monitor:
        """The one with the mouse."""
        at, info = wintypes.POINT(), _Monitor(ctypes.sizeof(_Monitor))
        user32 = ctypes.windll.user32
        user32.MonitorFromPoint.restype, user32.MonitorFromPoint.argtypes = wintypes.HMONITOR, [wintypes.POINT, wintypes.DWORD]
        user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_Monitor)]
        user32.GetCursorPos(ctypes.byref(at))
        user32.GetMonitorInfoW(user32.MonitorFromPoint(at, 2), ctypes.byref(info))
        return info

    def _place(self) -> None:
        """At the bottom of the monitor with the mouse, as high as the text needs, up to six lines: then its end is seen."""
        root = self.root
        if not self.visible:
            info = self._monitor()
            self.work = info.work
            root.geometry(f"{self.wide}x{int(60 * self.scale)}+{self._left()}+{info.work.bottom - int(100 * self.scale)}")
            root.update_idletasks()
        lines = self.text.count("1.0", "end", "displaylines")
        lines = max(1, min(6, lines[0] if isinstance(lines, tuple) else lines or 1))
        self.text.configure(height=lines)
        self.text.see("end")
        root.update_idletasks()
        high = root.winfo_reqheight()
        root.geometry(f"{self.wide}x{high}+{self._left()}+{self.work.bottom - high - int(40 * self.scale)}")
        if not self.visible:
            self.visible = True
            root.attributes("-topmost", True, "-alpha", 0.96)

    def _left(self) -> int:
        return (self.work.left + self.work.right - self.wide) // 2

    def _hide(self) -> None:
        self._hide_at, self.visible = None, False
        self.root.attributes("-alpha", 0.0)
