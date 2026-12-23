"""Native input against PyAutoGUI, event by event, in a window of the test's own.

It uses the real mouse and keyboard for some seconds: it first waits until nobody has touched them for
--idle seconds, puts the pointer and the window in front back after, and stops when its window loses the
focus. Prints OK or DIFFERENT a line for each action, and latencies.
"""
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import conftest  # noqa: E402,F401

import pyautogui  # noqa: E402
import win32api  # noqa: E402
import win32gui  # noqa: E402

from AutoCua.windows.engine import input as native  # noqa: E402
from AutoCua.windows.engine import monitors  # noqa: E402

pyautogui.PAUSE = pyautogui.MINIMUM_DURATION = pyautogui.MINIMUM_SLEEP = 0
pyautogui.FAILSAFE = False


def wait_until_idle(seconds, limit):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if (win32api.GetTickCount() - win32api.GetLastInputInfo()) & 0xFFFFFFFF > seconds * 1000:
            return True
        time.sleep(0.25)
    return False


def check(place, name):
    x, y = place
    app = subprocess.Popen([sys.executable, str(Path(__file__).with_name("input_app.py")), str(x), str(y)],
                           stdout=subprocess.PIPE, text=True)
    lines, hwnd = [], int(app.stdout.readline().split()[1])
    threading.Thread(target=lambda: lines.extend(iter(lambda: app.stdout.readline().strip(), "")), daemon=True).start()
    bad = 0

    def events(action):
        if win32gui.GetForegroundWindow() != hwnd:
            native.click(x + 5, y + 5)          # its own window takes the focus from a real click
            time.sleep(0.2)
            if win32gui.GetForegroundWindow() != hwnd:
                raise SystemExit("STOPPED: the test window is not in front")
        native.move(x + 200, y + 150)
        time.sleep(0.55)                        # longer than a double click takes
        del lines[:]
        start = time.perf_counter()
        action()
        took = (time.perf_counter() - start) * 1000
        time.sleep(0.15)
        return list(lines), took

    a, b = (x + 60, y + 70), (x + 260, y + 170)
    pairs = {
        "click": (lambda: pyautogui.click(*a), lambda: native.click(*a)),
        "double": (lambda: pyautogui.click(*a, clicks=2, interval=0.05), lambda: native.click(*a, clicks=2, interval=0.05)),
        "triple": (lambda: pyautogui.click(*a, clicks=3, interval=0.05), lambda: native.click(*a, clicks=3, interval=0.05)),
        "right": (lambda: pyautogui.rightClick(*a), lambda: native.click(*a, button="right")),
        "wheel up": (lambda: pyautogui.scroll(120, *a), lambda: native.scroll(1, *a)),
        "wheel down": (lambda: pyautogui.scroll(-120, *a), lambda: native.scroll(-1, *a)),
        "ctrl+a": (lambda: pyautogui.hotkey("ctrl", "a"), lambda: native.press(0x11, 0x41)),
        "text": (lambda: pyautogui.write("Az9!?@ ~"), lambda: [native.type_char(c) for c in "Az9!?@ ~"]),
    }
    try:
        for key, (old, new) in pairs.items():
            drop = (lambda es: [e for e in es if not e.startswith("move")])
            (was, was_ms), (now, now_ms) = events(old), events(new)
            if key == "text":                   # what arrives counts; Shift is pressed at other moments
                was, now = ([e for e in es if e.startswith("char")] for es in (was, now))
            same = drop(was) == drop(now) and bool(drop(now))
            bad += not same
            print(name, key, "OK" if same else f"DIFFERENT\n  was {drop(was)}\n  now {drop(now)}",
                  f"{was_ms:.2f} -> {now_ms:.2f} ms")
        for key, amount in (("wheel right", 1), ("wheel left", -1)):
            (was, _), (now, _) = events(lambda: pyautogui.hscroll(120 * amount, *a)), events(
                lambda: native.scroll(amount, *a, horizontal=True))
            good = f"hwheel {120 * amount}" in now
            bad += not good
            print(name, key, "OK" if good else "WRONG", "pyautogui sent", [e for e in was if "wheel" in e], "native sent",
                  [e for e in now if "wheel" in e])
        # PyAutoGUI presses the number pad's End, and Windows takes Shift away for it: no selection. Native: the real key.
        now, _ = events(lambda: native.press(0x10, 0x23))
        good = now == ["down 0x10", "down 0x23 ext", "up 0x23 ext", "up 0x10"]
        bad += not good
        print(name, "shift+end", "OK" if good else f"WRONG {now}")
        now, _ = events(lambda: native.drag(a, b))
        moves = [e for e in now if e.startswith("move") and e.endswith("held")]
        good = "ldown 60 70 held" in now and now[-1].startswith("lup 260 170") and len(moves) > 10
        bad += not good
        print(name, "drag", "OK" if good else f"WRONG {now}", len(moves), "moves while held")
        now, _ = events(lambda: [native.type_char(c) for c in "é漢😀"])
        got = b"".join(int(e.split()[1], 16).to_bytes(2, "little") for e in now if e.startswith("char")).decode("utf-16-le")
        bad += got != "é漢😀"
        print(name, "characters no key makes", "OK" if got == "é漢😀" else f"WRONG {got!r}")
    finally:
        win32gui.PostMessage(hwnd, 0x0010, 0, 0)
        app.wait(5)
    return bad


def main():
    idle = float(sys.argv[sys.argv.index("--idle") + 1]) if "--idle" in sys.argv else 5.0
    if not wait_until_idle(idle, 45):
        print("BUSY: the mouse or keyboard is in use")
        return 2
    before, front = native.position(), win32gui.GetForegroundWindow()
    try:
        bad = sum(check((m.left + 100, m.top + 100), "primary" if m.primary else "second")
                  for m in monitors.monitors())
    finally:
        native.release(0x10, 0x11, 0x12)
        native.button_up()
        native.move(*before)
        try:
            win32gui.SetForegroundWindow(front)
        except Exception:
            pass
    print("bad", bad)
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main())
