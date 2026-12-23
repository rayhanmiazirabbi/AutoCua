"""The viewer's status and close, a picture printed into a PDF file, and previews by Windows. The viewer comes up for a moment.

    viewer_print_check.py [FILE to preview ...]"""
import os
import sys
import tempfile
import time

from PIL import Image

from autocua_mcp import printing, transfer
from AutoCua.agent_screen.windows import viewer

bad = 0


def say(name, good, why=""):
    global bad
    bad += not good
    print("PASS" if good else "FAIL", name, why, flush=True)


shown = lambda: [hwnd for hwnd in viewer._windows() if viewer._user32.IsWindowVisible(hwnd)]
others = shown()
say("closed at first", viewer.status() == {"open": False})
viewer.show()
time.sleep(0.5)
told = viewer.status()
say("open", told["open"] and not told["minimized"], told)
viewer._user32.ShowWindow(viewer._viewer.hwnd, 7)
time.sleep(0.3)
say("minimized", viewer.status() == {"open": True, "minimized": True, "share": 0.0})
say("closed again", viewer.hide() and viewer.status() == {"open": False} and not viewer.hide())
say("other processes' viewers are as they were", shown() == others)
with tempfile.TemporaryDirectory() as folder:
    picture, out = os.path.join(folder, "wide.png"), os.path.join(folder, "out.pdf")
    Image.new("RGB", (800, 400), "blue").save(picture)
    printing._print_picture(picture, "Microsoft Print to PDF", 2, out)
    end = time.monotonic() + 20
    while not (os.path.exists(out) and os.path.getsize(out)) and time.monotonic() < end:
        time.sleep(0.2)
    time.sleep(0.5)
    data = open(out, "rb").read() if os.path.exists(out) else b""
    say("printed into a PDF", data.startswith(b"%PDF"), len(data))
    for file in [out, *sys.argv[1:]]:
        try:
            image = transfer._thumbnail(file, 1000)
            print("INFO preview", os.path.splitext(file)[1], image.size, image.convert("L").getextrema())
        except Exception as e:
            print("INFO preview", os.path.splitext(file)[1], type(e).__name__, e)
sys.exit(bad > 0)
