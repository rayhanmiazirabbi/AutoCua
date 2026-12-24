"""TinyASR (tinyasr.dll) by ctypes. Speech to text on this computer; nothing is sent anywhere.

TinyASR is GPL-3.0 and no part of AutoCua: `python -m autocua_voice setup` fetches and builds it for this user."""

from __future__ import annotations

import ctypes
import json
import threading
from ctypes import POINTER, c_char_p, c_float, c_int, c_int32, c_int64, c_size_t, c_uint32, c_void_p
from pathlib import Path
from typing import Any, Callable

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
_LANGUAGE_FUNCTIONS = {         # tinylid, in the same DLL
    "tinylid_load": (c_void_p, [c_char_p, c_size_t]),
    "tinylid_free": (None, [c_void_p]),
    "tinylid_num_languages": (c_uint32, [c_void_p]),
    "tinylid_language": (c_char_p, [c_void_p, c_uint32]),
    "tinylid_set_threads": (None, [c_void_p, c_uint32]),
    "tinylid_set_vad": (c_int32, [c_void_p, c_char_p, c_size_t]),
    "tinylid_speech": (c_int64, [c_void_p, POINTER(c_float), c_size_t, POINTER(c_float)]),
    "tinylid_predict_parallel": (c_int32, [c_void_p, POINTER(c_float), c_size_t, c_uint32, c_int32, POINTER(c_float)]),
}
MODELS = {"en": "asr.tzf", "ru": "asr.tzf", "uk": "asr.tzf", "bn": "asr-bn.tzf"}     # the model that knows it best
DETECTOR = "lid.bin"
RESTLESS = ("bn",)              # its model works in silence as well, and does not tell a pause: Either does both for it
AUTO = ("en", "bn")             # the languages told apart; the first one counts until something is heard


class RecognizerError(RuntimeError):
    pass


def _open_dll(folder: Path, functions: dict[str, Any]) -> Any:
    try:
        dll = ctypes.CDLL(str(folder / "tinyasr.dll"))
    except OSError as e:
        raise RecognizerError(f"TinyASR is not in {folder}. Run: python -m autocua_voice setup") from e
    try:
        for name, (gives, takes) in functions.items():
            function = getattr(dll, name)
            function.restype, function.argtypes = gives, takes
    except AttributeError as e:
        raise RecognizerError("tinyasr.dll is another version. Run setup again.") from e
    return dll


def _floats(sound: np.ndarray) -> Any:
    return sound.ctypes.data_as(POINTER(c_float))


def join(words: list[dict[str, Any]]) -> str:
    return "".join(("" if word.get("join") else " ") + word["text"] for word in words).strip()


class Recognizer:
    """One model. Loaded once, used for one session after another."""

    def __init__(self, folder: Path, language: str = "en", threads: int = 2):
        self._dll = _open_dll(folder, _FUNCTIONS)
        if (found := self._dll.tinyasr_version()) != _API:
            raise RecognizerError(f"tinyasr.dll has version {found}, not {_API}. Run setup again.")
        error, model = ctypes.create_string_buffer(512), folder / MODELS.get(language, "asr.tzf")
        if not model.is_file():
            raise RecognizerError(f"The model for {language} is not installed. Run: python -m autocua_voice setup --models")
        self._models = self._dll.tinyasr_load_file(str(model).encode(), str(folder / "vad.onnx").encode(), error, 512)
        if not self._models:
            raise RecognizerError(f"The speech model was not loaded: {error.value.decode('utf-8', 'replace')}")
        self.languages = [self._dll.tinyasr_lang(self._models, i).decode() for i in range(self._dll.tinyasr_lang_count(self._models))]
        self.language, self.names = language, ""
        self._dll.tinyasr_set_threads(self._models, threads)

    def session(self, context: str = "") -> Session:
        return Session(self, context or self.names)

    def close(self) -> None:
        models, self._models = self._models, None
        self._dll.tinyasr_free(models)


class Session:
    """One utterance. `final` does not change any more, `open` may."""

    def __init__(self, recognizer: Recognizer, context: str):
        self._dll, self._lock, self.language = recognizer._dll, threading.Lock(), recognizer.language
        error = ctypes.create_string_buffer(512)
        self._session = self._dll.tinyasr_session_new(recognizer._models, recognizer.language.encode(), None, 0, 0, error, 512)
        if not self._session:
            raise RecognizerError(error.value.decode("utf-8", "replace"))
        if context:
            self._dll.tinyasr_session_set_context(self._session, context.encode(), None, None, 0.0)
        self.words: list[dict[str, Any]] = []       # the final ones, with their "start" and "end" in seconds
        self.maybe: list[dict[str, Any]] = []       # and those that are open
        self.open, self.turn_over = "", False

    @property
    def final(self) -> str:
        return join(self.words)

    @property
    def text(self) -> str:
        return " ".join(part for part in (self.final, self.open) if part)

    @property
    def texts(self) -> list[str]:
        return [self.text]

    @property
    def rests(self) -> bool:
        """Whether the speaker has come to an end."""
        return bool(self.turn_over and self.words and not self.open)

    def _take(self, told: bytes | None) -> None:
        for event in json.loads(told or b"[]"):
            if event["type"] == "commit":
                self.words += event["words"]
            elif event["type"] == "replace":
                self.words = event["words"]
            elif event["type"] == "partial":
                self.maybe = event["open"] + event["tail"]
                self.open = join(self.maybe)
                if self.open:
                    self.turn_over = False      # speech went on after all
            elif event["type"] == "eou":
                self.turn_over = event["p"] > 0.5

    def push(self, sound: np.ndarray) -> None:
        """Mono, 16 kHz, -1 to 1."""
        sound = np.ascontiguousarray(sound, dtype=np.float32)
        with self._lock:
            if self._session:
                self._take(self._dll.tinyasr_session_push(self._session, _floats(sound), len(sound)))

    def finish(self, wanted: Callable[[str], bool] | None = None) -> str:
        """The whole text, after a last look at the open part. `wanted` is for Either."""
        with self._lock:
            if self._session:
                self._take(self._dll.tinyasr_session_finish(self._session))
                self.open, self.maybe = "", []
                self._free()
        return self.final

    def close(self) -> None:
        with self._lock:
            self._free()

    def _free(self) -> None:
        session, self._session = self._session, None
        if session:
            self._dll.tinyasr_session_free(session)


# ---- which language it is

class Detector:
    """How likely each language is, by tinylid."""

    def __init__(self, folder: Path, languages: tuple[str, ...] = AUTO, threads: int = 2):
        self._dll = _open_dll(folder, _LANGUAGE_FUNCTIONS)
        try:
            data, vad = (folder / DETECTOR).read_bytes(), (folder / "vad.onnx").read_bytes()
        except OSError as e:
            raise RecognizerError("The language detection is not installed. Run: python -m autocua_voice setup --models") from e
        self._model = self._dll.tinylid_load(data, len(data))
        if not self._model or self._dll.tinylid_set_vad(self._model, vad, len(vad)):
            raise RecognizerError("The language detection was not loaded. Run: python -m autocua_voice setup --models")
        self._dll.tinylid_set_threads(self._model, threads)
        self._known = [self._dll.tinylid_language(self._model, i).decode() for i in range(self._dll.tinylid_num_languages(self._model))]
        self._at = {language: self._known.index(language) for language in languages}

    def _speech(self, sound: np.ndarray) -> np.ndarray:
        sound = np.ascontiguousarray(sound, dtype=np.float32)
        speech = np.empty_like(sound)
        count = self._dll.tinylid_speech(self._model, _floats(sound), len(sound), _floats(speech)) if len(sound) else 0
        return speech[:max(0, count)]

    def speaks(self, sound: np.ndarray) -> bool:
        """Whether there is a quarter of a second of speech in it, or more."""
        return len(self._speech(sound)) > 0

    def look(self, sound: np.ndarray) -> tuple[dict[str, float], float]:
        """The share of each language, together 1, and the seconds of speech that it goes by: 0 without any."""
        speech, told = self._speech(sound[:30 * RATE]), np.zeros(len(self._known), np.float32)
        count = len(speech)
        if not count or self._dll.tinylid_predict_parallel(self._model, _floats(speech), count, RATE, 0, _floats(told)):
            return {}, 0.0
        found = {language: float(told[i]) + 1e-6 for language, i in self._at.items()}
        return {language: share / sum(found.values()) for language, share in found.items()}, count / RATE

    def close(self) -> None:
        model, self._model = self._model, None
        self._dll.tinylid_free(model)


class Languages:
    """The recognizer for one language, or for whichever of AUTO is spoken."""

    def __init__(self, folder: Path, language: str = "auto", threads: int = 2, names: str = ""):
        """`names` are words that are likelier than usual."""
        self.note, self.detector = "", None
        self.of: dict[str, Recognizer] = {}
        some = AUTO if language == "auto" else (language,)
        if language == "auto" or language in RESTLESS:
            try:
                self.of = {one: Recognizer(folder, one, threads) for one in some}
                self.detector = Detector(folder, AUTO, threads)
            except RecognizerError as e:
                if language != "auto":
                    raise
                self.note, self.detector, language = f"Only English is recognized. {e}", None, "en"     # what is there is used
        if not self.detector:
            self.of = {language: Recognizer(folder, language, threads)}
        for one in self.of.values():
            one.names = names
        self.last = next(iter(self.of))             # the language that was spoken last

    def session(self) -> Session | Either:
        return Either(self) if self.detector else self.of[self.last].session()

    def wake_session(self, wake: str) -> Session:
        """One for the wake word only, in its own language: two recognizers all day would be twice the work."""
        own = "bn" if any("\u0980" <= c <= "\u09ff" for c in wake) else "en"
        return self.of.get(own, self.of[self.last]).session()

    def after_wake(self, session: Session, blocks: list[np.ndarray], ends: float) -> Session | Either:
        """What follows the wake word, which `session` heard in `blocks` and which ended at `ends`, in any of the languages."""
        return Either(self, session, np.concatenate(blocks), ends) if self.detector else session

    def close(self) -> None:
        for one in self.of.values():
            one.close()
        if self.detector:
            self.detector.close()


class Either:
    """One utterance whose language is not known: each recognizer hears it, and the detector says which one is right. It is asked again
    as more is said, then only that one goes on."""
    LOOKS = (0.8, 1.5, 2.5, 4.0, 7.0)       # seconds after the first word
    SURE = 0.9                              # then the others end, from the third look
    CLOSE = 0.65                            # below it the language spoken last counts
    QUIET, SETTLED = 1.0, 0.7               # seconds: a pause for the RESTLESS, without speech and with the same text
    HELD = 1.5                              # seconds of sound that they get once there is some
    SHORT = 2.5                             # seconds: of what is as short as a command, each language's text is looked at

    def __init__(self, languages: Languages, woken: Session | None = None, sound: np.ndarray | None = None, ends: float = 0.0):
        self._all, self._sessions = languages, {}
        self._sound: list[np.ndarray] = []
        self._length = self._looked = 0
        self._first: int | None = None      # the sample at which there was a word
        self._shift: dict[str, float] = {}  # seconds that a session began later than the sound did
        self._asleep: set[str] = set()      # the RESTLESS, until there is something to hear
        self._recent = np.zeros(0, np.float32)
        self._voiced, self._asked = False, 0
        self._floor = 1.0                   # how loud it is when it is quiet
        self._text, self._text_at = "", 0
        self._woken = ""                    # the language whose session has the wake word in it
        self.language = ""                  # "" until it is known
        self.share = 0.0
        for name, one in languages.of.items():
            if woken is not None and one.language == woken.language:
                self._sessions[name], self._woken = woken, name
            else:
                self._sessions[name] = one.session()
        if sound is not None:
            rest = sound[int(ends * RATE):]
            for name, session in self._sessions.items():
                if name != self._woken:
                    self._shift[name] = ends
                    session.push(rest)
            self._sound, self._length = [rest], len(rest)
        else:
            self._asleep = {name for name in self._sessions if name in RESTLESS}

    @property
    def _now(self) -> Session | None:
        return self._sessions.get(self.language)

    @property
    def bare(self) -> bool:
        """Whether the wake word is not in the text."""
        return bool(self._woken) and self.language != self._woken

    @property
    def words(self) -> list[dict[str, Any]]:
        now, shift = self._now, self._shift.get(self.language, 0.0)
        return [{**word, "start": word["start"] + shift, "end": word["end"] + shift} for word in now.words] if now else []

    @property
    def final(self) -> str:
        return self._now.final if self._now else ""

    @property
    def open(self) -> str:
        return self._now.open if self._now else ""

    @property
    def text(self) -> str:
        return self._now.text if self._now else ""

    @property
    def texts(self) -> list[str]:
        """In each of the languages."""
        return [session.text for session in self._sessions.values()]

    @property
    def turn_over(self) -> bool:
        return bool(self._now and self._now.turn_over)

    @property
    def rests(self) -> bool:
        if self._now and self.language in RESTLESS:
            return bool(self._text) and not self._voiced and self._length - self._text_at >= self.SETTLED * RATE
        return bool(self._now and self._now.rests)

    def _listen(self, sound: np.ndarray) -> None:
        """For the RESTLESS: wakes them, and sees when there is a pause."""
        self._recent = np.concatenate([self._recent, sound])[-int(self.HELD * RATE):]
        if self._length - self._asked >= 0.2 * RATE:
            self._asked = self._length
            self._voiced = self._all.detector.speaks(self._recent[-int(self.QUIET * RATE):])
        if self._asleep:
            loud = float(np.sqrt(np.mean(sound * sound))) if len(sound) else 0.0
            self._floor = min(loud, self._floor * 1.02 + 1e-6)
            # What is loud wakes them too, for the voice detector can miss speech. It costs only some work when it was none.
            if self._voiced or loud > max(0.004, 4 * self._floor) or any(self._sessions[name].text for name in self._sessions.keys() - self._asleep):
                self._wake()

    def _wake(self) -> None:
        for name in self._asleep:
            self._shift[name] = (self._length - len(self._recent)) / RATE
            self._sessions[name].push(self._recent)
        self._asleep = set()

    def push(self, sound: np.ndarray) -> None:
        self._length += len(sound)
        for name, session in self._sessions.items():
            if name not in self._asleep:
                session.push(sound)
        if any(name in RESTLESS for name in self._sessions):
            self._listen(sound)
        self._hear(sound)
        if self.text != self._text:
            self._text, self._text_at = self.text, self._length

    def _hear(self, sound: np.ndarray) -> None:
        """Which language it is."""
        if len(self._sessions) == 1:
            self.language = next(iter(self._sessions))
            return
        self._sound.append(sound)
        if self._first is None:
            if any(session.text for session in self._sessions.values()):
                self._first = self._length
            else:                           # quiet, or noise: nothing to go by yet
                while self._length > 2 * RATE and sum(map(len, self._sound[1:])) > RATE:
                    self._sound.pop(0)
                return
        since = (self._length - self._first) / RATE
        due = self._looked < len(self.LOOKS) and since >= self.LOOKS[self._looked]
        if due or not self.language and any(session.rests for session in self._sessions.values()):
            self._looked += due
            self._look()
            if self._looked >= 3 and self.share >= self.SURE:
                for name in [name for name in self._sessions if name != self.language]:
                    self._sessions.pop(name).close()
                self._sound = []

    def _look(self) -> None:
        shares, _ = self._all.detector.look(np.concatenate(self._sound))
        best = max(shares, key=shares.__getitem__) if shares else self._all.last
        if shares.get(best, 0.0) < self.CLOSE:
            best = self._all.last
        if best not in self._sessions or not self._sessions[best].text:
            best = next((name for name, session in self._sessions.items() if session.text), best)
        self.language, self.share = best, shares.get(best, 0.0)

    def finish(self, wanted: Callable[[str], bool] | None = None) -> str:
        """The text in the language that was spoken. Of something short, a text that is `wanted`, as a command is, counts in any of the
        languages: "send" within Bengali is still "send"."""
        if self._asleep:                    # perhaps too short to be noticed
            self._wake()
        if len(self._sessions) > 1 and any(session.text for session in self._sessions.values()):
            self._look()
        for session in list(self._sessions.values()) if len(self._sessions) > 1 else [self._now or next(iter(self._sessions.values()))]:
            session.finish()
        texts = {name: session.final for name, session in self._sessions.items() if session.final}
        if not texts:
            return ""
        if self.language not in texts:
            self.language = next(iter(texts))
        if wanted and len(texts) > 1 and not wanted(texts[self.language]) and self._spoken() <= self.SHORT:
            self.language = next((name for name, text in texts.items() if wanted(text)), self.language)
        elif self.share >= self.CLOSE:
            self._all.last = self.language
        return self.final

    def _spoken(self) -> float:
        words = self._now.words
        return words[-1]["end"] - words[0]["start"] if words else 0.0

    def close(self) -> None:
        for session in self._sessions.values():
            session.close()
