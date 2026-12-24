"""What is done with what was said: the built-in and the user's own commands here at once, anything else by an agent, if there is one."""

from __future__ import annotations

import logging
import os
import queue
import re
import subprocess
import threading
import time
from typing import Any, Callable

from .apps import Apps, launch
from .keyboard import keys_of
from .listener import Shown
from .mapping import Match, find, is_stop, kind_of, plain
from .server import Server, Trouble

logger = logging.getLogger("autocua_voice")
_OPEN = re.compile(r"(?:open|launch|start)(?: up)?(?: the)? (.+?)(?: app| program)?")
# What cannot be taken back, or reaches other people. A list of words catches the usual ways to say it and not every one.
_RISKY = re.compile(
    r"\b(?:(?:send|e-?mail|mail|messag|text|repl[yi]|respond|forward|post|publish|tweet|shar|submit|upload|delet|remov|eras|wip|format|clear|"
    r"empty|trash|discard|overwrit|replac|uninstall|install|buy|order|purchas|pay|transfer|donat|book|subscrib|unsubscrib|cancel|sign|accept|"
    r"approv|confirm|agree|restart|reboot|kill)(?:e|es|s|ing|ting|ping)?|check ?out|get rid|throw away|shut ?down|turn off|log ?(?:out|off)|passwords?)\b")
_MORE = ("\n\n(The user said this aloud and some words may be misheard. Do only what it asks. If it is unclear, or would need something "
         "sent, deleted, bought or published that it does not ask for, do not do that: end and say why.)")
NO_MODEL = "No command is like that. Without a model only commands work."


class Commands:
    def __init__(self, server: Server, apps: Apps, show: Callable[[Shown], None], busy: Callable[[], bool] = lambda: False,
                 open_app: Callable[[str], None] = launch, say: Callable[[str], None] = lambda line: None,
                 always_ask: bool = False, aloud: Callable[[str], None] = lambda text: None, own: list[dict[str, Any]] | None = None, keyboard: Any = None,
                 dictate: Callable[[], None] = lambda: None, **agent: str):
        """`busy`: the overlay is needed for a turn. `say`: for whoever looks at the console. `always_ask`: before each
        agent. `aloud` says what an agent answers. `own`: the user's commands, as in config. `keyboard`: for those that type. `dictate` starts a dictation. `agent`: provider, model and mode of the
        runs. Without a model, or a key for it, there are only commands."""
        self.server, self.apps, self.show, self.busy, self.open_app, self.agent = server, apps, show, busy, open_app, agent
        self.say, self.always_ask, self.aloud = say, always_ask, aloud
        self.own, self.keyboard, self.dictate = own or [], keyboard, dictate
        self.job = ""                   # the run that was started by voice last, while it goes
        self._work: queue.Queue[str | None] = queue.Queue()
        self._thread = threading.Thread(target=self._run, name="commands", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        """What agents do goes on."""
        self._work.put(None)
        self._thread.join(3)

    def agents(self) -> bool:
        return bool(self.agent.get("model")) and self.server.has_key(self.agent.get("provider", ""))

    def _own(self, text: str) -> Match | None:
        """The user's command that is meant. One that is only like it counts when nothing else fits, and is asked about."""
        if is_stop(text):
            return None
        match = find(self.own, text)
        if match or kind_of(text) != "task" or self._app(text):
            return match
        return find(self.own, text, 0.9 if self.agents() else 0.8)

    def known(self, text: str) -> bool:
        return kind_of(text) != "task" or find(self.own, text) is not None or self._app(text) is not None

    def question(self, text: str) -> str:
        """What to ask before it is done, "" for nothing."""
        if is_stop(text):
            return ""
        own = self._own(text)
        if own and own.do == "agent" and not self.agents():
            return ""                   # it is refused
        if own and (not own.sure or own.ask):
            return f"{'Did you mean' if not own.sure else 'Do'} \"{own.phrase}\"? Enter: yes. Esc: no."
        if own:
            task = own.what if own.do == "agent" and (own.filled or self.always_ask) else ""
        else:
            task = text if kind_of(text) == "task" and not self._app(text) else ""
        # The list has English words only: a task in other letters is always asked about.
        if task and self.agents() and (self.always_ask or _RISKY.search(plain(task)) or not plain(task).isascii()):
            return "Have an agent do this? Enter: yes. Esc: no."
        return ""

    def take(self, text: str, how: str) -> None:
        """On the listener's thread. Whose voice it was is the listener's matter: without an enrolled one, anyone's counts."""
        if is_stop(text):               # here and now, and from anyone
            try:
                self.server.stop_all()
                self.job = ""
                self._tell(text, "Everything is stopped. To resume, right-click AutoCua's icon by the clock.")
            except Exception as e:
                logger.exception("stop")
                self._tell(text, f"The stop failed: {e}. Press Ctrl+Alt+F12.", bad=True)
        else:
            self._work.put(text)

    def _tell(self, text: str, note: str, bad: bool = False) -> None:
        self.say(f"   {note}")
        self.show(Shown("error" if bad else "told", final=text, note=note))

    def _run(self) -> None:
        while True:
            try:
                given = self._work.get(timeout=2.0 if self.job else None)
            except queue.Empty:
                self._look()
                continue
            if given is None:
                return
            text = given
            try:
                if note := self._do(text):      # "": what it started shows itself
                    self._tell(text, note)
            except Trouble as e:
                self._tell(text, str(e), bad=True)
            except Exception as e:
                logger.exception("a command failed")
                self._tell(text, f"{type(e).__name__}: {e}", bad=True)

    def _app(self, text: str) -> tuple[str, str] | None:
        said = _OPEN.fullmatch(plain(text))
        return self.apps.find(said[1]) if said else None

    def _do(self, text: str) -> str:
        if own := self._own(text):
            return self._do_own(own)
        kind = kind_of(text)
        if kind == "status":
            return self._status()
        if kind == "resume":
            raise Trouble("Voice cannot resume. Right-click AutoCua's icon by the clock.")
        if kind == "cancel":
            if not self.job:
                raise Trouble("No agent was started by voice.")
            self.server.end(self.job)
            self.job = ""
            return "The agent was ended."
        if app := self._app(text):
            self.open_app(app[1])
            return f"Opening {app[0].title()}"
        if not self.agents():
            raise Trouble(NO_MODEL)
        if len(plain(text).split()) < 2:
            raise Trouble("That is no command. Say what to do in a few words.")
        return self._have_done(text)

    def _have_done(self, task: str) -> str:
        if not self.agents():
            raise Trouble("This needs an agent, and no model is set, or no key for it.")
        self.job = self.server.start(task + _MORE, **self.agent)
        return "An agent is at work. Say stop to stop it."

    def _do_own(self, own: Match) -> str:
        if own.do == "agent":
            return self._have_done(own.what)
        if own.do == "dictate":
            self.dictate()
            return ""
        if own.do == "open":
            if app := self.apps.find(own.what):
                self.open_app(app[1])
            else:
                try:
                    os.startfile(os.path.expandvars(own.what.strip('"')))
                except OSError as e:
                    raise Trouble(f"{own.what} could not be opened: {e.strerror or e}") from e
        elif own.do == "run":
            subprocess.Popen(own.what, shell=True, cwd=os.path.expanduser("~"), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, creationflags=0x08000000)
        else:
            self.keyboard.free(0.4)
            if own.do == "keys":
                self.keyboard.press(keys_of(own.what))
            else:
                self.keyboard.type(own.what)
        return f"{'Opening' if own.do == 'open' else 'Done:'} {own.what[:120]}"

    def _status(self) -> str:
        if self.server.stopped():
            return "AutoCua is stopped. To resume, right-click its icon by the clock."
        going = [run for run in self.server.runs() if run["status"] == "running"]
        if not going:
            return "The server runs. No agent is at work."
        first = going[0]
        more = f" And {len(going) - 1} more." if len(going) > 1 else ""
        return f"At work for {_long(first['elapsed_seconds'])}: {first['task'].split(chr(10))[0][:120]}{more}"

    def _look(self) -> None:
        """Whether the agent has finished."""
        try:
            told = self.server.run(self.job)
        except Trouble as e:
            logger.info("the run: %s", e)
            if "one of this server's" in str(e):        # it was started again since
                self.job = ""
            return
        if told["status"] == "running":
            return
        self.job = ""
        until = time.monotonic() + 60
        while self.busy() and time.monotonic() < until:
            time.sleep(0.1)
        if told["status"] == "stopped":
            self._tell("The agent was stopped.", " ")
        else:
            good = told["status"] == "success"
            note = " ".join(told["message"].split())
            self.aloud(("" if good else "The agent did not succeed. ") + (note or "Done."))
            self._tell("Done." if good else "The agent did not succeed.", note[:300] + ("..." if len(note) > 300 else "") or " ", bad=not good)


def _long(seconds: float) -> str:
    return f"{int(seconds)} seconds" if seconds < 90 else f"{round(seconds / 60)} minutes"
