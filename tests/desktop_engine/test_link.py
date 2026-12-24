"""The control app's way to an Agent screen: the pipe, its key, a visit and its end. No desktop or window is used."""
import json
import threading
import time
from multiprocessing.connection import Client

import pytest

pytest.importorskip("interception", reason="needs the Windows requirements")

from AutoCua.agent_screen.windows import hands, link, service, turns  # noqa: E402
from AutoCua.windows.controller import service as desk  # noqa: E402
from AutoCua.windows.controller.hotkey import service as hotkeys  # noqa: E402


class Screen:
    screen = {"x0": 100, "y0": 0, "width": 1000, "height": 500}

    def opened(self):
        return ["Notepad"]


@pytest.fixture
def line(tmp_path, monkeypatch):
    import os

    monkeypatch.setenv("AutoCua_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(link, "_listener", None)
    monkeypatch.setattr(service, "running", lambda: Screen())
    monkeypatch.setattr(hands, "windows", lambda: [])
    link.serve()
    assert link.there() == [os.getpid()]
    line = link.Line(os.getpid())
    yield line
    line.close()
    assert turns.wait_for_user(3)


def test_it_tells_what_is_so(line):
    told, picture = line.ask("state")
    assert told["running"] and told["opened"] == ["Notepad"] and not told["here"] and picture is None
    with pytest.raises(RuntimeError, match="no such question"):
        line.ask("_screen")


def test_a_wrong_key_gets_nothing(line):
    import os

    with pytest.raises(Exception):
        Client(f"{link._PIPES}{link._prefix()}{os.getpid()}", "AF_PIPE", authkey=b"wrong").recv_bytes()
    assert line.ask("state")[0]["running"]          # the others are served as before


def test_the_user_has_it_till_they_hand_it_back(line, monkeypatch):
    done = []
    monkeypatch.setattr(hands, "do", lambda events: done.append((events, turns.user_there())) or [])
    with pytest.raises(RuntimeError, match="first"):
        line.ask("input", events=[])
    line.ask("take")
    assert turns.user_there() and line.ask("state")[0]["here"]
    line.ask("input", events=[{"do": "text", "text": "a"}])
    assert done == [([{"do": "text", "text": "a"}], True)]
    line.ask("give")
    assert not turns.user_there() and line.ask("state")[0]["turn"] == "idle"


def test_an_app_that_ends_hands_it_back(line):
    import os

    other = link.Line(os.getpid())
    other.ask("take")
    with pytest.raises(RuntimeError, match="already"):
        line.ask("take")
    with pytest.raises(RuntimeError, match="first"):
        line.ask("input", events=[])                # not the one who has it
    other.close()
    assert turns.wait_for_user(3) and not turns.user_there()


def test_only_the_users_own_hand_goes_through_meanwhile(monkeypatch):
    over = threading.Event()

    def visit():
        with turns.user_works():
            over.wait(5)

    thread = threading.Thread(target=visit, daemon=True)
    thread.start()
    while not turns.user_there():
        time.sleep(0.01)
    try:
        with pytest.raises(desk._NotDone):
            desk._on_second_desktop(lambda: 1, parked=True)
        with turns.users_hand():
            assert desk._on_second_desktop(lambda: desk._agent_screen_still_wanted() or "done", parked=True) == "done"
        assert turns.user_there()
    finally:
        over.set()
        thread.join(5)


def test_what_the_user_does_goes_to_its_place_and_one_failure_stops_nothing(monkeypatch):
    seen = []
    monkeypatch.setattr(service, "running", lambda: Screen())

    def click(x, y, event):
        seen.append((x, y))
        if len(seen) == 1:
            raise hands.NotDone("greyed out")

    monkeypatch.setitem(hands._MOUSE, "click", click)
    assert hands.do([{"do": "click", "x": 0.5, "y": 0.5}, {"do": "click", "x": 2, "y": -1}]) == ["greyed out"]
    assert seen == [(600, 250), (1099, 0)]
    with pytest.raises(ValueError):
        hands.do([{"do": "format"}])


def test_the_clipboard_is_the_users_to_use():
    with pytest.raises(ValueError):
        hotkeys._keys_on_agent_screen("ctrl+v")
    assert hotkeys._keys_on_agent_screen("ctrl+v", users=True)[3] == ord("V")
    with pytest.raises(ValueError):
        hotkeys._keys_on_agent_screen("alt+tab", users=True)
