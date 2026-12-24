"""The microphone. It is open only while a turn is listened to, or all the time for the wake word."""

from __future__ import annotations

import ctypes
import logging
import threading
from typing import Any, Callable

import numpy as np
import sounddevice as sd

from .recognizer import RATE

BLOCK = 640                     # 40 ms, the recognizer's own step
logger = logging.getLogger("autocua_voice")
_thread = threading.local()


def _com() -> None:
    """WASAPI needs COM on the thread that starts a stream, and PortAudio sets it up only on the one that imported it. Without it
    the start fails, with the text of an older error that has nothing to do with it (WdmSyncIoctl, WDM-KS)."""
    if not getattr(_thread, "com", False):
        ctypes.windll.ole32.CoInitializeEx(None, 0)     # or it is set up already, which is as good
        _thread.com = True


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
        _com()
        try:
            self._start(give)
        except (RuntimeError, sd.PortAudioError) as e:
            logger.info("the microphone, first try: %s", e)
            self.close()
            sd._terminate()         # PortAudio knows only the microphones that were there when it began
            sd._initialize()
            try:
                self._start(give)
            except sd.PortAudioError as e:
                self.close()
                raise RuntimeError(f"{self.name} could not be opened. Is it plugged in, not taken by another program, and allowed "
                                   "in Windows' microphone settings?") from e

    def _start(self, give: Callable[[np.ndarray], None]) -> None:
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
