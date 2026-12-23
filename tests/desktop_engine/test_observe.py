"""Watching an action to its outcome (engine/observe.py), and what the Agent screen's stop ends.

The parts with real clicks need AutoCua's interpreter (AUTOCUA_PYTHON), a built module (AUTOCUA_NATIVE_PYD) and
AUTOCUA_TEST_INPUT=1. They use disposable windows, wait until nobody has touched the machine for 5 s, and stop when
another window comes in front. Each part runs alone: `pytest -k safety`. They share one screen, so not two at once."""
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).parent
PYTHON = os.environ.get("AUTOCUA_PYTHON", sys.executable)
live = pytest.mark.skipif(not (os.environ.get("AUTOCUA_NATIVE_PYD") and os.environ.get("AUTOCUA_TEST_INPUT")),
                          reason="uses the real mouse: set AUTOCUA_TEST_INPUT=1 and AUTOCUA_NATIVE_PYD")


def cases(script, *options, timeout=110):
    run = subprocess.run([PYTHON, str(HERE / script), *options], capture_output=True, text=True, encoding="utf-8",
                         errors="replace", timeout=timeout, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    if "BUSY" in run.stdout:
        pytest.skip(run.stdout[run.stdout.index("BUSY"):].splitlines()[0])
    found = [json.loads(line) for line in run.stdout.splitlines() if line.startswith("{")]
    assert found, run.stdout + run.stderr
    assert not [c for c in found if not c["good"]], run.stderr[-500:]
    return found


@live
@pytest.mark.parametrize("part,count", [("outcomes", 24), ("safety", 15), ("programs", 4), ("web", 8), ("finish", 9), ("then", 9)])
def test_real_actions(part, count):
    assert len(cases("action_child.py", part)) == count


@pytest.mark.skipif(not os.environ.get("AUTOCUA_NATIVE_PYD"), reason="needs a built agent_native.pyd")
def test_stopping_the_agent_screen_leaves_what_the_user_has_a_window_of():
    assert len(cases("ownership_child.py")) == 9


# ---- without a screen: the rules on made-up sights

if importlib.util.find_spec("comtypes") and importlib.util.find_spec("winrt"):
    from AutoCua.windows.engine import events, observe
else:
    observe = None
rules = pytest.mark.skipif(observe is None, reason="needs the Windows requirements")


def test_the_rules_in_the_agents_interpreter():
    """The tests marked `rules`, run by AutoCua's own interpreter when this one has not what they need."""
    if observe is not None or PYTHON == sys.executable:
        pytest.skip("they run here")
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import conftest, test_observe as t\n"
            "for name in dir(t):\n    if name.startswith('test_rule'): getattr(t, name)(); print('ran', name)")
    sys_path = str(Path(pytest.__file__).parents[1])
    run = subprocess.run([PYTHON, "-c", "import sys; sys.path.append(sys.argv[2])\n" + code, str(HERE), sys_path],
                         capture_output=True, text=True, timeout=60)
    assert run.returncode == 0 and run.stdout.count("ran") == 8, run.stdout + run.stderr


def facts(**given):
    return {**{name: None for name in observe._PROPS}, "id": (1,), "rect": (100, 100, 200, 130), "type": 50000, "name": "Save",
            "focused": False, "enabled": True, "offscreen": False, **given}


def sight(watch, target=None, heard=(), texts=(), windows=None, front=1, focus=None):
    return observe._Sight(windows or dict(watch.windows), front, target, focus, None, list(heard), list(texts))


def watch(target=None, **more):
    w = object.__new__(observe.Watch)
    w.__dict__.update({"observer": observe.Observer(), "action": "click", "info": {"name": "Save", "type": "Button"}, "want": {},
                       "windows": {1: (10, "Editor", True)}, "front": 1, "hwnd": 1, "pid": 10, "menu": None, "raw": object(),
                       "rect": (100, 100, 200, 130), "near": (100, 100, 200, 130), "target": target or facts(), "known": {"save", "ready"},
                       "sent": time.perf_counter() - 0.2, "runtime": None, "_background": None, "_background_ids": None, "came": [],
                       "focus": None, "focus_text": None, **more})
    return w


class Frames:
    def __init__(self, changes):
        self.all = changes

    def changes(self, since):
        return [c for c in self.all if c[0] >= since]


def pressed(name="Save"):
    return events.Event(time.perf_counter(), "event", events.INVOKED, (1,), 50000, name)


@rules
def test_rule_a_changed_screen_alone_is_no_result():
    observe.win32gui.IsWindow = lambda hwnd: True
    w = watch()
    assert w.click(sight(w, facts())) is None
    assert w.click(sight(w, facts(), texts=["Something new"])) is None              # nothing says it was pressed
    assert w.click(sight(w, facts(), heard=[pressed()])) is None                    # pressed, but nothing came of it
    assert "Saved" in w.click(sight(w, facts(), heard=[pressed()], texts=["Saved"]))


@rules
def test_rule_each_kind_has_its_own_result():
    observe.win32gui.IsWindow = lambda hwnd: True
    w = watch(facts(ticked=0, type=50002))
    assert w.click(sight(w, facts(ticked=0, type=50002), heard=[pressed()], texts=["Saved"])) is None
    assert w.click(sight(w, facts(ticked=1, type=50002))) == "it is on now"
    w = watch(facts(selected=False, type=50013))
    assert w.click(sight(w, facts(selected=True, type=50013))) == "it is selected now"
    w = watch(facts(type=50011), info={"name": "Export", "type": "MenuItem"}, menu=2)
    assert w.click(sight(w, None)) is None                                          # the menu closed: only the press
    assert w.click(sight(w, None, texts=["Exported"]))


@rules
def test_rule_a_dialog_named_for_trouble_is_not_what_was_asked():
    w = watch(info={"name": "Save file", "type": "Button"})
    assert not w._named_for_it("Disk error") and not w._named_for_it("Could not save file")
    assert w._named_for_it("Save file as") and not w._named_for_it("Session expired")
    w = watch(info={"name": "Print...", "type": "MenuItem"})
    assert w._named_for_it("HP LaserJet") and not w._named_for_it("Printer error")


@rules
def test_rule_what_kept_changing_before_is_background():
    now = time.perf_counter()
    spinner = [(now - 2.9 + i * 0.05, i, [(0, 0, 30, 30)]) for i in range(56)]
    once = [(now - 1.0, 90, [(640, 640, 670, 670)])]
    caret = [(now - 2.8 + i * 0.53, 70 + i, [(960, 320, 962, 340)]) for i in range(5)]
    w = watch(runtime=Frames(sorted(spinner + once + caret)), sent=now)
    assert {(0, 0), (1, 1), (30, 10)} <= w.background() and (20, 20) not in w.background()
    w = watch(runtime=Frames(spinner), sent=now)                                    # while another action went on
    w.observer.spans = [(now - 3, now)]
    assert (0, 0) in w.background()                                                 # so often is not that one's doing


@rules
def test_rule_what_says_that_it_is_at_work():
    for text in ("Saving...", "Loading", "Please wait while we check", "Downloading 40%", "Opening the file…"):
        assert observe._AT_WORK.search(text), text
    for text in ("Browse...", "Save as…", "Opening hours: 9 to 5", "Saved", "A long name that was cut…", "Working files are in C:\\x."):
        assert not observe._AT_WORK.search(text), text


@rules
def test_rule_programs_in_a_command():
    said = {command: observe.programs_in(command) for command in (
        "Start-Process notepad", r'start "" "C:\Program Files\App\app.exe" /x', "dir C:\\", "Start-Process calc -WindowStyle Hidden",
        "echo start", r"& 'C:\Tools\Viewer.exe'", "Get-ChildItem *.exe")}
    assert said["Start-Process notepad"] == ["notepad"] and "app" in said[r'start "" "C:\Program Files\App\app.exe" /x']
    assert said["dir C:\\"] == said["Start-Process calc -WindowStyle Hidden"] == said["echo start"] == []
    assert "viewer" in said[r"& 'C:\Tools\Viewer.exe'"] and said["Get-ChildItem *.exe"] == []


@rules
def test_rule_the_label_of_the_control_the_pointer_left_is_not_new():
    watch = object.__new__(observe.Watch)
    watch.left, watch.want_text = (100, 100, 180, 140), None
    assert watch._left_behind("2", (130, 110, 150, 130))
    assert not watch._left_behind("12", (100, 20, 300, 80))             # a display elsewhere
    watch.want_text = "saved"
    assert not watch._left_behind("Saved", (130, 110, 150, 130))        # asked for
    watch.left = None
    assert not watch._left_behind("2", (130, 110, 150, 130))


@rules
def test_rule_text_of_another_window_is_not_the_apps():
    from AutoCua.windows.tree import element

    app, behind, menu, bar = 10, 20, 30, 40
    owners = {app: app, behind: behind, menu: menu, bar: bar}
    gui, process = element.win32gui, element.win32process
    kept = {name: getattr(gui, name) for name in ("WindowFromPoint", "GetAncestor", "GetClassName", "GetWindowText")}
    pid = process.GetWindowThreadProcessId
    try:
        gui.WindowFromPoint = lambda point: point[0]
        gui.GetAncestor = lambda hwnd, flag: owners[hwnd]
        gui.GetClassName = lambda hwnd: "Shell_TrayWnd" if hwnd == bar else "Window"
        gui.GetWindowText = lambda hwnd: "" if hwnd == menu else "A window"
        process.GetWindowThreadProcessId = lambda hwnd: (0, 2 if hwnd == behind else 1)
        scanner = object.__new__(element.UIElementScanner)
        scanner.top_layer_info = {"type": "app", "hwnd": app, "class": "Window"}
        assert [scanner._on_scanned_window(h, 0) for h in (app, behind, menu, bar)] == [True, False, True, True]
        scanner.top_layer_info = {"type": "app", "hwnd": None, "class": "Progman"}
        assert scanner._on_scanned_window(behind, 0)
    finally:
        for name, function in kept.items():
            setattr(gui, name, function)
        process.GetWindowThreadProcessId = pid
