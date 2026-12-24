"""Whose turn it is on the Agent screen: the agent's, or the user's.

The user may take the Agent screen over at any moment (the viewer's button, viewer.py), do something there
themselves, and hand it back. The agent must not click, type or look meanwhile, and what it knew of the screen
is old afterwards. So each of its actions and scans is a turn (`agent_acts`): it waits while the user has the
screen, and the user gets it once the turn going on is over. `visits` counts the times it was handed back: an
action chosen before the last one is refused (ControllerView in windows/controller/view.py).

It also keeps what the user is told of the agent (viewer.py): who it is, what it is there for, what it does now and
how long it has done nothing. Typed text and commands are never in it.

Nothing here touches a window: this is only the bookkeeping.
"""
import contextlib
import threading
import time

_change = threading.Condition()     # told of each change of what is below
_acting = 0                         # the agent's turns going on now
_acted = 0.0                        # when the last one ended (time.monotonic)
_wanted = False                     # the user takes the screen, or has it: the agent starts nothing new
_there = False                      # the user has it: what the agent still does must not go through
_visits = 0                         # how often the user has handed it back
_busy = 0                           # programs and commands being started there: not turns, a take over does not wait for them
_who = _purpose = _doing = ""       # the agent's name, what it said it is there for, what it does (or did last)
_heard = time.monotonic()           # when an agent was last heard of


_hand = threading.local()           # whether what this thread does there is the user's own doing


class UserHasIt(RuntimeError):
    """The user has the Agent screen."""


def user_there():
    """Whether the user has the Agent screen now: nothing but what they do themselves (users_hand) goes through."""
    return _there and not is_users_hand()


def is_users_hand():
    return getattr(_hand, "users", False)


@contextlib.contextmanager
def users_hand():
    """What this thread does there in a `with` is the user's own click or key, from the control app (hands.py)."""
    before, _hand.users = is_users_hand(), True
    try:
        yield
    finally:
        _hand.users = before


def visits():
    """How often the user has handed the Agent screen back."""
    return _visits


def state():
    """For the viewer: "user", "taking" (the agent's turn is to end first), "working" or "idle"."""
    with _change:
        if _there:
            return "user"
        if _wanted:
            return "taking"
        return "working" if _acting or _busy or time.monotonic() - _acted < 2.0 else "idle"


def tell(who=None, purpose=None, doing=None):
    """An agent was heard of. What is None stays as it was."""
    global _who, _purpose, _doing, _heard
    with _change:
        _who = _who if who is None else " ".join(who.split())
        _purpose = _purpose if purpose is None else " ".join(purpose.split())
        _doing = _doing if doing is None else " ".join(doing.split())
        _heard = time.monotonic()


def told():
    """(who, purpose, doing, seconds since an agent was last heard of)."""
    with _change:
        quiet = 0.0 if _acting or _busy else max(0.0, time.monotonic() - _heard)
        return _who, _purpose, _doing, quiet


@contextlib.contextmanager
def busy(doing):
    """Something of the agent's that may take long and is no turn: the user can take the screen over meanwhile."""
    global _busy, _acted
    tell(doing=doing)
    with _change:
        _busy += 1
    try:
        yield
    finally:
        with _change:
            _busy -= 1
            _acted = time.monotonic()
        tell()


def wait_for_user(seconds=None, stop_event=None):
    """Wait till the user has handed the Agent screen back. False when they have not in `seconds` (None: no
    limit), or once `stop_event` is set."""
    end = None if seconds is None else time.monotonic() + seconds
    with _change:
        while _wanted:
            if stop_event is not None and stop_event.is_set():
                return False
            left = 0.25 if end is None else min(0.25, end - time.monotonic())
            if left <= 0:
                return False
            _change.wait(left)
    return True


@contextlib.contextmanager
def agent_acts(stop_event=None, doing=None):
    """One turn of the agent's: it starts once the user does not have the screen. UserHasIt when the run was
    stopped while it waited."""
    global _acting, _acted
    while True:
        if not wait_for_user(stop_event=stop_event):
            raise UserHasIt("the user has the Agent screen")
        with _change:
            if not _wanted:                 # not taken in between
                _acting += 1
                break
    tell(doing=doing)
    try:
        yield
    finally:
        tell()
        with _change:
            _acting -= 1
            _acted = time.monotonic()
            _change.notify_all()


@contextlib.contextmanager
def user_works(patience=0.0):
    """The user has the screen for the time of a `with`. The agent's turn going on gets `patience` seconds to
    end; after that the user has it all the same, and what that turn still tries is refused. UserHasIt when
    they have it already."""
    global _wanted, _there, _visits
    with _change:
        if _wanted:
            raise UserHasIt("the user has the Agent screen already")
        _wanted = True
        _change.notify_all()
    try:
        with _change:
            _change.wait_for(lambda: _acting == 0, patience)
            _there = True
        yield
    finally:
        with _change:
            _visits += _there
            _wanted = _there = False
            _change.notify_all()
