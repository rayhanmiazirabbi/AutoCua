"""A glow at the edges of the screen while Voice listens. How loud it is travels along them, from the middle of the bottom to the top.

Four windows that no click and no key reaches, each with a picture that has its own transparency (UpdateLayeredWindow)."""

from __future__ import annotations

import ctypes
import time
from ctypes import wintypes

import numpy as np

STRENGTH = {"slight": (0.5, 26, 34), "strong": (0.85, 40, 70)}      # opacity, pixels when it is quiet, and more when it is loud
_COLORS = {     # at the bottom, at the top
    "command": ((86, 132, 255), (190, 96, 255)), "dictation": ((38, 208, 164), (64, 156, 255)), "ask": ((255, 184, 64), (255, 140, 60))}
_AROUND = 0.9                   # seconds from the bottom to the top
_STEP = 1 / 30
_COARSE = 4                     # pixels along an edge that are the same
_STATIC = 0x80000 | 0x20 | 0x08000000 | 0x80 | 0x8       # layered, transparent to the mouse, not activated, no taskbar, on top


class _Blend(ctypes.Structure):
    _fields_ = [("op", ctypes.c_byte), ("flags", ctypes.c_byte), ("alpha", ctypes.c_ubyte), ("format", ctypes.c_byte)]


class _Header(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("width", wintypes.LONG), ("height", wintypes.LONG), ("planes", wintypes.WORD), ("bits", wintypes.WORD),
                ("compression", wintypes.DWORD), ("image", wintypes.DWORD), ("x", wintypes.LONG), ("y", wintypes.LONG), ("used", wintypes.DWORD),
                ("important", wintypes.DWORD)]


def _windows() -> tuple[ctypes.WinDLL, ctypes.WinDLL]:
    user32, gdi32 = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, *[ctypes.c_int] * 4, wintypes.HWND,
                                       wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
    user32.UpdateLayeredWindow.argtypes = [wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT), ctypes.POINTER(wintypes.SIZE), wintypes.HDC,
                                           ctypes.POINTER(wintypes.POINT), wintypes.DWORD, ctypes.POINTER(_Blend), wintypes.DWORD]
    user32.ShowWindow.argtypes, user32.DestroyWindow.argtypes = [wintypes.HWND, ctypes.c_int], [wintypes.HWND]
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, *[ctypes.c_int] * 4, wintypes.UINT]
    user32.SetPropW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.HANDLE]
    user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    gdi32.CreateCompatibleDC.restype, gdi32.CreateCompatibleDC.argtypes = wintypes.HDC, [wintypes.HDC]
    gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    gdi32.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.POINTER(_Header), wintypes.UINT, ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD]
    gdi32.SelectObject.restype, gdi32.SelectObject.argtypes = wintypes.HGDIOBJ, [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.DeleteObject.argtypes, gdi32.DeleteDC.argtypes = [wintypes.HGDIOBJ], [wintypes.HDC]
    return user32, gdi32


class _Edge:
    """One window. `way`: for each column (or row) how far it is from the middle of the bottom, 0 to 1."""

    def __init__(self, user32: ctypes.WinDLL, gdi32: ctypes.WinDLL, side: str, box: tuple[int, int, int, int], way: np.ndarray, seen: bool):
        self.user32, self.gdi32, self.side, self.way = user32, gdi32, side, way
        self.at, self.size = wintypes.POINT(box[0], box[1]), wintypes.SIZE(box[2], box[3])
        self.window = user32.CreateWindowExW(_STATIC, "Static", "AutoCua Voice glow", 0x80000000, *box, None, None, None, None)
        user32.SetPropW(self.window, "AutoCuaControl", 1)       # as the overlay: no agent uses it
        if not seen:
            user32.SetWindowDisplayAffinity(self.window, 0x11)  # screenshots, the agents' too, are without it
        self.dc = gdi32.CreateCompatibleDC(None)
        header, bits = _Header(ctypes.sizeof(_Header), box[2], -box[3], 1, 32), ctypes.c_void_p()
        self.bitmap = gdi32.CreateDIBSection(None, ctypes.byref(header), 0, ctypes.byref(bits), None, 0)
        self.before = gdi32.SelectObject(self.dc, self.bitmap)
        self.pixels = np.ctypeslib.as_array(ctypes.cast(bits, ctypes.POINTER(ctypes.c_uint32)), (box[3], box[2]))
        deep = box[3] if side in ("top", "bottom") else box[2]
        self.away = np.arange(deep, dtype=np.float32)       # from the edge
        if side in ("bottom", "right"):
            self.away = self.away[::-1].copy()

    def draw(self, wide: np.ndarray, color: np.ndarray, opacity: float) -> None:
        """`wide`: how far the glow reaches at each place of `way`; `color`: BGR there."""
        row = self.side in ("top", "bottom")
        shape = np.clip(1 - (self.away[:, None] if row else self.away[None, :]) / (wide[None, :] if row else wide[:, None]), 0, 1)
        alpha = shape * shape * opacity
        made = (alpha * 255).astype(np.uint32) << 24            # premultiplied, in one number for each pixel
        for at in range(3):
            made |= (alpha * (color[None, :, at] if row else color[:, None, at])).astype(np.uint32) << (8 * at)
        if row:
            np.copyto(self.pixels, np.repeat(made, _COARSE, axis=1)[:, :self.pixels.shape[1]])
        else:
            np.copyto(self.pixels, np.repeat(made, _COARSE, axis=0)[:self.pixels.shape[0]])
        blend, zero = _Blend(0, 0, 255, 1), wintypes.POINT(0, 0)
        self.user32.UpdateLayeredWindow(self.window, None, ctypes.byref(self.at), ctypes.byref(self.size), self.dc, ctypes.byref(zero), 0,
                                        ctypes.byref(blend), 2)

    def show(self, on: bool) -> None:
        if on:
            self.user32.SetWindowPos(self.window, wintypes.HWND(-1), 0, 0, 0, 0, 0x1 | 0x2 | 0x10 | 0x40)
        else:
            self.user32.ShowWindow(self.window, 0)

    def close(self) -> None:
        self.user32.DestroyWindow(self.window)
        self.gdi32.SelectObject(self.dc, self.before)
        self.gdi32.DeleteObject(self.bitmap)
        self.gdi32.DeleteDC(self.dc)


class Glow:
    """All on the thread that has made it, which must handle the messages of its windows, as tkinter does."""

    def __init__(self, how: str = "slight", scale: float = 1.0, seen: bool = False):
        """`seen`: also in screenshots, to look at it."""
        self.opacity, quiet, loud = STRENGTH[how]
        self.quiet, self.loud, self.seen = quiet * scale, loud * scale, seen
        self.user32, self.gdi32 = _windows()
        self.edges: list[_Edge] = []
        self.box: tuple[int, int, int, int] | None = None
        self.kind, self.level, self.shown = "command", 0.0, 0.0
        self.wanted = False
        self._levels = np.zeros(int(_AROUND / _STEP) + 2, np.float32)      # the last ones, the newest first
        still = ctypes.c_int(1)
        self.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(still), 0)       # "animation effects" in Windows' settings
        self.moves = bool(still.value)

    @property
    def on(self) -> bool:
        return self.wanted or self.shown > 0

    def start(self, box: tuple[int, int, int, int], kind: str) -> None:
        """Around the monitor `box`: left, top, right, bottom."""
        self.kind, self.wanted = kind, True
        if box != self.box:
            self._close()
            self._make(box)
        if self.shown == 0:
            self._levels[:] = 0
            self._draw()
            for edge in self.edges:
                edge.show(True)

    def hear(self, level: float) -> None:
        # Speech is some 0.02 to 0.4 of full scale; what the ear takes for half as loud is much less than half.
        self.level = min(1.0, max(0.0, level - 0.004) ** 0.5 * 1.5)

    def stop(self) -> None:
        """It fades."""
        self.wanted, self.level = False, 0.0

    def step(self) -> None:
        """The next picture, some thirty times a second while it is `on`."""
        self.shown = min(1.0, self.shown + 0.12) if self.wanted else max(0.0, self.shown - 0.1)
        self._levels[1:] = self._levels[:-1]
        before = self._levels[1]
        self._levels[0] = before + (self.level - before) * (0.6 if self.level > before else 0.18)       # up at once, down slowly
        if self.shown == 0:
            for edge in self.edges:
                edge.show(False)
        else:
            self._draw()

    def _draw(self) -> None:
        now, (low, high) = time.monotonic(), (np.array(color[::-1], np.float32) for color in _COLORS[self.kind])
        for edge in self.edges:
            way = edge.way
            if self.moves:
                loud = np.interp(way * (len(self._levels) - 2), np.arange(len(self._levels)), self._levels) * (1 - 0.35 * way)
                wave = 1 + 0.16 * np.sin(way * 21 - now * 2.2) + 0.1 * np.sin(way * 47 + now * 3.1)
            else:
                loud, wave = np.full(len(way), self._levels[0]), 1.0
            wide = np.maximum((self.quiet + self.loud * loud) * wave, 1.0).astype(np.float32)
            edge.draw(wide, (low + (high - low) * way[:, None]).astype(np.float32), self.opacity * self.shown * (0.7 + 0.3 * float(self._levels[0])))

    def _make(self, box: tuple[int, int, int, int]) -> None:
        left, top, right, bottom = self.box = box
        wide, high = right - left, bottom - top
        deep = min(int((self.quiet + self.loud) * 1.26) + 1, wide // 3, high // 3)
        around = wide / 2 + high + wide / 2         # from the middle of the bottom to that of the top
        xs, ys = np.arange(0, wide, _COARSE, dtype=np.float32), np.arange(0, high, _COARSE, dtype=np.float32)
        aside = np.abs(xs - wide / 2)
        for side, place, way in (("bottom", (left, bottom - deep, wide, deep), aside / around),
                                 ("top", (left, top, wide, deep), 1 - aside / around),
                                 ("left", (left, top, deep, high), (wide / 2 + high - ys) / around),
                                 ("right", (right - deep, top, deep, high), (wide / 2 + high - ys) / around)):
            self.edges.append(_Edge(self.user32, self.gdi32, side, place, way, self.seen))

    def _close(self) -> None:
        for edge in self.edges:
            edge.close()
        self.edges = []

    def close(self) -> None:
        self._close()
        self.wanted, self.shown, self.box = False, 0.0, None
