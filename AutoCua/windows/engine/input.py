"""The mouse and the keyboard of the user's desktop, by Windows' own SendInput.

Places are real pixels of the whole desktop: the primary monitor's top left is (0, 0), and a monitor left of
it has negative ones. Nothing here waits, except where a pace is asked for. What Windows refuses (a window of
an elevated program, the lock screen) raises OSError; the callers then try the kernel driver.
"""
import ctypes
import time
from ctypes import wintypes

from .monitors import physical_pixels

_user32 = ctypes.WinDLL("user32", use_last_error=True)

_MOVE, _WHEEL, _HWHEEL = 0x0001, 0x0800, 0x1000
_BUTTONS = {"left": (0x0002, 0x0004), "right": (0x0008, 0x0010), "middle": (0x0020, 0x0040)}
_EXTENDED, _KEYUP, _UNICODE, _SCANCODE = 0x0001, 0x0002, 0x0004, 0x0008
_SHIFT, _CTRL, _ALT = 0x10, 0x11, 0x12
WHEEL_NOTCH = 120


class _Mouse(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("data", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


class _Key(ctypes.Structure):
    _fields_ = [("vk", wintypes.WORD), ("scan", wintypes.WORD), ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("extra", ctypes.c_size_t)]


class _Either(ctypes.Union):
    _fields_ = [("mouse", _Mouse), ("key", _Key)]


class Input(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _Either)]


_user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(Input), ctypes.c_int]
_user32.SendInput.restype = wintypes.UINT
_user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
_user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
_user32.VkKeyScanW.argtypes = [wintypes.WCHAR]
_user32.VkKeyScanW.restype = ctypes.c_short
_user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]


def _send(inputs):
    """All of them in one call: no other program's input comes in between."""
    array = (Input * len(inputs))(*inputs)
    if _user32.SendInput(len(inputs), array, ctypes.sizeof(Input)) != len(inputs):
        raise OSError(f"SendInput was refused: {ctypes.FormatError(ctypes.get_last_error())}")


def _mouse(flags, data=0):
    return Input(0, _Either(mouse=_Mouse(data=data & 0xFFFFFFFF, flags=flags)))


def _key(vk, up=False):
    # The extended keys, as they are told apart from the number pad's: arrows, Home..Delete, right Ctrl and Alt, Win.
    extended = _EXTENDED if vk in (0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E,
                                   0x5B, 0x5C, 0x5D, 0xA3, 0xA5) else 0
    return Input(1, _Either(key=_Key(vk=vk, scan=_user32.MapVirtualKeyW(vk, 0),
                                     flags=extended | (_KEYUP if up else 0))))


def position():
    with physical_pixels():
        at = wintypes.POINT()
        _user32.GetCursorPos(ctypes.byref(at))
        return at.x, at.y


def move(x, y):
    """The pointer to a place of the desktop."""
    with physical_pixels():
        if not _user32.SetCursorPos(int(x), int(y)):
            raise OSError(f"SetCursorPos was refused: {ctypes.FormatError(ctypes.get_last_error())}")


def click(x=None, y=None, button="left", clicks=1, interval=0.0):
    """Click where the pointer is, or at (x, y)."""
    down, up = _BUTTONS[button]
    if x is not None:
        move(x, y)
    for turn in range(clicks):
        if turn and interval:
            time.sleep(interval)
        _send([_mouse(down), _mouse(up)])


def button_down(button="left"):
    _send([_mouse(_BUTTONS[button][0])])


def button_up(button="left"):
    _send([_mouse(_BUTTONS[button][1])])


def scroll(notches, x=None, y=None, horizontal=False):
    """Turn the wheel: up, or right when `horizontal`, for a positive number of notches."""
    if x is not None:
        move(x, y)
    _send([_mouse(_HWHEEL if horizontal else _WHEEL, int(notches * WHEEL_NOTCH))])


def drag(start, end, seconds=0.3, button="left", settle=0.05):
    """Press at `start`, move to `end` in small steps, let go there. The button comes up whatever happens."""
    move(*start)
    button_down(button)
    try:
        time.sleep(settle)
        began, steps = time.perf_counter(), max(2, int(seconds / 0.01))
        for step in range(1, steps + 1):
            share = step / steps
            move(round(start[0] + (end[0] - start[0]) * share), round(start[1] + (end[1] - start[1]) * share))
            time.sleep(max(0.0, began + seconds * share - time.perf_counter()))
        time.sleep(settle)
    finally:
        button_up(button)


def press(*vks):
    """A shortcut by virtual key codes: all down in order, then up in reverse."""
    _send([_key(vk) for vk in vks] + [_key(vk, up=True) for vk in reversed(vks)])


def release(*vks):
    _send([_key(vk, up=True) for vk in vks])


def type_char(char):
    """One character as the keys that make it on this keyboard layout; one no key makes, as the character
    itself."""
    code = _user32.VkKeyScanW(char) if len(char.encode("utf-16-le")) == 2 else -1
    if code == -1:
        units = memoryview(char.encode("utf-16-le")).cast("H")
        _send([Input(1, _Either(key=_Key(scan=unit, flags=_UNICODE | up))) for up in (0, _KEYUP) for unit in units])
        return
    held = [vk for bit, vk in ((1, _SHIFT), (2, _CTRL), (4, _ALT)) if code >> 8 & bit]
    press(*held, code & 0xFF)
