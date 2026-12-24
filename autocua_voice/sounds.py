"""Two short sounds: it listens now, and it has stopped. Made here, so there is no file to ship."""

from __future__ import annotations

import ctypes
import io
import wave

import numpy as np

_RATE = 44100
_NOTE = 0.09                    # seconds from one note to the next
_LOUD = 0.12                    # of 1: heard, and not in the way of the first word
_ASYNC, _NODEFAULT, _MEMORY = 0x1, 0x2, 0x4


def _made(*notes: float) -> bytes:
    """A WAV of these frequencies, one after the other, each fading out."""
    step = int(_NOTE * _RATE)
    sound = np.zeros(step * (len(notes) + 1))
    for i, note in enumerate(notes):
        at = np.arange(2 * step) / _RATE
        shape = np.minimum(at / 0.005, 1) * np.exp(-at * 25) * np.minimum((at[-1] - at) / 0.02, 1)      # no click at either end
        sound[i * step:(i + 2) * step] += np.sin(2 * np.pi * note * at) * shape
    file = io.BytesIO()
    with wave.open(file, "wb") as out:
        out.setnchannels(1), out.setsampwidth(2), out.setframerate(_RATE)
        out.writeframes((sound * _LOUD * 32767).astype("<i2").tobytes())
    return file.getvalue()


class Sounds:
    def __init__(self) -> None:
        # Kept as long as this is: Windows reads them while they play. winsound cannot play from memory without waiting.
        self._on, self._off = _made(587.33, 880.0), _made(880.0, 587.33)
        self._play = ctypes.WinDLL("winmm").PlaySoundW
        self._play.argtypes = [ctypes.c_char_p, ctypes.c_void_p, ctypes.c_uint32]

    def __call__(self, on: bool) -> bool:
        """At once, in the place of one that still plays. Does not wait for its end."""
        return bool(self._play(self._on if on else self._off, None, _ASYNC | _NODEFAULT | _MEMORY))
