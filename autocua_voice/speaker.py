"""Whether it is the user who speaks: the voice is compared with the one that was enrolled.

A filter against other people, a television or an agent's own voice. It is no lock: a recording of the user passes.
The limits are from LibriSpeech, 40 speakers with 8 sentences enrolled: from 1.5 s of speech on, 0.5 turned away under 5 % of a
speaker's own utterances and let through at most 0.05 % of the others'. Shorter speech is turned away more often, not let through."""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from .config import PROFILE
from .recognizer import RATE

MODEL = "speaker.onnx"
LIMIT = 0.5
# Half an utterance by someone else often passes as a whole (median 0.56). In windows its worst was 0.34 at most, the speaker's own 0.58.
WINDOW, WINDOW_LIMIT = 2.5, 0.42
_PAD = 0.08                     # seconds kept around each word


class NoProfile(RuntimeError):
    pass


@dataclass
class Verdict:
    you: bool
    score: float                # of the whole
    worst: float                # of its worst window


def speech_of(sound: np.ndarray, words: list[dict[str, Any]]) -> np.ndarray:
    """Only where words were heard: what is between them is the room's."""
    keep = np.zeros(len(sound), bool)
    for word in words:
        keep[max(0, int((word["start"] - _PAD) * RATE)):max(0, int((word["end"] + _PAD) * RATE))] = True
    return sound[keep]


def _unit(vector: np.ndarray) -> np.ndarray:
    return vector / max(float(np.linalg.norm(vector)), 1e-9)


class Speaker:
    """The model that turns speech into a voice's numbers."""

    def __init__(self, folder: Path):
        if not (folder / MODEL).is_file():
            raise RuntimeError(f"The speaker model is not in {folder}. Run: python -m autocua_voice setup")
        try:
            import sherpa_onnx
        except ImportError as e:
            raise RuntimeError("The voice check needs a package: pip install sherpa-onnx") from e
        self._model = sherpa_onnx.SpeakerEmbeddingExtractor(
            sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(folder / MODEL), num_threads=2))

    def voice(self, speech: np.ndarray) -> np.ndarray:
        speech = np.ascontiguousarray(speech, np.float32)
        if len(speech) < RATE // 2:         # too little for the model
            speech = np.pad(speech, (0, RATE // 2 - len(speech)))
        stream = self._model.create_stream()
        stream.accept_waveform(RATE, speech)
        stream.input_finished()
        return _unit(np.array(self._model.compute(stream), np.float32))


class Profile:
    """The enrolled voice. Only its numbers are kept, no sound."""

    def __init__(self, voices: np.ndarray, mic: str = ""):
        self.voices, self.mic = voices, mic
        self.mean = _unit(voices.mean(axis=0))

    @classmethod
    def load(cls, folder: Path) -> Profile:
        """NoProfile when there is none. A damaged one is another error: it must not count as none."""
        try:
            told = json.loads((folder / PROFILE).read_text(encoding="utf-8"))
            voices = np.array(told["voices"], np.float32)
            if voices.ndim != 2 or len(voices) < 3 or not np.isfinite(voices).all():
                raise ValueError("no voices")
            return cls(voices, str(told["mic"]))
        except FileNotFoundError:
            raise NoProfile("No voice is enrolled. Run: python -m autocua_voice enroll") from None
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise RuntimeError("The enrolled voice cannot be read. Run: python -m autocua_voice enroll") from e

    def save(self, folder: Path) -> None:
        part = folder / (PROFILE + ".part")
        part.write_text(json.dumps({"mic": self.mic, "made": time.strftime("%Y-%m-%d"), "voices": self.voices.round(5).tolist()}), encoding="utf-8")
        os.replace(part, folder / PROFILE)

    def odd(self) -> list[int]:
        """The sentences that do not sound like the others."""
        return [i for i in range(len(self.voices)) if self.voices[i] @ _unit(np.delete(self.voices, i, axis=0).mean(axis=0)) < LIMIT]

    def check(self, speaker: Speaker, speech: np.ndarray, limit: float = LIMIT) -> Verdict:
        """`limit`: config.STRICT. A window has to reach a little less than the whole."""
        if not len(speech):
            return Verdict(False, 0.0, 0.0)
        score = worst = float(speaker.voice(speech) @ self.mean)
        size = int(WINDOW * RATE)
        if len(speech) >= size * 1.4:
            starts = np.linspace(0, len(speech) - size, int(np.ceil((len(speech) - size) / (size / 2))) + 1).astype(int)
            worst = min(float(speaker.voice(speech[at:at + size]) @ self.mean) for at in starts)
        return Verdict(score >= limit and worst >= limit - (LIMIT - WINDOW_LIMIT), score, worst)
