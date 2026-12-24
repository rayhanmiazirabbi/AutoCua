"""One turn after another: from the shortcut to the text.

Held, the shortcut listens until it is let go. Tapped, it listens until the speaker has finished, or it is tapped again.
Dictation that was tapped stays open: it goes phrase by phrase until a word, Esc or the shortcut ends it, or a time without speech.
With a wake word the microphone stays open, and what follows that word is a turn as after a tap.
Everything comes through one queue to one thread, so nothing here needs a lock."""

from __future__ import annotations

import logging
import queue
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

import numpy as np

from .dictation import Dictation
from .mapping import after_wake, plain, wake_end
from .recognizer import RATE, Languages
from .speaker import Verdict, speech_of

TAP = 0.35                      # seconds: held for less is a tap
AFTER_RELEASE = 0.2             # the last word often ends just after the key is let go
AFTER_TURN = 0.5                # quiet after the recognizer says that the speaker has finished
AFTER_WORD = 0.7                # after one of the words that do something: alone they seldom sound like a whole sentence
NO_MORE = 3.0                   # without a new word, for a sentence that the recognizer does not take for finished
NOTHING_SAID = 8.0
LONGEST = 60.0
LONGEST_DICTATION = 300.0
LONG_PHRASE = 60.0              # of a dictation: it ends at the next pause, however short
IDLE_KEEPS = 20.0, 1.0          # seconds: after so much quiet a phrase begins anew, with so much of its end
IDLE = 3.0                      # nobody speaks: the overlay can go, and the dictation stays open
TOLD = 2.5                      # what was done is shown for so long
ASKS = 8.0                      # how long the user can say that it was them
WAKE_QUIET = 1.0                # without a new word: what follows is another sentence, and may begin with the wake word
WAKE_LONGEST = 15.0
WAKE_KEEPS = 1.0, 1.5           # seconds of sound that the next one gets, for it may have begun: after quiet, and after WAKE_LONGEST
RETRY = 5.0                     # until a microphone that failed is tried again for the wake word
SILENT = 1e-4                   # a microphone that is off or muted gives less than this
NOT_YOU = "This did not sound like you."
logger = logging.getLogger("autocua_voice")


@dataclass
class Shown:
    """What the overlay shows. `state`: opening, listening, ask, done, told, cancelled, nothing or error."""
    state: str
    final: str = ""
    open: str = ""
    level: float = 0.0
    note: str = ""
    typing: bool = False            # a dictation
    idle: bool = False              # one that waits for more


class _Quit(Exception):
    pass


class Listener:
    def __init__(self, recognizer: Languages, mic: Any, show: Callable[[Shown], None], on_text: Callable[[str, str], None],
                 check: Callable[[np.ndarray], Verdict] | None = None, question: Callable[[str], str] = lambda text: "",
                 urgent: Callable[[str], bool] = lambda text: False, dictation: Dictation | None = None, wake: str = "",
                 stays: float | None = None,
                 known: Callable[[str], bool] | None = None, names: Callable[[str], str] = lambda text: text,
                 cue: Callable[[bool], Any] = lambda on: None):
        """`on_text` gets the text and how it is known to be the user's: "you" (the voice), "confirmed" (they pressed Enter) or
        "unchecked" (without `check`: any voice counts). What is `urgent` goes to it as "anyone", whoever said it. `question` gives
        what the user has to say yes to before a text is used, or "". `wake` is the wake word, "" for none. `stays`: the seconds without
        speech after which a dictation that was tapped ends, None for never. `known`: whether a text is a command, for something short
        whose language is not clear. `names` puts them into a text as the user writes them.
        `cue` is told when a turn begins to listen (True) and when it stops (False)."""
        self.recognizer, self.mic, self.show, self.on_text = recognizer, mic, show, on_text
        self.check, self.question, self.urgent, self.dictation, self.wake = check, question, urgent, dictation, wake
        self.stays, self.known, self.names = stays, known or urgent, names
        self.cue, self._cued = cue, False
        self.listening = self.asking = False
        self.speech = np.zeros(0, np.float32)       # of the last turn, only where words were
        self.verdict: Verdict | None = None
        self.delay = 0.0        # seconds from the end of the last turn to its text
        self._queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._opening = 0       # the number of times the microphone was opened: sound of another one is late
        self._open = self._failed = False
        self._blocks: list[np.ndarray] = []
        self._thread = threading.Thread(target=self._run, name="listener", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._queue.put(("quit", None))
        self._thread.join(5)

    def key(self, what: str, at: float) -> None:
        self._queue.put((what, at))

    def start_dictation(self) -> None:
        """As a tap of its shortcut: it stays open."""
        now = time.monotonic()
        self.key("dictate", now)
        self.key("up", now)

    def _mic(self, on: bool) -> None:
        if on and not self._open:
            self._opening += 1
            number = self._opening
            self.mic.open(lambda block: self._queue.put(("sound", (number, block))))
        elif not on and self._open:
            self.mic.close()
        self._open = on

    def _listens(self, on: bool) -> None:
        if on != self._cued:
            self._cued = on
            self.cue(on)

    def _run(self) -> None:
        again: tuple[str, float] | None = None      # the shortcut was pressed instead of an answer
        while True:
            what, given = again or self._wait()
            again = None
            if what == "quit":
                self._mic(False)
                return
            if what not in ("down", "dictate", "wake") or (what == "dictate" and not self.dictation):   # sound or a key that is late
                continue
            self.listening = True
            try:
                again = self._listen(what, given)
            except _Quit:
                self._mic(False)
                return
            except Exception as e:
                logger.exception("a turn failed")
                self._mic(False)
                self.show(Shown("error", note=str(e)))
            finally:
                self._listens(False)        # it failed, or the program ends
                self.listening = self.asking = False
                self._blocks = []

    def _wait(self) -> tuple[str, Any]:
        """The next key, or ("wake", the session that heard the wake word)."""
        if not self.wake:
            return self._queue.get()
        session = None
        try:
            while True:
                try:
                    self._mic(True)
                    what, given = self._queue.get(timeout=2.0)
                    while what == "sound" and given[0] != self._opening:
                        what, given = self._queue.get(timeout=2.0)
                except Exception as e:              # no microphone, or no sound from it for two seconds
                    logger.warning("the wake word: %r", e)
                    self.mic.close()
                    self._open = False
                    if not self._failed:
                        self._failed = True
                        self.show(Shown("error", note=f"The wake word does not work now. {str(e) or 'The microphone gives no sound: ' + self.mic.name}"))
                    if session:
                        session.close()
                        session = None
                    self._blocks = []
                    try:
                        what, given = self._queue.get(timeout=RETRY)
                    except queue.Empty:
                        continue
                if what != "sound":
                    return what, given
                self._failed = False
                if session is None:
                    session, heard, said, said_at = self.recognizer.wake_session(self.wake), 0, "", 0
                    for block in self._blocks:
                        session.push(block)
                        heard += len(block)
                sound = self._more(given[1])
                heard += len(sound)
                session.push(sound)
                self._blocks.append(sound)
                if session.text != said:
                    said, said_at = session.text, heard
                    if after_wake(said, self.wake) is not None:
                        found, session = session, None
                        ends = min(wake_end(found.words + found.maybe, self.wake), heard / RATE)
                        return "wake", self.recognizer.after_wake(found, self._blocks, ends)
                quiet = said and heard - said_at > WAKE_QUIET * RATE
                if quiet or heard > WAKE_LONGEST * RATE:
                    session.close()
                    session = None
                    self._blocks = [np.concatenate(self._blocks)[-int(WAKE_KEEPS[0 if quiet else 1] * RATE):]]
        finally:
            if session:
                session.close()

    def _more(self, sound: np.ndarray) -> np.ndarray:
        """With what came since, to catch up in one go."""
        blocks = [sound]
        while self._queue.queue and self._queue.queue[0][0] == "sound":
            number, block = self._queue.get()[1]
            if number == self._opening:
                blocks.append(block)
        return np.concatenate(blocks)

    def _listen(self, by: str, given: Any) -> tuple[str, float] | None:
        """One turn. `by`: down, dictate, or wake with the session that has it. Gives what the next one began with, if that is
        already so."""
        if by == "dictate":
            return self._dictate(given)
        if by != "wake":
            self._blocks = []
            self.show(Shown("opening"))
        session = given if by == "wake" else self.recognizer.session()
        try:
            self._mic(True)
            self._listens(True)
            how = self._hear(session, by, 0.0 if by == "wake" else given)
            self._mic(bool(self.wake))      # before the last pass: the light goes off as soon as it is over
            self._listens(False)
            ended = time.monotonic()
            if how in ("cancel", "quit"):
                self.show(Shown("cancelled"))
                if how == "quit":
                    raise _Quit
                return None
            text = session.finish(self.known)
            if by == "wake":
                text = self._after(session, text)
            if text and self.urgent(text):      # before the voice is looked at, which could fail
                self.verdict = None
                self.show(Shown("done", final=text))
                self.on_text(text, "anyone")
                return None
            text = self.names(text)
            self.speech = speech_of(np.concatenate(self._blocks or [self.speech[:0]]), session.words)
            self.verdict = self.check(self.speech) if self.check and text else None
            self.delay = time.monotonic() - ended
            if not text:
                self.show(Shown("nothing", note="Nothing was heard"))
                return None
            how = "you" if self.verdict else "unchecked"
            ask = self.question(text)
            if self.verdict and not self.verdict.you:
                ask = f"{NOT_YOU} {ask or 'Enter: use it. Esc: drop it.'}"
            if ask:
                answer, at = self._answer(text, ask)
                if answer != "yes":
                    self.show(Shown("cancelled"))
                    return (answer, at) if answer in ("down", "dictate") else None
                how = "confirmed"
            self.show(Shown("done", final=text))
            self.on_text(text, how)
            return None
        finally:
            self._mic(self._open and bool(self.wake))
            session.close()

    def _after(self, session: Any, text: str) -> str:
        """Without the wake word."""
        return text if getattr(session, "bare", False) else after_wake(text, self.wake) or ""

    def _dictate(self, began: float) -> tuple[str, float] | None:
        """From the shortcut to the end of the dictation. Gives the other shortcut, when that one ended it."""
        typing, session = self.dictation, None
        self.show(Shown("opening", typing=True))
        typing.tell = lambda note: self.show(Shown("listening", note=note, typing=True))
        typing.start()
        hands_free = False              # it was tapped, and stays open
        total = active = 0              # samples: all of them, and when there was speech last
        loudest = level = 0.0
        heard, said, said_at, over_at = 0, "", 0, None      # of this phrase, as in _hear
        last, note, note_at = "", "", 0         # the last phrase, and what was done with it
        any_said, released, stop_at, how, again = False, 0.0, None, "", None
        kept: list[np.ndarray] = []     # the last sound, for a phrase that begins just when the one before is given up
        try:
            self._mic(True)
            self._listens(True)
            while not how:
                try:
                    what, given = self._queue.get(timeout=2.0)
                except queue.Empty:
                    raise RuntimeError(f"The microphone gives no sound: {self.mic.name}") from None
                if what == "quit":
                    typing.cancel()
                    raise _Quit
                if what == "cancel":    # open for long, Esc is the way to end it: what was said counts
                    how = "ended" if hands_free else "cancelled"
                elif what in ("down", "dictate") and hands_free:
                    how, again = "ended", (what, given) if what == "down" else None
                elif what == "up" and not hands_free and stop_at is None:
                    if given - began < TAP:
                        hands_free = True
                    else:
                        stop_at, released = total + int(AFTER_RELEASE * RATE), given
                elif what == "sound" and given[0] == self._opening:
                    sound = self._more(given[1])
                    if session is None:
                        session = self.recognizer.session()
                        heard, said, said_at, over_at = 0, "", 0, None
                        for block in kept:
                            session.push(block)
                            heard += len(block)
                        kept = []
                        typing.begin()
                    total, heard = total + len(sound), heard + len(sound)
                    peak = float(np.abs(sound).max())
                    loudest, level = max(loudest, peak), max(peak, level * 0.8)
                    typing.look()
                    session.push(sound)
                    text = session.text
                    if text != said:
                        said, said_at, active, any_said = text, heard, total, True
                        typing.heard(text)
                    word = said and heard - said_at >= AFTER_WORD * RATE and any(typing.wanted(one) for one in session.texts)
                    over_at = (over_at or heard) if session.rests else None
                    pause = said and (word or over_at and heard - over_at >= AFTER_TURN * RATE or heard - said_at >= NO_MORE * RATE
                                      or heard > LONG_PHRASE * RATE and not session.open)
                    if hands_free and pause:
                        text = session.finish(typing.wanted)
                        session.close()
                        session = None
                        if text:
                            last, (note, over), note_at = text, self._phrase(text), total
                            how = "ended" if over else ""
                        else:
                            typing.cancel()
                    elif not said:
                        kept.append(sound)
                        while sum(map(len, kept[1:])) > IDLE_KEEPS[1] * RATE:
                            kept.pop(0)
                        if heard > IDLE_KEEPS[0] * RATE:    # hours of quiet are not kept
                            session.close()
                            session = None
                    else:
                        kept = []
                    self._show_dictation(session, hands_free, level, last, note if total - note_at < TOLD * RATE else "",
                                         total - active, total > 1.5 * RATE and loudest < SILENT)
                    if hands_free and not how and self.stays is not None and not (session and session.open):
                        # someone who has not begun gets some time
                        if total - active >= max(self.stays, 0 if any_said else NOTHING_SAID) * RATE:
                            how = "ended"
                    if not hands_free and total > LONGEST_DICTATION * RATE:
                        how = "ended"
                if stop_at is not None and (total >= stop_at or time.monotonic() - released > 1.0):
                    how = how or "ended"
            self._mic(bool(self.wake))
            self._listens(False)
            ended = time.monotonic()
            if how == "cancelled":
                typing.cancel()
                self.show(Shown("cancelled"))
                return None
            if session and (text := session.finish(typing.wanted)):
                last, (note, _), any_said = text, self._phrase(text), True
            else:
                typing.cancel()
            more = typing.close()
            self.verdict, self.delay = None, time.monotonic() - ended
            if last:
                self.show(Shown("done", final=last, note=", ".join(one for one in (note, more) if one), typing=True))
            elif hands_free and any_said is False and self.stays is None:
                self.show(Shown("cancelled"))       # opened and closed again
            else:
                self.show(Shown("nothing", note="Nothing was heard"))
            return again
        finally:
            self._mic(self._open and bool(self.wake))
            if session:
                session.close()

    def _phrase(self, text: str) -> tuple[str, bool]:
        # "Stop" alone may be a word of the dictation. Said of the agents, it is meant for them.
        if not self.dictation.wanted(text) and self.urgent(text) and re.search(r"agent|autocua|এজেন্ট", plain(text)):
            self.dictation.cancel()
            self.on_text(text, "anyone")
            return "The agents are told to stop", False
        return self.dictation.end(text)

    def _show_dictation(self, session: Any, stays: bool, level: float, last: str, note: str, quiet: int, silent: bool) -> None:
        final, opened = (session.final, session.open) if session else ("", "")
        idle = False
        if silent:
            note = f"No sound from {self.mic.name}"
        elif final or opened:
            note = ""
        elif self.dictation.asks:
            note = f"Say: {self.dictation.asks}"
        elif note:
            final = last
        elif stays:
            idle = quiet > IDLE * RATE
            note = "Listening. Esc ends it."
        self.show(Shown("listening", final, opened, level, note, typing=True, idle=idle))

    def _answer(self, text: str, note: str) -> tuple[str, float]:
        self.show(Shown("ask", final=text, note=note))
        self.asking = True
        end = time.monotonic() + ASKS
        try:
            while (left := end - time.monotonic()) > 0:
                what, at = self._queue.get(timeout=left)
                if what == "quit":
                    raise _Quit
                if what in ("yes", "cancel", "down", "dictate"):
                    return what, at
        except queue.Empty:
            pass
        finally:
            self.asking = False
        return "late", 0.0

    def _hear(self, session: Any, by: str, began: float) -> str:
        """Until the turn is over; gives why."""
        hands_free = by == "wake"
        heard = 0                       # samples
        loudest, level = float(by == "wake"), 0.0       # the wake word was heard, so there is sound
        said, said_at = "", 0           # the text, and the sample at which it last changed
        over_at: int | None = None      # sample at which the speaker had finished
        stop_at: int | None = None      # and that at which to stop after the key was let go
        released = 0.0
        while True:
            try:
                what, given = self._queue.get(timeout=2.0)
            except queue.Empty:
                raise RuntimeError(f"The microphone gives no sound: {self.mic.name}") from None
            if what in ("cancel", "quit"):
                return what
            if what in ("down", "dictate") and hands_free:
                return "tapped"
            if what == "up" and not hands_free and stop_at is None:
                if given - began < TAP:
                    hands_free = True
                else:
                    stop_at, released = heard + int(AFTER_RELEASE * RATE), given
            if what == "sound" and given[0] == self._opening:
                sound = self._more(given[1])
                heard += len(sound)
                peak = float(np.abs(sound).max())
                loudest, level = max(loudest, peak), max(peak, level * 0.8)
                session.push(sound)
                self._blocks.append(sound)
                final, opened = session.final, session.open
                if by == "wake":        # only what comes after it
                    final, whole = self._after(session, final), self._after(session, session.text)
                    opened = whole[len(final):].strip() if whole.startswith(final) else opened
                text = " ".join(part for part in (final, opened) if part)
                note = f"No sound from {self.mic.name}" if heard > 1.5 * RATE and loudest < SILENT else ""
                self.show(Shown("listening", final, opened, level, note))
                if session.rests and text:
                    over_at = over_at or heard
                else:
                    over_at = None
                if hands_free and over_at and heard - over_at >= AFTER_TURN * RATE:
                    return "finished"
                if text != said:
                    said, said_at = text, heard
                if hands_free and said and heard - said_at >= NO_MORE * RATE:
                    return "finished"
                if hands_free and not said and heard > NOTHING_SAID * RATE:
                    return "nothing"
                if heard > LONGEST * RATE:
                    return "long"
            if stop_at is not None and (heard >= stop_at or time.monotonic() - released > 1.0):
                return "released"
