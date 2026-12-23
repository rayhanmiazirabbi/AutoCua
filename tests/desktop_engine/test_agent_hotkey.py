"""Where a shortcut goes on the Agent screen, and what its result says. No window, key or desktop is used."""
import pytest
from PIL import Image

pytest.importorskip("interception", reason="needs the Windows requirements")

from AutoCua.windows.controller import service as desk  # noqa: E402
from AutoCua.windows.controller.hotkey import service as hotkey  # noqa: E402

TOP, CANVAS, PANEL, WEB, HIDDEN = 1, 2, 3, 4, 5


@pytest.fixture
def app(monkeypatch):
    """An app whose web panel runs on a thread of its own. `state["focus"]` is what has the keyboard."""
    state = {"focus": TOP, "canvas": CANVAS}

    class User32:
        IsWindowVisible = staticmethod(lambda hwnd: hwnd != HIDDEN)
        AttachThreadInput = staticmethod(lambda *_: True)
        SetFocus = staticmethod(lambda hwnd: state.update(focus=hwnd))

    monkeypatch.setattr(desk, "_user32", User32)
    monkeypatch.setattr(desk, "_agent_screen_key_target", lambda: (TOP, state["focus"]))
    monkeypatch.setattr(desk, "_agent_screen_thread", lambda hwnd: 20 if hwnd == WEB else 10)
    monkeypatch.setattr(desk, "_agent_screen_canvas", lambda top: state["canvas"])
    monkeypatch.setattr(desk, "_agent_screen_is_inside", lambda inner, outer: False)
    monkeypatch.setattr(desk, "_agent_screen_clicked", None)
    return state


@pytest.mark.parametrize("focus, gets", [(TOP, CANVAS), (WEB, CANVAS), (HIDDEN, CANVAS), (PANEL, PANEL), (CANVAS, CANVAS)])
def test_a_shortcut_goes_to_the_canvas_when_nothing_chosen_has_the_keyboard(app, focus, gets):
    app["focus"] = focus
    assert desk._agent_screen_shortcut_target() == (TOP, gets)


def test_a_web_panel_that_was_clicked_keeps_its_keys(app, monkeypatch):
    app["focus"] = WEB
    monkeypatch.setattr(desk, "_agent_screen_clicked", WEB)
    assert desk._agent_screen_shortcut_target() == (TOP, WEB)


@pytest.mark.parametrize("focus", [TOP, WEB])
def test_an_app_with_no_canvas_is_left_as_it_is(app, focus):
    app.update(focus=focus, canvas=None)
    assert desk._agent_screen_shortcut_target() == (TOP, focus)


@pytest.mark.parametrize("after, said", [("white", "unknown"), ("red", None), (None, None)])
def test_a_shortcut_that_changed_nothing_says_so(monkeypatch, after, said):
    from AutoCua.agent_screen.windows import service as screen
    pictures = [Image.new("RGB", (8, 8), "white")]

    def press(work, **_):
        pictures[0] = Image.new("RGB", (8, 8), after) if after else None

    monkeypatch.setattr(screen, "parked_front", lambda: None)
    monkeypatch.setattr(desk, "_on_second_desktop", press)
    monkeypatch.setattr(hotkey, "_agent_screen_picture", lambda: pictures[0])
    tool = hotkey.HotkeyService()
    tool.agent_screen = True
    result = tool.send("ctrl+0")
    assert result["status"] == "success" and result.get("verification") == said
    assert ("nothing changed" in result.get("message", "")) == (said is not None)
