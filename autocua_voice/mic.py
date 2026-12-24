"""The microphone. It is open only while a turn is listened to."""

from __future__ import annotations

import logging
from typing import Any, Callable

import numpy as np
import sounddevice as sd

from .recognizer import RATE

BLOCK = 640                     # 40 ms, the recognizer's own step
logger = logging.getLogger("autocua_voice")


def microphones() -> list[tuple[int, str, bool]]:
    """(number, name, whether it is Windows' default), by WASAPI: the other ways list the same ones again."""
    for api in sd.query_hostapis():
        if api["name"] == "Windows WASAPI":
            return [(i, sd.query_devices(i)["name"], i == api["default_input_device"])
                    for i in api["devices"] if sd.query_devices(i)["max_input_channels"]]
    return []


def choose(name: str = "") -> tuple[int, str]:
    """The microphone with `name` in its name, or Windows' default one."""
    found = microphones()
    for number, called, default in found:
        if name.lower() in called.lower() if name else default:
            return number, called
    raise RuntimeError(f"No microphone {name!r}. There are: {', '.join(m[1] for m in found) or 'none'}")


class Mic:
    def __init__(self, name: str = ""):
        self.wanted, self.name = name, ""
        self._stream: Any = None

    def open(self, give: Callable[[np.ndarray], None]) -> None:
        number, self.name = choose(self.wanted)

        def heard(data, _frames, _time, status):
            if status:
                logger.warning("microphone: %s", status)
            give(data[:, 0].copy())
        self._stream = sd.InputStream(samplerate=RATE, blocksize=BLOCK, device=number, channels=1, dtype="float32", latency="low",
                                      callback=heard, extra_settings=sd.WasapiSettings(auto_convert=True))
        self._stream.start()

    def close(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            stream.close()
