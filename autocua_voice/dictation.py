"""What is said is typed where the cursor is: phrase by phrase, or while it is said. Some words do something instead."""

from __future__ import annotations

import os
import re
import time
from typing import Any, Callable

from .keyboard import keys_of
from .mapping import LETTERS, REWRITES, Words
from .wording import Wording, attached, blanks, edited

SAYS = {"send": "Sent", "undo": "Taken back", "clear": "Cleared", "line": "New line", "paragraph": "New paragraph", "copy": "Copied",
        "close": "Dictation ended", "keys": "Pressed", "type": "Typed", "edit": "Changed", "rewrite": "Rewritten"}
NOTHING = "There is nothing that can be changed here"


def _agreed(before: str, now: str) -> str:
    """The words both begin with, as they are now. The last words of what is heard change often; these seldom do."""
    count = 0
    for a, b in zip(before.split(), now.split()):
        if re.sub(rf"[^{LETTERS}]", "", a.lower()) != re.sub(rf"[^{LETTERS}]", "", b.lower()):
            break
        count += 1
    return re.sub(rf"[^{LETTERS}'’]+$", "", " ".join(now.split()[:count]))         # the sign after it is not sure yet


class Dictation:
    """`start`, then for each phrase `begin`, `heard` while it is said and `end`, and `close` after the last one.

    What it typed since the user last moved the cursor is `_text`. Each change of it goes by backspaces from the first letter that
    differs, and can be undone."""

    def __init__(self, keyboard: Any, live: bool = False, enter: bool = False, copy: bool = False, space: bool = True,
                 words: list[dict[str, str]] | None = None, wording: Wording | None = None, edits: bool = True,
                 programs: list[dict[str, str]] | None = None, rewrite: Callable[[str, str], str] | None = None, polish: str = "off",
                 history: Any = None):
        """`live`: type while it is said. `space` types one after each phrase, so that the next words do not stick to it. At the end
        `enter` sends. `copy` puts the text on the clipboard. `words`: those that do something, see mapping.WORDS. `edits`: "replace
        Tom with Jim" and the like. `programs`: what is different in some of them, see mapping.PROGRAMS. `rewrite` gives a text
        as a model rewrites it by the instructions, and `polish` names those for each text that is sent."""
        self.keyboard, self.live, self.enter, self.copy, self.space, self.words = keyboard, live, enter, copy, space, Words(words or [])
        self.wording, self.edits, self.rewrite, self.polish, self.history = wording or Wording(), edits, rewrite, polish, history
        self.programs = {name.strip().lower().removesuffix(".exe"): one for one in programs or [] for name in one["app"].split(",")}
        self.tell: Callable[[str], None] = lambda note: None        # while something takes long
        self._window, self._typed, self._before = 0, "", ""
        self._loose = False                 # the user typed or clicked: the cursor may be anywhere, so nothing is taken back
        self._how: dict[str, str] = {}      # what is different in the program in front
        self._program = ""
        self._place, self._text = 0, ""     # the window that has the text, and the text
        self._past: list[str] = []          # what it was before each change
        self._earlier = ""                  # what was typed before that, elsewhere or before a click
        self._sent = self._raw = True       # nothing is left to send; and `_raw`: the next one is sent as it is
        self._rest: list[str] = []          # of a text with blanks: the blank that is asked for, text, blank, ...
        self._filled: dict[str, str] = {}

    @property
    def asks(self) -> str:
        """The blank whose text is to be said now."""
        return self._rest[0] if self._rest else ""

    def start(self) -> None:
        self.keyboard.moved()               # what was before does not matter
        self._text, self._earlier, self._past, self._rest, self._sent, self._raw = "", "", [], [], True, False
        if self.history:
            self.history.done()
        self.begin()

    def begin(self) -> None:
        self._window, self._typed, self._before, self._loose = self.keyboard.front(), "", "", False
        if self.programs or self.history:
            self._program = self.keyboard.program(self._window)
            self._how = self.programs.get(self._program.lower(), {})

    def look(self) -> None:
        """Often, while it is open: whether the user has moved the cursor."""
        if self.keyboard.moved():
            self._settle()
            self._loose = bool(self._typed)

    def _settle(self) -> None:
        """What is typed so far stays as it is."""
        self._earlier, self._text, self._past, self._rest = attached(self._earlier, self._text), "", [], []

    def wanted(self, text: str) -> bool:
        return self.words.find(text) is not None

    def _here(self) -> bool:
        """Whether what was typed is in the window in front. Another one must not get backspaces meant for the first."""
        return self.keyboard.front() == self._window

    def _write(self, text: str) -> None:
        for i, line in enumerate(text.split("\n")):
            if i:                           # Enter alone would send it in a chat
                self.keyboard.press(keys_of(self._how.get("line") or "Shift+Enter"))
            if line:
                self.keyboard.type(line)

    def _become(self, text: str) -> None:
        """What is before the cursor, `_text` and what was typed of this phrase, becomes this text."""
        now = self._text + self._typed
        same = len(os.path.commonprefix([now, text]))
        if now != text:
            self.keyboard.free()
            self.keyboard.back(len(now) - same)
            self._write(text[same:])

    def _change(self, text: str) -> None:
        """It does, and that is a step that can be undone."""
        self._become(text)
        self._past.append(self._text)
        self._text, self._typed, self._place, self._sent, self._raw = text, "", self.keyboard.front(), False, False

    def _open(self) -> None:
        if self._text and self._place != self.keyboard.front():
            self._settle()                  # that is in another window

    def heard(self, text: str) -> None:
        """While it is said."""
        live = self._how.get("when") or ("live" if self.live else "release")
        if live == "live" and text != self._before:
            agreed, self._before = self.words.begun(_agreed(self._before, text)), text
            if agreed and self._here():
                agreed = self.wording.written(agreed)
                if self._loose:
                    return
                self._open()
                whole = self._text + agreed if self._rest else attached(self._text, agreed)
                if whole.startswith(self._text):        # not a sign that goes to the word before
                    self._become(whole)
                    self._typed = whole[len(self._text):]

    def _parts(self, text: str) -> list[str | dict[str, str]]:
        """What is to be typed, and what is to be done, in turn."""
        if not self.edits:
            return self.words.split(text)
        before = self._text if self._place == self.keyboard.front() else ""

        def edit(sentence: str, so_far: list[Any]) -> dict[str, str] | None:
            said = " ".join(part for part in so_far if isinstance(part, str))
            return {"do": "edit", "what": sentence} if edited(sentence, before + " " + self.wording.written(said)) is not None else None
        return self.words.split(text, edit)

    def end(self, text: str) -> tuple[str, bool]:
        """The phrase is over. Gives what was done, for the overlay, and whether a word ended the dictation."""
        if self._typed and not self._here():
            self.keyboard.copy(text)
            self._settle()
            self.begin()
            return "Another window came to the front. The whole text is copied: Ctrl+V.", False
        self.keyboard.free(0.0 if self._typed else 0.4)
        if self._rest:
            self._open()
        if self._loose:
            self._add(text)
            self._remember()
            self.begin()
            return "Typed", False
        if self._rest and not self.wanted(text):
            note = self._fill(self.wording.written(text).strip().rstrip(".।"))
            self._remember()
            self.begin()
            return note, False
        parts, notes, over = self._parts(text), [], False
        if self._typed and not isinstance(parts[0], str):
            self._become(self._text)        # it was a word after all
            self._typed = ""
        for part in parts:
            if isinstance(part, str):
                self._open()
                self._change(attached(self._text, self.wording.written(part)) + (" " if self.space else ""))
                notes.append("Typed")
            else:
                self._rest = []
                notes.append(self._do(part))
                over = over or part["do"] == "close"
        self._remember()
        if self.copy and self._whole() and any(isinstance(part, str) for part in parts):
            self.keyboard.copy(self._whole())
            notes.append("copied")
        self.begin()
        return ", ".join(dict.fromkeys(note for note in notes if note)), over

    def _add(self, text: str) -> None:
        """The cursor may be elsewhere: only what is new, as well as that can be told."""
        rest = " ".join(self.wording.written(text).split()[len(self._typed.split()):])
        self._write((" " if rest and not self._typed.endswith(" ") else "") + rest + (" " if self.space else ""))
        self._earlier, self._sent = attached(self._earlier, self.wording.written(text) + " "), False

    def _whole(self) -> str:
        return re.sub(r" ?\n ?", "\n", attached(self._earlier, self._text)).strip()

    def _remember(self) -> None:
        if self.history and not self._sent:
            self.history.put(self._whole(), self._program)

    def _do(self, word: dict[str, str]) -> str:
        does, what = word["do"], word["what"]
        mine = bool(self._text) and self._place == self.keyboard.front()
        if does == "undo":
            if not self._past or self._place != self.keyboard.front():
                return "There is nothing that can be taken back here"
            before = self._past.pop()
            self._become(before)
            self._text = before
            self._sent = not self._whole()
        elif does == "clear":
            if not mine:
                return "There is nothing that can be taken back here"
            if self.history:                # it can be had again from there
                self._remember()
                self.history.done()
            self._change("")
            self._sent = not self._whole()
        elif does == "edit":
            made = edited(what, self._text)
            if made is None:
                return NOTHING
            self._change(made)
        elif does == "rewrite":
            if not mine:
                return NOTHING
            return self._rewrite(what)
        elif does == "send":
            return self._send()
        elif does in ("line", "paragraph"):
            self._open()
            self._change(self._text.rstrip(" ") + ("\n" if does == "line" else "\n\n"))
        elif does == "copy":
            if not self._whole():
                return "There is nothing to copy"
            self.keyboard.copy(self._whole())
        elif does == "keys":
            self.keyboard.press(keys_of(what))
            self._settle()                  # who knows what they did
        elif does == "type":
            self._open()
            self._rest, self._filled = blanks(what), {}
            return self._fill(None)
        return SAYS[does]

    # ---- a text with blanks

    def _fill(self, said: str | None) -> str:
        """Goes on in the text up to the next blank that only the user can fill. `said` is for the one that is asked for."""
        made = self._text if said is not None else attached(self._text, "")
        if said is not None:
            made += said
            self._filled[self._rest.pop(0).lower()] = said
        own = {"date": lambda: time.strftime("%d %B %Y").lstrip("0"), "time": lambda: time.strftime("%H:%M"), "clipboard": self.keyboard.clipboard}
        first = said is None
        while self._rest:
            piece = self._rest.pop(0)
            made = attached(made, piece) if first and piece else made + piece
            first = False
            if not self._rest:
                break
            name = self._rest[0].lower()
            if name not in self._filled and name not in own:
                break
            made += self._filled[name] if name in self._filled else own[name]()
            self._rest.pop(0)
        rest = self._rest                   # _change does not touch it, a click does
        self._change(made)
        return f"Say: {rest[0]}" if rest else "Typed"

    # ---- a model

    def _rewrite(self, how: str) -> str:
        """The text of this window by a model. What it was can be had again by "undo"."""
        if not self.rewrite:
            return "This needs a model"
        self.tell("Rewriting")
        try:
            made = self.rewrite(self._text.strip(), REWRITES.get(how, how)).strip()
        except RuntimeError as e:
            return str(e)
        if not made:
            return "The model gave no text"
        self.look()                         # that took a while
        if not self._text or self._place != self.keyboard.front():
            self.keyboard.copy(made)
            return "The cursor was moved. The new text is copied: Ctrl+V."
        self._change(made + self._text[len(self._text.rstrip()):])
        return SAYS["rewrite"]

    def _send(self) -> str:
        polish = self._how.get("polish") or self.polish
        if polish != "off" and self._text and self._place == self.keyboard.front() and not self._raw:
            told = self._rewrite(polish)
            if told != SAYS["rewrite"]:     # what the user did not see is not sent, nor what they wanted otherwise
                self._raw = True
                return f"Not sent: {told} Say it again to send it as it is."
        self._remember()
        self.keyboard.press(keys_of(self._how.get("send") or "Enter"))
        self._text, self._earlier, self._past, self._sent, self._raw = "", "", [], True, False
        if self.history:
            self.history.done()
        return SAYS["send"]

    def close(self) -> str:
        self._rest = []
        told = self._send() if self.enter and not self._sent else ""
        if self.history:
            self.history.done()
        return told

    def cancel(self) -> None:
        """What was typed of this phrase goes."""
        if self._typed and self._here() and not self._loose:
            self.keyboard.back(len(self._typed))
        self.begin()
