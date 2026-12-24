"""One turn after another: from the shortcut to the text.

Held, the shortcut listens until it is let go. Tapped, it listens until the speaker has finished, or it is tapped again.
Everything comes through one queue to one thread, so nothing here needs a lock."""

from __future__ import annotations

import logging
import queue
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

import numpy as np

from .recognizer import RATE, Recognizer

TAP = 0.35                      # seconds: held for less is a tap
AFTER_RELEASE = 0.2             # the last word often ends just after the key is let go
AFTER_TURN = 0.5                # quiet after the recognizer says that the speaker has finished
NOTHING_SAID = 8.0
LONGEST = 60.0
SILENT = 1e-4                   # a microphone that is off or muted gives less than this
logger = logging.getLogger("autocua_voice")


@dataclass
class Shown:
    """What the overlay shows. `state`: opening, listening, done, cancelled, nothing or error."""
    state: str
    final: str = ""
    open: str = ""
    level: float = 0.0
    note: str = ""


class Listener:
    def __init__(self, recognizer: Recognizer, mic: Any, show: Callable[[Shown], None], on_text: Callable[[str], None]):
        self.recognizer, self.mic, self.show, self.on_text = recognizer, mic, show, on_text
        self.listening = False
        self.delay = 0.0        # seconds from the end of the last turn to its text
        self._queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._turn = 0
        self._thread = threading.Thread(target=self._run, name="listener", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._queue.put(("quit", None))
        self._thread.join(5)

    def key(self, what: str, at: float) -> None:
        self._queue.put((what, at))

    def _run(self) -> None:
        while True:
            what, at = self._queue.get()
            if what == "quit":
                return
            if what != "down":          # sound or a key that is late
                continue
            self.listening = True
            try:
                if not self._listen(at):
                    return
            except Exception as e:
                logger.exception("a turn failed")
                self.show(Shown("error", note=str(e)))
            finally:
                self.listening = False

    def _listen(self, began: float) -> bool:
        """One turn. False when the program ends."""
        self._turn += 1
        turn = self._turn
        self.show(Shown("opening"))
        session = self.recognizer.session()
        try:
            self.mic.open(lambda block: self._queue.put(("sound", (turn, block))))
            how = self._hear(session, turn, began)
            self.mic.close()            # before the last pass: the light goes off as soon as it is over
            ended = time.monotonic()
            if how in ("cancel", "quit"):
                self.show(Shown("cancelled"))
                return how != "quit"
            text = session.finish()
            self.delay = time.monotonic() - ended
            self.show(Shown("done", final=text) if text else Shown("nothing", note="Nothing was heard"))
            if text:
                self.on_text(text)
            return True
        finally:
            self.mic.close()
            session.close()

    def _hear(self, session: Any, turn: int, began: float) -> str:
        """Until the turn is over; gives why."""
        hands_free = False
        heard = 0                       # samples
        loudest = level = 0.0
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
            if what == "down" and hands_free:
                return "tapped"
            if what == "up" and not hands_free and stop_at is None:
                if given - began < TAP:
                    hands_free = True
                else:
                    stop_at, released = heard + int(AFTER_RELEASE * RATE), given
            if what == "sound" and given[0] == turn:
                blocks = [given[1]]
                while self._queue.queue and self._queue.queue[0][0] == "sound":     # catch up in one go
                    more_turn, block = self._queue.get()[1]
                    if more_turn == turn:
                        blocks.append(block)
                sound = np.concatenate(blocks)
                heard += len(sound)
                peak = float(np.abs(sound).max())
                loudest, level = max(loudest, peak), max(peak, level * 0.8)
                session.push(sound)
                note = f"No sound from {self.mic.name}" if heard > 1.5 * RATE and loudest < SILENT else ""
                self.show(Shown("listening", session.final, session.open, level, note))
                if session.turn_over and session.final and not session.open:
                    over_at = over_at or heard
                else:
                    over_at = None
                if hands_free and over_at and heard - over_at >= AFTER_TURN * RATE:
                    return "finished"
                if hands_free and not session.text and heard > NOTHING_SAID * RATE:
                    return "nothing"
                if heard > LONGEST * RATE:
                    return "long"
            if stop_at is not None and (heard >= stop_at or time.monotonic() - released > 1.0):
                return "released"
