"""The clipboard tools' engine, in a window station of its own: its clipboard is not the user's."""
import sys
import tempfile
import threading
from pathlib import Path

import clipboard_child as own       # noqa: E402  it changes to the station

from PIL import Image

from AutoCua.windows.engine import clipboard

bad = []


def say(name, good, why=""):
    print(name, "OK" if good else f"BAD {why}", flush=True)
    bad.extend([name] * (not good))


def checks():
    own.user32.SetThreadDesktop(own.desk)
    clipboard.write_text("one\ntwo Grüße 😀")
    got = clipboard.read()
    say("text", got == {"kind": "text", "text": "one\r\ntwo Grüße 😀"}, got)
    clipboard.write_image(Image.new("RGBA", (40, 20), (255, 0, 0, 128)))
    got = clipboard.read()
    say("image", got["kind"] == "image" and got["image"].size == (40, 20), got)
    with own.service._own_clipboard():
        dib = own.service._read_clipboard_format(8)
    say("image_on_white", tuple(dib[40:43]) == (127, 127, 255), dib[40:43])
    clipboard.write_image(Image.new("P", (3, 3)))
    say("palette_image", clipboard.read()["image"].size == (3, 3))
    with tempfile.TemporaryDirectory() as folder:
        files = [str(Path(folder) / name) for name in ("a b.txt", "ü.txt")]
        clipboard.write_files(files)
        got = clipboard.read()
        say("files", got == {"kind": "files", "files": files}, got)
    hidden = own.service._user32.RegisterClipboardFormatW("ExcludeClipboardContentFromMonitorProcessing")
    own.put(own.text("secret"), (hidden, b"\0" * 4))
    try:
        say("private", False, clipboard.read())
    except clipboard.Private as e:
        say("private", "secret" not in str(e))
    with own.service._own_clipboard():
        own.service._user32.EmptyClipboard()
    say("empty", clipboard.read() == {"kind": "empty"})


thread = threading.Thread(target=checks)
thread.start()
thread.join()
sys.exit(len(bad))
