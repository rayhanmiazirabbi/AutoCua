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


@pytest.mark.parametrize("window, title, name", [
    ("illustrator", "a.ai @ 50 % (RGB/Preview) ", "a.ai"),
    ("illustrator", "a (2).ai* @ 93.51 % (CMYK/GPU Preview)", "a (2).ai"),
    ("illustrator", "a.ai @ 50 % (RGB/Outline)", "a.ai"),
    ("illustrator", "a.ai @ 50 % (RGB/CPU Preview) ", None),
    ("illustrator", "CPU.ai* @ 50 % (RGB/Preview)", "CPU.ai"),
    ("illustrator", "Adobe Illustrator 2021", None),
    ("Photoshop", "a.psd @ 50% (Layer 1, RGB/8)", None),
])
def test_a_document_the_graphics_card_draws_is_known_by_its_title(monkeypatch, window, title, name):
    monkeypatch.setattr(desk, "_agent_screen_class", lambda hwnd: window)
    monkeypatch.setattr(desk, "_agent_screen_text", lambda read, hwnd: title)
    assert desk._agent_screen_gpu_document(TOP) == name


@pytest.fixture
def illustrator(app, monkeypatch):
    """Illustrator with a document the graphics card draws; ctrl+e changes it unless `works` is False."""
    app.update(name="a.ai", works=True, enabled=True, shown=[TOP], pressed=[], kind="OWL.Dock")
    monkeypatch.setattr(desk._user32, "IsWindowEnabled", staticmethod(lambda hwnd: app["enabled"]), raising=False)
    monkeypatch.setattr(desk, "_agent_screen_gpu_document", lambda top: app["name"])
    monkeypatch.setattr(desk, "_agent_screen_windows", lambda: app["shown"])
    monkeypatch.setattr(desk, "_agent_screen_in_menu", lambda thread: False)
    monkeypatch.setattr(desk, "_agent_screen_class", lambda hwnd: app["kind"])
    monkeypatch.setattr(desk, "_agent_screen_wait", lambda seconds, met: met())
    monkeypatch.setattr(desk, "_agent_screen_read_out", lambda *_: True)
    monkeypatch.setattr(desk, "_agent_screen_stays", {})

    def press(keys):
        app["pressed"].append((app["focus"], keys[-1]))
        if app["works"]:
            app["name"] = None

    monkeypatch.setattr(hotkey, "_press_on_agent_screen", press)
    return app


def test_artwork_is_shown_once_and_the_keyboard_goes_back(illustrator):
    illustrator["focus"] = PANEL
    assert desk._agent_screen_show_artwork() is True
    assert illustrator["pressed"] == [(CANVAS, "ctrl+e")] and illustrator["focus"] == PANEL
    assert desk._agent_screen_show_artwork() is False and len(illustrator["pressed"]) == 1


def test_a_press_lost_while_illustrator_starts_is_made_again_later(illustrator, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(desk.time, "monotonic", lambda: now[0])
    illustrator["works"] = False
    assert desk._agent_screen_show_artwork() is False and desk._agent_screen_show_artwork() is False
    assert len(illustrator["pressed"]) == 1         # not at once: the first press may still arrive
    now[0] += 2.1
    illustrator["works"] = True
    assert desk._agent_screen_show_artwork() is True and len(illustrator["pressed"]) == 2


def test_a_document_that_never_changes_is_left_after_six_presses(illustrator, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(desk.time, "monotonic", lambda: now[0])
    illustrator["works"] = False
    for _ in range(12):
        desk._agent_screen_show_artwork()
        now[0] += 1000
    assert len(illustrator["pressed"]) == 6


@pytest.mark.parametrize("wanted, tried", [({}, 1), ({"artwork": False}, 0)])
def test_every_picture_for_the_agent_shows_the_artwork(monkeypatch, wanted, tried):
    from AutoCua.agent_screen.windows import service as screen
    asked = []
    monkeypatch.setattr(screen, "parked_front", lambda: None)
    monkeypatch.setattr(desk, "_on_second_desktop", asked.append)
    shown = screen.AgentScreen.__new__(screen.AgentScreen)
    monkeypatch.setattr(shown, "_taken", lambda: "pixels", raising=False)
    monkeypatch.setattr(shown, "_picture", lambda taken: taken, raising=False)
    assert shown.shot(**wanted) == "pixels" and asked == [desk._agent_screen_show_artwork] * tried


@pytest.mark.parametrize("state", [{"enabled": False}, {"shown": [PANEL, TOP]}, {"focus": PANEL, "kind": "Edit"},
                                   {"canvas": None}, {"name": None}])
def test_nothing_is_pressed_under_a_dialog_a_menu_or_a_text_box(illustrator, state):
    illustrator.update(state)
    assert desk._agent_screen_show_artwork() is False and illustrator["pressed"] == []
