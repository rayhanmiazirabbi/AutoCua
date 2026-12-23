"""Who has the Agent screen, the agent or the user, and what the agent is told after. No window or desktop is used."""
import threading
import time

import pytest

pytest.importorskip("interception", reason="needs the Windows requirements")

from AutoCua.agent_screen.windows import turns, viewer  # noqa: E402
from AutoCua.windows.controller import service as desk  # noqa: E402
from AutoCua.windows.controller.view import ControllerView  # noqa: E402


class Visit:
    """The user has the screen from `with` on, till its end."""

    def __init__(self, patience=0.0):
        self.patience, self.over, self.there = patience, threading.Event(), threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        with turns.user_works(self.patience):
            self.there.set()
            self.over.wait(10)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.over.set()
        self.thread.join(5)


@pytest.fixture
def view(monkeypatch):
    view = ControllerView()
    view.control = "agent_screen"
    view.pressed = []
    monkeypatch.setattr(view.controller_service, "click",
                        lambda i: view.pressed.append(i) or {"status": "success", "action": "click"})
    view.set_elements({"1": {"name": "OK"}})
    return view


CLICK = [{"type": "left_click", "id": "1"}]


def test_the_agent_waits_while_the_user_has_the_screen(view):
    with Visit() as visit:
        assert visit.there.wait(2)
        agent = threading.Thread(target=view.route_action, args=(CLICK,), daemon=True)
        agent.start()
        agent.join(0.4)
        assert agent.is_alive() and not view.pressed
    agent.join(2)
    assert not agent.is_alive() and not view.pressed        # it was chosen before the visit


def test_after_a_visit_the_agent_has_to_look_again(view):
    assert view.route_action(CLICK)["status"] != "error"
    with Visit() as visit:
        visit.there.wait(2)
    refused = view.route_action(CLICK)
    assert refused["status"] == "error" and "Look at the screen again" in refused["message"]
    assert not view.controller_service.elements_mapping     # the old ids are gone
    view.set_elements({"1": {"name": "OK"}})
    view.route_action(CLICK)
    assert view.pressed == ["1", "1"]


def test_the_action_going_on_ends_before_the_user_has_the_screen(view):
    with turns.agent_acts():
        visit = Visit(patience=5)
        visit.thread.start()
        assert not visit.there.wait(0.3)
        assert turns.state() == "taking" and not turns.user_there()
    assert visit.there.wait(2) and turns.state() == "user"
    visit.__exit__()


def test_an_action_that_hangs_does_not_keep_the_user_out_and_can_press_nothing_more():
    with turns.agent_acts():
        with Visit(patience=0.1) as visit:
            assert visit.there.wait(2)
            with pytest.raises(desk._NotDone):
                desk._on_second_desktop(lambda: None)
            with pytest.raises(desk._NotDone):
                desk._agent_screen_still_wanted()


def test_stop_ends_the_wait(view):
    view.stop_event = threading.Event()
    with Visit() as visit:
        visit.there.wait(2)
        threading.Timer(0.2, view.stop_event.set).start()
        began = time.monotonic()
        assert view.route_action(CLICK)["status"] == "stopped"
        assert time.monotonic() - began < 2


def test_one_visit_at_a_time_and_a_wait_with_a_limit():
    with Visit() as visit:
        visit.there.wait(2)
        with pytest.raises(turns.UserHasIt):
            with turns.user_works():
                pass
        assert turns.user_there()                           # the refused one ended nothing
        assert not turns.wait_for_user(0.1)
    assert turns.wait_for_user(0.1)


def test_a_failed_take_over_gives_the_screen_back(monkeypatch):
    from AutoCua.agent_screen.windows import service

    def fail(app):
        raise desk._NotDone("no")

    monkeypatch.setattr(service, "running", lambda: object())
    monkeypatch.setattr(service, "parked_front", lambda: None)
    monkeypatch.setattr(desk, "_agent_screen_push", fail)
    with pytest.raises(desk._NotDone):
        viewer.take_over(0)
    assert turns.wait_for_user(0) and not turns.user_there()


@pytest.mark.parametrize("room, place", [((800, 500), (0, 0, 800, 500)), ((800, 700), (0, 100, 800, 500)),
                                         ((1000, 500), (100, 0, 800, 500))])
def test_the_picture_keeps_its_shape(room, place):
    assert viewer._fitted((1600, 1000), room) == place


def test_the_button_is_only_there_when_it_can_be_pressed():
    assert not viewer._words(False, "idle", "")[2]
    assert not viewer._words(True, "user", "")[2] and not viewer._words(True, "taking", "")[2]
    assert viewer._words(True, "working", "")[2] and viewer._words(True, "idle", "it failed")[0] == "it failed"


# ---- what the user is told of the agent

def test_the_user_reads_what_the_agent_does_but_not_what_it_types(view):
    view.set_elements({"1": {"name": "Save"}, "2": {"name": "hunter2"}}, "Notepad")
    assert view._told({"type": "left_click", "id": "1"}) == "Clicking 'Save' in Notepad"
    for item in ({"type": "input", "id": "2", "text": "hunter2"}, {"type": "typewrite", "text": "hunter2"}):
        assert "hunter2" not in view._told(item)
    assert view._told({"type": "hotkey", "value": "ctrl+s"}) == "Pressing ctrl+s in Notepad"
    view.route_action([{"type": "left_click", "id": "1"}])
    assert turns.told()[2] == "Clicking 'Save' in Notepad"


def test_a_command_counts_as_work_but_does_not_hold_a_take_over():
    turns.tell(who="claude-code", purpose="Fix the logo", doing="Starting")
    with turns.busy("Running a command"):
        assert turns.state() == "working" and turns.told()[3] == 0
        began = time.monotonic()
        with turns.user_works(5):
            assert time.monotonic() - began < 1
    assert turns.told()[:3] == ("claude-code", "Fix the logo", "Running a command")


def test_the_words_for_the_user():
    assert viewer._doing(("claude-code", "", "Clicking 'Save'", 5), True) == "claude-code: Clicking 'Save'"
    assert viewer._doing(("", "", "", 60 * 75), False) == "The agent has done nothing for 1 h 15 min"
    title, text = viewer._notice(("claude-code", "Fix the logo", "Starting", 0), False)
    assert title == "claude-code started the Agent Screen" and text.startswith("Fix the logo\n")
    assert "is back on" in viewer._notice(("", "", "", 0), True)[0]
    title, text = viewer._notice(("x" * 90, "y" * 900, "", 0), True)
    assert len(title) < 64 and len(text) < 256
