"""The user reads a few sentences, and their voice is remembered."""

from __future__ import annotations

import difflib
import re
from typing import Callable

import numpy as np

from .recognizer import RATE
from .speaker import Profile, Speaker

SENTENCES = (
    "Open Chrome and look for tomorrow's weather in my city.",
    "Please rename the folder on my desktop and move it to documents.",
    "What was the last thing you did on this computer?",
    "Show me every file that I changed since Thursday morning.",
    "Turn the volume down a little and play some quiet music.",
    "Write a short message that says I will be five minutes late.",
    "Close all of the windows except the one I am working in.",
    "Check whether the server is running, then tell me what you found.",
)
TRIES = 4
SAYS = {
    "read": "\n{number} of {of}. Read aloud, as you usually speak:\n   {sentence}",
    "nothing": "   Nothing was heard. Once more.",
    "other": "   Heard: {heard}\n   That is not the sentence. Once more.",
    "short": "   That was too short. Once more.",
    "good": "   Good.",
    "odd": "\nSome sentences sounded unlike the others. Read these again.",
}
_ENOUGH = 1.2                   # seconds of speech


class NotEnrolled(RuntimeError):
    pass


def alike(said: str, heard: str) -> float:
    """0 to 1. An accent costs some words, another sentence costs most."""
    a, b = (re.findall(r"[a-z0-9]+", text.lower().replace("'", "")) for text in (said, heard))
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def enroll(speaker: Speaker, listen: Callable[[], tuple[str, np.ndarray]], tell: Callable[..., None], mic: str) -> Profile:
    """`listen` gives the text and the speech of one utterance, or raises when there is no sound. `tell` gets a word for what is so
    (SAYS) and its facts."""

    def read(i: int) -> np.ndarray:
        for _ in range(TRIES):
            tell("read", number=i + 1, of=len(SENTENCES), sentence=SENTENCES[i])
            text, speech = listen()
            if not text:
                tell("nothing")
            elif alike(SENTENCES[i], text) < 0.5:
                tell("other", heard=text)
            elif len(speech) < _ENOUGH * RATE:
                tell("short")
            else:
                tell("good")
                return speaker.voice(speech)
        raise NotEnrolled("It did not work out. Is the microphone near, and the room quiet? Nothing was saved.")

    profile = Profile(np.array([read(i) for i in range(len(SENTENCES))]), mic)
    for _ in range(2):
        odd = profile.odd()
        if not odd:
            return profile
        if len(odd) > len(SENTENCES) // 2:
            break
        tell("odd")
        for i in odd:
            profile.voices[i] = read(i)
        profile = Profile(profile.voices, mic)
    if profile.odd():
        raise NotEnrolled("The sentences sound too unlike each other. Try a quieter room, with one person speaking. Nothing was saved.")
    return profile
