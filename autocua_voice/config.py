"""The settings, in AutoCua_data/voice/settings.json. Standard library only: the desktop app reads and writes them, too."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from . import mapping, wording
from .hotkey import DEFAULT, DICTATE, Shortcut

FILE, RUNNING, PROFILE = "settings.json", "running.json", "my_voice.json"
QUIT = "Local\\AutoCuaVoice-quit"           # an event: whoever sets it ends the voice that runs
MODES = ("computer use", "browser", "coder")
STRICT = {"relaxed": 0.4, "normal": 0.5, "strict": 0.6}      # what a voice must reach, see speaker.py
DEFAULTS: dict[str, Any] = {
    "mic": "",                      # a part of its name; "" is Windows' default
    "shortcut": DEFAULT,
    "language": "auto",             # English or Bengali, whichever is spoken
    "strictness": "normal",
    "ask_first": "risky",           # or always: before an agent starts
    "provider": "anthropic",
    "model": "",                    # "" is none: then only commands work
    "mode": MODES[0],
    "accept_programs": False,       # the shortcut from SendInput, as from some remote desktops
    "wake": False,                  # listen for the wake word: the microphone is open all the time
    "wake_word": "hey computer",
    "dictate_shortcut": DICTATE,    # what is said is typed where the cursor is; "" is off
    "dictate_when": "release",      # or live: while it is said
    "dictate_enter": False,         # after it
    "dictate_copy": False,
    "dictate_space": True,          # not with Enter
    "dictate_close": "never",       # after how many seconds without speech, when it was tapped
    "dictate_words": mapping.DICTATION,     # those that do something, see mapping.py
    "dictate_names": [],            # as the user writes them, see wording.py
    "dictate_signs": wording.SIGNS,
    "dictate_edits": True,          # "replace Tom with Jim", "delete the last word"
    "dictate_programs": mapping.PROGRAMS,       # what is different in some of them
    "dictate_polish": "off",        # what a model does with each text before it is sent
    "history": "day",               # how long what was dictated is kept, on this computer
    "aloud": True,                  # say what an agent answers
    "glow": "slight",               # the edges of the screen, while it listens
    "sounds": True,                 # a short one when it begins to listen, and when it stops
    "commands": [],                 # the user's own, see mapping.py
}
CLOSE = ("never", "3", "10", "30", "60", "300")
GLOW = ("off", "slight", "strong")
KEEPS = {"off": 0, "day": 1, "week": 7, "month": 30}        # days
LANGUAGES = ("auto", "en", "bn", "ru", "uk")
_CHOICES = {"language": LANGUAGES, "history": tuple(KEEPS), "dictate_polish": ("off", *mapping.REWRITES), "dictate_close": CLOSE, "glow": GLOW, "strictness": tuple(STRICT), "ask_first": ("risky", "always"), "mode": MODES, "dictate_when": ("release", "live")}
_lock = threading.Lock()


def checked(name: str, value: Any) -> Any:
    """The value as it is kept. ValueError says what is wrong with it."""
    if name not in DEFAULTS:
        raise ValueError(f"There is no setting {name}.")
    if isinstance(DEFAULTS[name], bool):
        if not isinstance(value, bool):
            raise ValueError(f"{name} is on or off.")
        return value
    if name == "commands":
        return mapping.checked(value)
    if name == "dictate_words":
        return mapping.words_checked(value)
    if name in ("dictate_names", "dictate_signs"):
        return wording.pairs_checked(value, name == "dictate_names")
    if name == "dictate_programs":
        return mapping.programs_checked(value)
    if not isinstance(value, str):
        raise ValueError(f"{name} is a text.")
    value = value.strip()
    if name == "wake_word":
        return mapping.wake_checked(value)
    if name == "shortcut" or name == "dictate_shortcut" and value:
        try:
            return Shortcut(value).name
        except RuntimeError as e:
            raise ValueError(str(e)) from None
    if name in _CHOICES and value not in _CHOICES[name]:
        raise ValueError(f"{name} is one of {', '.join(_CHOICES[name])}.")
    if len(value) > 200 or any(ord(c) < 32 for c in value) or (not value and name not in ("mic", "model", "dictate_shortcut")):
        raise ValueError(f"{name} is one short line of text.")
    return value


def load(folder: Path) -> dict[str, Any]:
    try:
        told = json.loads((folder / FILE).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        told = {}
    found = dict(DEFAULTS)
    for name, value in (told if isinstance(told, dict) else {}).items():
        try:
            found[name] = checked(name, value)
        except ValueError:
            pass                            # the default counts
    if found["dictate_shortcut"] == found["shortcut"]:
        found["dictate_shortcut"] = ""
    return found


def save(folder: Path, **new: Any) -> dict[str, Any]:
    with _lock:
        found = {**load(folder), **{name: checked(name, value) for name, value in new.items()}}
        if found["dictate_shortcut"] == found["shortcut"]:
            raise ValueError(f"{found['shortcut']} is the other shortcut already.")
        write(folder / FILE, found)
        return found


def write(path: Path, told: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    part.write_text(json.dumps(told, indent=2), encoding="utf-8")
    os.replace(part, path)
