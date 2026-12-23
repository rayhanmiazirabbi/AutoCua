"""The runtime against a window that numbers its frames. Prints NAME OK or NAME WRONG why."""
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import conftest  # noqa: E402,F401

import anim_app  # noqa: E402
import win32gui  # noqa: E402

from AutoCua.windows.engine import capture  # noqa: E402
from AutoCua.windows.engine.runtime import Runtime  # noqa: E402

bad = 0


def say(name, good, why=""):
    global bad
    bad += not good
    print(name, "OK" if good else "WRONG", why, flush=True)


def window(*options):
    app = subprocess.Popen([sys.executable, str(Path(anim_app.__file__)), str(left + 40), str(top + 40), *options],
                           stdout=subprocess.PIPE, text=True)
    return app, int(app.stdout.readline())


left, top, right, bottom = place = capture.primary_place()
part = (40, 40, 40 + anim_app.WIDTH, 40 + anim_app.HEIGHT)


def seen(picture):
    crop = picture.crop(part)
    return anim_app.read_number(lambda x, y: crop.getpixel((x, y))), anim_app.read_pressed(
        lambda x, y: crop.getpixel((x, y)))


for backend in capture.BACKENDS:
    slow, order = [], []

    def worker(picture, sequence):
        slow.append((sequence, seen(picture)[0]))
        time.sleep(0.3)                     # as an OCR takes its time
        return sequence

    app, hwnd = window()
    try:
        with Runtime(place, backend) as runtime:
            runtime.add_worker("slow", worker, min_tiles=4, settle=0.05, max_wait=0.1)
            say(f"{backend} is what it uses", runtime.backend == backend, runtime.backend)
            time.sleep(0.3)
            first, start = runtime.stats["changes"], time.perf_counter()
            time.sleep(2)
            rate = (runtime.stats["changes"] - first) / (time.perf_counter() - start)
            say(f"{backend} a slow worker does not hold capture up", rate > (15 if backend == "gdi" else 30), f"{rate:.1f}/s")
            say(f"{backend} the worker skips stale pictures", 4 <= len(slow) <= 9 and slow[-1][1] > slow[-2][1] + 8, slow)
            numbers = [seen(runtime.picture()[0])[0] for _ in range(20)]
            say(f"{backend} pictures go forward", numbers == sorted(numbers) and len(set(numbers)) > 5, numbers)
            say(f"{backend} grab() is answered by it", seen(capture.grab())[0] >= numbers[-1])
            futures = [runtime.act(lambda i=i: order.append(i) or i) for i in range(50)]
            say(f"{backend} actions keep their order", [f.result(2)[0] for f in futures] == order == list(range(50)))
        say(f"{backend} is stopped", not runtime.running)
    finally:
        win32gui.PostMessage(hwnd, 0x0010, 0, 0)
        app.wait(5)

    app, hwnd = window("--still")
    try:
        runs = []
        with Runtime(place, backend) as runtime:
            _, before = runtime.picture()
            pressed = seen(runtime.picture()[0])[1]
            result, at = runtime.act(lambda: win32gui.PostMessage(hwnd, 0x0201, 1, 0)).result(2)
            end = time.monotonic() + 2
            while seen(runtime.picture()[0])[1] == pressed and time.monotonic() < end:
                runtime.wait_change(at, 0.2)
            say(f"{backend} an action's effect is observed", seen(runtime.picture()[0])[1] != pressed)
            jpeg, _ = runtime.jpeg()
            say(f"{backend} encodes on demand", jpeg[:2] == b"\xff\xd8")
    finally:
        win32gui.PostMessage(hwnd, 0x0010, 0, 0)
        app.wait(5)
print("bad", bad)
sys.exit(bool(bad))
