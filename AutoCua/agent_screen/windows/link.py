"""How the control app (autocua_desktop) sees and takes over the Agent screen of each process that has one.

Such a process listens on a named pipe of its own, whose name says the data folder and the process. The app finds the pipes,
and so all Agent screens, by asking Windows for their names: nothing is written down, and nothing is left behind by a process
that has ended. Each side proves to the other that it knows the key in <data folder>/control/screens.key, before a word is
said (multiprocessing's own handshake). What is said is JSON, a picture its JPEG bytes: nothing is unpickled.

The user has the Agent screen as long as the connection that took it over is open: when the app ends, however it ends, the
agent goes on."""
import hashlib
import io
import json
import logging
import os
import re
import secrets
import threading
import time
from multiprocessing import AuthenticationError
from multiprocessing.connection import Client, Listener, answer_challenge, deliver_challenge

from ... import data_root

logger = logging.getLogger(__name__)
_PIPES = "\\\\.\\pipe\\"
_PATIENCE = 10.0                    # seconds the agent's action going on gets to end before the user has the screen
_SEEN = 4.0                         # seconds after a picture was asked for that the user still counts as watching
_started = time.time()
_serving = threading.Lock()
_listener = None
_prepared = threading.Event()
_watched = (0.0, None)              # when a picture was last asked for, and the app's window
_visit = None                       # the user's visit from the app


def _prefix():
    where = os.path.normcase(str(data_root().resolve()))
    return "AutoCuaScreen-" + hashlib.sha256(where.encode()).hexdigest()[:16] + "-"


def _key():
    """The key, made on first use. Whoever comes second takes the first one's."""
    path = data_root() / "control" / "screens.key"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(path, "x", encoding="ascii") as file:
            file.write(secrets.token_urlsafe(32))
    except FileExistsError:
        pass
    for _ in range(20):
        key = path.read_text(encoding="ascii").strip()
        if key:
            return key.encode("ascii")
        time.sleep(0.01)            # the other one is writing it now
    raise OSError(f"{path} is empty: delete it")


# ---- the app's side

def there():
    """The ids of the processes that have, or had, an Agent screen."""
    own = re.compile(re.escape(_prefix()) + r"(\d+)")
    return sorted(int(found[1]) for found in map(own.fullmatch, os.listdir(_PIPES)) if found)


class Line:
    """A connection to one process: one question at a time. OSError when it is gone or does not answer.
    With a `wait` of None there is no limit."""

    def __init__(self, pid):
        self._lock = threading.Lock()
        try:
            self._line = Client(f"{_PIPES}{_prefix()}{int(pid)}", "AF_PIPE")
            for step in (answer_challenge, deliver_challenge):
                if step is answer_challenge and not self._line.poll(3):     # it hangs: not to be waited for
                    raise EOFError("no answer")
                step(self._line, _key())
        except (EOFError, AuthenticationError) as e:
            raise OSError(f"the Agent Screen's process refused: {e!r}") from e

    def ask(self, what, wait=10.0, **given):
        """(what it told, the picture's bytes or None). RuntimeError with its words when it could not do it."""
        with self._lock:
            try:
                self._line.send_bytes(json.dumps({"do": what, **given}).encode())
                if not self._line.poll(wait):
                    raise OSError("the Agent Screen's process does not answer")
                told = json.loads(self._line.recv_bytes())
                data = self._line.recv_bytes() if told.pop("picture", False) else None
            except (EOFError, OSError) as e:
                self._line.close()      # a late answer must not be taken for the next one's
                raise OSError(str(e) or "the Agent Screen's process has ended") from e
        if "error" in told:
            raise RuntimeError(told["error"])
        return told, data

    def close(self):
        self._line.close()


# ---- the side of the process with the Agent screen

def serve():
    """Listen from now on, till the process ends."""
    global _listener
    with _serving:
        if _listener is None:
            _key()
            _listener = Listener(f"{_PIPES}{_prefix()}{os.getpid()}", "AF_PIPE")
            threading.Thread(target=_accept, name="autocua-link", daemon=True).start()
            threading.Thread(target=_prepare, name="autocua-link-prepare", daemon=True).start()


def _prepare():
    """What the user works there with takes seconds to load the first time: before it is asked for."""
    from . import hands  # noqa: F401
    _prepared.set()


def _accept():
    while True:
        try:
            line = _listener.accept()
        except OSError as e:
            logger.debug("Agent screen: a connection failed: %r", e)
            time.sleep(0.1)
            continue
        threading.Thread(target=_talk, args=(line,), name="autocua-link-talk", daemon=True).start()


def watcher():
    """The control app's window, while it shows this process's Agent screen; else None."""
    at, hwnd = _watched
    return hwnd if hwnd and time.monotonic() - at < _SEEN else None


class _Visit:
    """The user has the Agent screen, till over() or till it is gone."""

    def __init__(self):
        self._over, self._there, self._error = threading.Event(), threading.Event(), None
        self.thread = threading.Thread(target=self._run, name="autocua-visit", daemon=True)
        self.thread.start()
        self._there.wait(_PATIENCE + 5)
        if self._error:
            raise RuntimeError(str(self._error))

    def _run(self):
        from . import hands, service, turns
        try:
            with turns.user_works(_PATIENCE):
                logger.info("Agent screen: the user takes it over in the control app")
                self._there.set()
                while not self._over.wait(1.0) and service.running() is not None:
                    pass
                hands.let_go()
            logger.info("Agent screen: the user handed it back")
        except Exception as e:
            self._error = e
        finally:
            self._there.set()

    def on(self):
        return self.thread.is_alive()

    def over(self):
        self._over.set()
        self.thread.join(5)


class _Film:
    """The newest picture of the film, kept while the app asks for it."""

    def __init__(self, edge):
        self.edge, self._number, self._picture, self._over = edge, 0, None, False
        self._came = threading.Condition()
        threading.Thread(target=self._run, name="autocua-link-film", daemon=True).start()

    def _run(self):
        from . import service
        one = service.running()
        film = one.pictures(self.edge) if one else iter(())
        try:
            for picture in film:
                with self._came:
                    self._number, self._picture = self._number + 1, picture
                    self._came.notify_all()
                    if self._over:
                        break
        except Exception as e:
            logger.debug("Agent screen: the control app's film stopped: %r", e)
        finally:
            if one:
                film.close()
            with self._came:
                self._over = True
                self._came.notify_all()

    def going(self):
        return not self._over

    def end(self):
        with self._came:
            self._over = True

    def after(self, seen, wait=1.0):
        """(its number, the picture) once there is one newer than `seen`; (seen, None) when none comes."""
        with self._came:
            self._came.wait_for(lambda: self._number != seen or self._over, wait)
            return (self._number, self._picture) if self._number != seen else (seen, None)


def _jpeg(picture, quality):
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=quality)
    return out.getvalue()


class _Talk:
    """What one connection may ask: each method's name is what `do` says."""

    def __init__(self):
        self.film, self.visit = None, None

    def end(self):
        if self.film:
            self.film.end()
        if self.visit:
            self.visit.over()

    @staticmethod
    def _screen():
        from . import service
        one = service.running()
        if one is None:
            raise RuntimeError("The Agent Screen is off.")
        return one

    @staticmethod
    def _seen(given):
        global _watched
        _watched = (time.monotonic(), given.get("window"))

    def state(self, _given):
        from . import service, turns
        one = service.running()
        told = {"pid": os.getpid(), "started": _started, "running": one is not None}
        if one is None:
            return told
        who, purpose, doing, quiet = turns.told()
        windows = []
        if _prepared.is_set():
            from . import hands
            windows = hands.windows()
        return {**told, "name": service._DESKTOP, "size": [one.screen["width"], one.screen["height"]], "turn": turns.state(),
                "here": _visit is not None and _visit.on(), "who": who, "purpose": purpose, "doing": doing, "quiet": round(quiet),
                "opened": one.opened(), "windows": windows}

    def picture(self, given):
        """The screen now, small."""
        picture = self._screen().shot(artwork=False)
        self._seen(given)
        edge = max(100, min(1280, int(given.get("edge") or 480)))
        picture.thumbnail((edge, edge))
        return {}, _jpeg(picture, 75)

    def next(self, given):
        """The film's next picture, once it shows something else than number `seen`."""
        self._screen()
        self._seen(given)
        edge = int(given.get("edge") or 1280)
        if self.film is None or not self.film.going() or self.film.edge != edge:
            if self.film:
                self.film.end()
            self.film, given = _Film(edge), {}
        number, picture = self.film.after(given.get("seen") or 0)
        return {"seen": number}, _jpeg(picture, 82) if picture else None

    def take(self, _given):
        global _visit
        self._screen()
        if self.visit is None or not self.visit.on():
            self.visit = None
            self.visit = _visit = _Visit()
        return {}

    def give(self, _given):
        if self.visit:
            self.visit.over()
        self.visit = None
        return {}

    def input(self, given):
        from . import hands
        if self.visit is None or not self.visit.on():
            raise RuntimeError("Take the Agent Screen over first.")
        return {"failed": hands.do(given["events"])}

    def whole(self, _given):
        """The user's real screen goes there. The answer comes once they are back."""
        from . import viewer
        viewer.take_over()
        return {}

    def close(self, _given):
        from . import service, turns
        if turns.user_there():
            raise RuntimeError("Hand the Agent Screen back first.")
        logger.info("Agent screen: the user closes it in the control app")
        service.stop()
        return {}


_CAN = ("state", "picture", "next", "take", "give", "input", "whole", "close")


def _talk(line):
    talk = _Talk()
    try:
        key = _key()
        deliver_challenge(line, key)
        answer_challenge(line, key)
        while True:
            given = json.loads(line.recv_bytes(1_000_000))
            picture = None
            try:
                if given.get("do") not in _CAN:
                    raise ValueError("there is no such question")
                told = getattr(talk, given["do"])(given)
                if isinstance(told, tuple):
                    told, picture = told
            except Exception as e:
                if not isinstance(e, RuntimeError):
                    logger.warning("Agent screen: the control app's %s: %r", given.get("do"), e)
                told, picture = {"error": str(e) or type(e).__name__}, None
            line.send_bytes(json.dumps({**told, "picture": picture is not None}).encode())
            if picture is not None:
                line.send_bytes(picture)
    except (EOFError, OSError, AuthenticationError, ValueError) as e:
        logger.debug("Agent screen: a connection ended: %r", e)
    finally:
        talk.end()
        line.close()
