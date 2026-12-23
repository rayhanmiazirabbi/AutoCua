import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from PIL import Image

from AutoCua.windows.engine import monitors, timing, verify
from AutoCua.windows.engine.ownership import OwnershipRegistry, visible_windows, window_pid
from AutoCua.windows.engine.perception import PerceptionService

HERE = Path(__file__).parent
APP = str(HERE / "window_app.py")
# Two monitors side by side, the second to the left and lower, at 150%.
LAYOUT = [monitors.Monitor(0, 0, 1920, 1080, 96, True), monitors.Monitor(-2560, 200, 2560, 1440, 144, False)]


def window_of(pid, timeout=15.0, title=None):
    import win32gui

    end = time.monotonic() + timeout
    while time.monotonic() < end:
        for hwnd in visible_windows():
            if window_pid(hwnd) == pid or (title and win32gui.GetWindowText(hwnd) == title):
                if not title or win32gui.GetWindowText(hwnd) == title:
                    return hwnd
        time.sleep(0.05)
    raise AssertionError(f"no window for {title or pid}")


@pytest.fixture
def apps():
    started = []

    def start(*args):
        process = subprocess.Popen([sys.executable, APP, *args])
        started.append(process)
        return process

    yield start
    for process in started:
        if process.poll() is None:
            process.kill()
            process.wait(10)


# ---- ownership --------------------------------------------------------------

def test_only_launched_apps_are_owned_and_closed(apps):
    theirs = apps("autocua-test-theirs")
    window_of(theirs.pid, title="autocua-test-theirs")
    registry = OwnershipRegistry()
    during = apps("autocua-test-during")          # appears in the session, not launched by it
    mine = apps("autocua-test-mine")
    theirs_window = window_of(theirs.pid, title="autocua-test-theirs")
    during_window = window_of(during.pid, title="autocua-test-during")
    mine_window = window_of(mine.pid, title="autocua-test-mine")
    assert not registry.register_launch(theirs.pid)
    # A venv's python.exe starts the real one as its child, which owns the window.
    assert registry.register_launch(mine.pid)

    assert registry.owns_window(mine_window)
    assert not registry.owns_window(theirs_window)
    assert not registry.owns_window(during_window)
    assert not registry.close_window(theirs_window)
    assert not registry.close_window(during_window)
    assert registry.close_window(mine_window)
    mine.wait(10)
    assert theirs.poll() is None and during.poll() is None


def test_child_of_a_launched_app_is_owned(apps):
    registry = OwnershipRegistry()
    parent = apps("autocua-test-parent", "--child")
    assert registry.register_launch(parent.pid)
    child = window_of(None, title="autocua-test-parent-child")
    assert registry.owns_window(child)
    assert registry.close_window(child)


def test_stale_window_is_not_closed(apps):
    registry = OwnershipRegistry()
    app = apps("autocua-test-stale")
    registry.register_launch(app.pid)
    hwnd = window_of(app.pid, title="autocua-test-stale")
    assert registry.close_window(hwnd)
    app.wait(10)
    assert not registry.close_window(hwnd)


# ---- monitors and coordinates ----------------------------------------------

def test_virtual_desktop_with_negative_coordinates():
    bounds = monitors.virtual_bounds(LAYOUT)
    assert bounds == (-2560, 0, 4480, 1640)
    assert monitors.monitor_at(-100, 300, LAYOUT).scale == 1.5
    assert monitors.monitor_at(-100, 100, LAYOUT) is None        # the gap above the second one
    assert monitors.to_absolute(-2560, 0, bounds) == (0, 0)
    assert monitors.to_absolute(1919, 1639, bounds) == (65535, 65535)
    with pytest.raises(ValueError):
        monitors.to_absolute(1920, 0, bounds)


def test_picture_pixels_round_trip_on_a_resized_capture():
    bounds = monitors.virtual_bounds(LAYOUT)
    assert monitors.to_image(-2560, 200, bounds) == (0, 200)
    assert monitors.from_image(0, 0, bounds, (1120, 410)) == (-2560, 0)
    assert monitors.from_image(640, 0, bounds, (1120, 410)) == (0, 0)


def test_every_real_monitor_is_captured_at_its_size():
    screens = monitors.monitors()
    assert screens[0].primary and (screens[0].left, screens[0].top) == (0, 0)
    for screen in screens:
        assert monitors.capture(screen).size == (screen.width, screen.height)
    assert monitors.capture().size == monitors.virtual_bounds(screens)[2:]


@pytest.mark.parametrize("window,expected", [
    ((100, 100, 400, 300), (100, 100, 400, 300)),
    ((-500, -40, 400, 300), (0, 0, 400, 300)),
    ((1800, 1000, 400, 300), (1520, 732, 400, 300)),
    ((50, 50, 3000, 2000), (0, 0, 1920, 1032)),
])
def test_clamp_to_area(window, expected):
    assert monitors.clamp_to_area(window, (0, 0, 1920, 1032)) == expected


# ---- verification -----------------------------------------------------------

def test_sent_input_is_not_success():
    still = Image.new("RGB", (20, 20))
    assert verify.wait_for_change(lambda: still, still, timeout=0.1).status == "not_verified"
    assert verify.wait_for_change(lambda: Image.new("RGB", (20, 20), "white"), still).status == "changed"
    assert verify.wait_for_text(lambda: "other", "typed", timeout=0.1).status == "not_verified"
    assert verify.wait_for_text(lambda: "a\r\nb", "a\nb").status == "verified"

    def broken():
        raise OSError("element is stale")

    assert verify.wait_for_text(broken, "x").status == "unknown"


def test_percentiles():
    assert timing.percentile([4, 1, 3, 2], 0.5) == 2.5
    assert timing.percentile([7], 0.99) == 7
    recorder = timing.Recorder()
    for value in (100.0, 1.0, 2.0, 3.0):
        recorder.add("x", value)
    row = recorder.summary()["x"]
    assert row["cold_ms"] == 100.0 and row["p50_ms"] == 2.0 and row["warm_samples"] == 3


def test_field_is_read_back_from_a_real_edit_control():
    python = os.environ.get("AUTOCUA_PYTHON", sys.executable)
    run = subprocess.run([python, str(HERE / "edit_child.py")], capture_output=True, text=True, timeout=90)
    assert run.stdout.split() == ["verified", "not_verified"], run.stdout + run.stderr


def test_scan_finds_its_windows_without_searching_the_desktop():
    python = os.environ.get("AUTOCUA_PYTHON", sys.executable)
    run = subprocess.run([python, str(HERE / "scan_child.py")], capture_output=True, text=True, timeout=90)
    assert run.stdout.split("\n")[:4] == ["listed True", "button True", "win32 True", "taskbar True"], run.stdout + run.stderr


@pytest.mark.parametrize("kind", ["web", "wpf"])
def test_scan_of_what_changed_equals_a_full_scan(kind):
    python = os.environ.get("AUTOCUA_PYTHON", sys.executable)
    run = subprocess.run([python, str(HERE / "incremental_child.py"), kind], capture_output=True, text=True, timeout=120)
    steps = {s["step"]: s for s in map(json.loads, run.stdout.splitlines())}
    assert len(steps) == {"web": 16, "wpf": 11}[kind], run.stderr
    compared = 0
    for name, step in steps.items():
        for scan in (step["first"], step["second"]):
            if scan["steady"]:
                compared += 1
                assert scan["different"] == 0, (name, scan)
        assert not step.get("wrongly_stale"), (name, step)
    assert compared > len(steps)
    assert sum(s["first"]["kind"] == "part" for s in steps.values()) > len(steps) // 2
    assert steps["ticked"]["second"]["read"] < 20           # and only what changed was read
    said = {name: step["stale"] for name, step in steps.items() if "stale" in step}
    assert said.pop("renamed") == "is now 'Saved'" and said.pop("scrolled") == "is out of view now"
    assert set(said.values()) == {"is gone"}


def test_changed_squares_and_areas():
    np = pytest.importorskip("numpy")
    if importlib.util.find_spec("win32gui") is None:
        pytest.skip("needs pywin32")
    spec = importlib.util.spec_from_file_location("incremental", HERE.parents[1] / "AutoCua/windows/tree/incremental.py")
    incremental = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(incremental)
    before = Image.new("RGB", (200, 100))
    assert incremental.changed_squares(before, before) == {}
    now = before.copy()
    now.putpixel((5, 7), (1, 0, 0))
    now.putpixel((18, 9), (0, 0, 1))
    now.putpixel((199, 99), (9, 9, 9))
    squares = incremental.changed_squares(before, now)
    assert squares == {(0, 0): (5, 7, 6, 8), (1, 0): (18, 9, 19, 10), (12, 6): (199, 99, 200, 100)}
    assert sorted(box for box, _ in incremental.areas_of(squares)) == [(5, 7, 19, 10), (199, 99, 200, 100)]
    assert incremental.changed_squares(before, Image.new("RGB", (200, 100), "white")) is None


# ---- perception -------------------------------------------------------------

def test_perception_keeps_only_the_newest_changed_frame():
    colour = ["black"]
    with PerceptionService(fps=30, capture=lambda: Image.new("RGB", (32, 32), colour[0])) as service:
        first = service.latest(timeout=2)
        assert first.sequence == 1 and first.region == (0, 0, 32, 32)
        assert service.latest(after=1, timeout=0.3) is None            # nothing changed: no frame
        colour[0] = "white"
        assert service.latest(after=1, timeout=2).sequence == 2
        for value in ("red", "green", "blue"):
            colour[0] = value
            time.sleep(0.15)
        assert service.latest().image.getpixel((0, 0)) == (0, 0, 255)  # stale ones are gone
    assert service.stats["captured"] > service.stats["changed"]


def test_perception_survives_a_failing_capture_and_stops():
    def capture():
        raise OSError("desktop switched")

    service = PerceptionService(fps=30, capture=capture)
    service.start()
    time.sleep(0.2)
    service.stop()
    assert service.stats["errors"] >= 2 and not service._threads
    with pytest.raises(ValueError):
        PerceptionService(fps=60)


def test_perception_observes_on_its_own_worker():
    seen = []
    with PerceptionService(fps=30, capture=lambda: Image.new("RGB", (8, 8)),
                           observe=lambda frame: seen.append(frame.sequence) or "tree") as service:
        end = time.monotonic() + 2
        while service.observation() is None and time.monotonic() < end:
            time.sleep(0.02)
        assert service.observation() == (1, "tree")
    assert seen == [1]


# ---- clipboard --------------------------------------------------------------

def test_clipboard_is_preserved_in_a_private_window_station():
    python = os.environ.get("AUTOCUA_PYTHON", sys.executable)      # one with the Windows requirements
    run = subprocess.run([python, str(HERE / "clipboard_child.py")], capture_output=True, text=True,
                         timeout=90)
    if "NO-STATION" in run.stdout:
        pytest.skip("no private window station here, and the user's clipboard is not used")
    lines = run.stdout.split("\n")
    for name in ("restores_every_format", "keeps_concurrent_copy", "restores_after_failed_paste"):
        assert f"{name} OK" in [line.strip() for line in lines], run.stdout + run.stderr


# ---- Agent screen -----------------------------------------------------------

@pytest.mark.skipif(not os.environ.get("AUTOCUA_NATIVE_PYD"), reason="needs a built agent_native.pyd")
def test_agent_screen_brings_a_window_back_into_the_picture():
    from AutoCua.agent_screen.windows import service

    if service._windows_there(apps=True):
        pytest.skip("another Agent screen has apps open")
    screen = service.agent_screen()
    try:
        started = screen.launch(f'"{sys.executable}" "{APP}" autocua-test-offscreen -300 -200')
        assert started["window"] == "autocua-test-offscreen", started
        area = tuple(screen.screen[k] for k in ("x0", "y0", "width", "height"))
        time.sleep(1.5)                                    # it restores to -300, -200 by then
        assert len(service._keep_in_picture(area)) == 1    # it was outside, and was moved
        time.sleep(0.5)
        assert service._keep_in_picture(area) == []        # and is inside now
        assert screen.shot().size == area[2:]
    finally:
        service.stop()


@pytest.mark.skipif(not os.environ.get("AUTOCUA_NATIVE_PYD"), reason="needs a built agent_native.pyd")
def test_agent_screen_scan_has_no_taskbar_and_input_is_read_back():
    python = os.environ.get("AUTOCUA_PYTHON", sys.executable)
    run = subprocess.run([python, str(HERE / "agent_scan_child.py")], capture_output=True, text=True, timeout=120)
    if "BUSY" in run.stdout:
        pytest.skip("another Agent screen has apps open")
    said = dict(line.split(" ", 1) for line in run.stdout.splitlines() if " " in line)
    assert said.get("outside") == "[] start False", run.stdout + run.stderr
    assert [said.get(k) for k in ("input", "same", "other", "emptied", "button")] == [
        "verified", "verified", "not_verified", "verified", "unknown"], run.stdout + run.stderr


# ---- native capture, input and runtime --------------------------------------

PYTHON = os.environ.get("AUTOCUA_PYTHON", sys.executable)
needs_native = pytest.mark.skipif(not os.environ.get("AUTOCUA_NATIVE_PYD"), reason="needs a built agent_native.pyd")


def script(name, *options, timeout=150):
    run = subprocess.run([PYTHON, str(HERE / name), *options], capture_output=True, text=True, timeout=timeout,
                         encoding="utf-8", errors="replace", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    return run, run.stdout + run.stderr


@needs_native
def test_changed_rects_finds_what_differs_and_ignores_the_unused_byte():
    from AutoCua.windows.engine import capture

    find = capture.native().changed_rects
    width, height = 203, 77                                    # no whole number of tiles, nor of vectors
    before = bytearray(os.urandom(width * height * 4))
    assert find(bytes(before), bytes(before), width, height) == []
    for x, y in ((0, 0), (width - 1, height - 1), (31, 32), (32, 31), (100, 50)):
        after = bytearray(before)
        after[(y * width + x) * 4 + 3] ^= 0xFF
        assert find(bytes(before), bytes(after), width, height) == []
        for channel in range(3):
            after = bytearray(before)
            after[(y * width + x) * 4 + channel] ^= 1
            (left, top, right, bottom), = find(bytes(before), bytes(after), width, height)
            assert left <= x < right <= width and top <= y < bottom <= height and right - left <= 32
    with pytest.raises(ValueError):
        find(b"1234", b"12345678", 1, 1)


@needs_native
def test_an_input_pyautogui_free_controller():
    run = subprocess.run([PYTHON, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import conftest;"
                          "import AutoCua.windows.controller.service; print('pyautogui' in sys.modules)", str(HERE)],
                         capture_output=True, text=True, timeout=90)
    assert run.stdout.split()[-1:] == ["False"], run.stdout + run.stderr


@needs_native
def test_runtime_with_each_backend():
    run, said = script("runtime_check.py")
    assert run.returncode == 0 and "bad 0" in said, said


def test_a_job_does_not_protect_the_clipboard():
    """Why there is no such guard: a program under the job's limits still empties the clipboard."""
    _, said = script("isolation_child.py")
    if "NO-STATION" in said:
        pytest.skip("no private window station here")
    limited = next(line for line in said.splitlines() if line.startswith("limited LOST"))
    assert "write refused" in limited and "emptied" in limited, said
    assert "station-window PrintWindow(2)" in said


@needs_native
@pytest.mark.skipif(not os.environ.get("AUTOCUA_TEST_INPUT"), reason="uses the real mouse: set AUTOCUA_TEST_INPUT=1")
def test_native_input_does_what_pyautogui_did():
    run, said = script("input_check.py")
    if "BUSY" in said or "STOPPED" in said:
        pytest.skip(said.strip().splitlines()[-1])
    assert run.returncode == 0, said
