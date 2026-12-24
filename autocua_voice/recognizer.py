"""TinyASR (tinyasr.dll) by ctypes. Speech to text on this computer; nothing is sent anywhere.

TinyASR is GPL-3.0 and no part of AutoCua: `python -m autocua_voice setup` fetches and builds it for this user."""

from __future__ import annotations

import ctypes
import json
import threading
from ctypes import POINTER, c_char_p, c_float, c_int, c_size_t, c_uint32, c_void_p
from pathlib import Path
from typing import Any

import numpy as np

RATE = 16000
_API = 10                       # tinyasr_version() that these declarations are for
_FUNCTIONS = {
    "tinyasr_version": (c_uint32, []),
    "tinyasr_load_file": (c_void_p, [c_char_p, c_char_p, c_char_p, c_size_t]),
    "tinyasr_free": (None, [c_void_p]),
    "tinyasr_lang_count": (c_uint32, [c_void_p]),
    "tinyasr_lang": (c_char_p, [c_void_p, c_uint32]),
    "tinyasr_set_threads": (None, [c_void_p, c_uint32]),
    "tinyasr_session_new": (c_void_p, [c_void_p, c_char_p, c_void_p, c_uint32, c_int, c_char_p, c_size_t]),
    "tinyasr_session_push": (c_char_p, [c_void_p, POINTER(c_float), c_size_t]),
    "tinyasr_session_finish": (c_char_p, [c_void_p]),
    "tinyasr_session_set_context": (None, [c_void_p, c_char_p, c_char_p, c_char_p, c_float]),
    "tinyasr_session_free": (None, [c_void_p]),
}


class RecognizerError(RuntimeError):
    pass


def join(words: list[dict[str, Any]]) -> str:
    return "".join(("" if word.get("join") else " ") + word["text"] for word in words).strip()


class Recognizer:
    """The models. Loaded once, used for one session after another."""

    def __init__(self, folder: Path, language: str = "en", threads: int = 4):
        try:
            self._dll = ctypes.CDLL(str(folder / "tinyasr.dll"))
        except OSError as e:
            raise RecognizerError(f"TinyASR is not in {folder}. Run: python -m autocua_voice setup") from e
        for name, (gives, takes) in _FUNCTIONS.items():
            function = getattr(self._dll, name)
            function.restype, function.argtypes = gives, takes
        if (found := self._dll.tinyasr_version()) != _API:
            raise RecognizerError(f"tinyasr.dll has version {found}, not {_API}. Run setup again.")
        error = ctypes.create_string_buffer(512)
        self._models = self._dll.tinyasr_load_file(str(folder / "asr.tzf").encode(), str(folder / "vad.onnx").encode(), error, 512)
        if not self._models:
            raise RecognizerError(f"The speech model was not loaded: {error.value.decode('utf-8', 'replace')}")
        self.languages = [self._dll.tinyasr_lang(self._models, i).decode() for i in range(self._dll.tinyasr_lang_count(self._models))]
        self.language = language
        self._dll.tinyasr_set_threads(self._models, threads)

    def session(self, context: str = "") -> Session:
        return Session(self, context)

    def close(self) -> None:
        models, self._models = self._models, None
        self._dll.tinyasr_free(models)


class Session:
    """One utterance. `final` does not change any more, `open` may."""

    def __init__(self, recognizer: Recognizer, context: str):
        self._dll, self._lock = recognizer._dll, threading.Lock()
        error = ctypes.create_string_buffer(512)
        self._session = self._dll.tinyasr_session_new(recognizer._models, recognizer.language.encode(), None, 0, 0, error, 512)
        if not self._session:
            raise RecognizerError(error.value.decode("utf-8", "replace"))
        if context:
            self._dll.tinyasr_session_set_context(self._session, context.encode(), None, None, 0.0)
        self._words: list[dict[str, Any]] = []
        self.open, self.turn_over = "", False

    @property
    def final(self) -> str:
        return join(self._words)

    @property
    def text(self) -> str:
        return " ".join(part for part in (self.final, self.open) if part)

    def _take(self, told: bytes | None) -> None:
        for event in json.loads(told or b"[]"):
            if event["type"] == "commit":
                self._words += event["words"]
            elif event["type"] == "replace":
                self._words = event["words"]
            elif event["type"] == "partial":
                self.open = join(event["open"] + event["tail"])
                if self.open:
                    self.turn_over = False      # speech went on after all
            elif event["type"] == "eou":
                self.turn_over = event["p"] > 0.5

    def push(self, sound: np.ndarray) -> None:
        """Mono, 16 kHz, -1 to 1."""
        sound = np.ascontiguousarray(sound, dtype=np.float32)
        with self._lock:
            if self._session:
                self._take(self._dll.tinyasr_session_push(self._session, sound.ctypes.data_as(POINTER(c_float)), len(sound)))

    def finish(self) -> str:
        """The whole text, after a last look at the open part."""
        with self._lock:
            if self._session:
                self._take(self._dll.tinyasr_session_finish(self._session))
                self.open = ""
                self._free()
        return self.final

    def close(self) -> None:
        with self._lock:
            self._free()

    def _free(self) -> None:
        session, self._session = self._session, None
        if session:
            self._dll.tinyasr_session_free(session)
