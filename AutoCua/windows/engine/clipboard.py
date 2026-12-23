"""The user's clipboard: what is on it, and to put text, a picture or files on it.

What a password manager copies is marked as private. It is said to be there, and never read."""
import io
import os
import struct
import time

from PIL import Image, ImageGrab

from ..controller.service import _ClipboardUnavailable, _own_clipboard, _read_clipboard_format, _user32, _write_clipboard_format

_TEXT, _DIB, _DIB5, _BITMAP, _FILES = 13, 8, 17, 2, 15
_KEEP_OUT = "ExcludeClipboardContentFromMonitorProcessing"      # it is there: private
_HISTORY = "CanIncludeInClipboardHistory"                       # there and 0: private


class Private(ValueError):
    """The clipboard holds something that its program marked as private."""


def _format(name):
    return _user32.RegisterClipboardFormatW(name)


def _private():
    """Only with the clipboard open."""
    if _user32.IsClipboardFormatAvailable(_format(_KEEP_OUT)):
        return True
    told = _read_clipboard_format(_format(_HISTORY)) if _user32.IsClipboardFormatAvailable(_format(_HISTORY)) else None
    return told is not None and not any(told[:4])


def read():
    """{"kind": text, image, files, other or empty; "text"; "image" (a PIL picture); "files"}. A clipboard can hold a text and a
    picture of it at once: then both are there, and the kind is text."""
    for _ in range(5):
        number = _user32.GetClipboardSequenceNumber()
        found = _read()
        if _user32.GetClipboardSequenceNumber() == number:      # else something new came between its two looks
            return found
    raise _ClipboardUnavailable("the clipboard keeps changing")


def _read():
    has = _user32.IsClipboardFormatAvailable
    with _own_clipboard(2.0):
        if not _user32.CountClipboardFormats():
            return {"kind": "empty"}
        if _private():
            raise Private("What is on the clipboard is marked as private by the program it came from (a password manager does "
                          "that). It was not read")
        text = (_read_clipboard_format(_TEXT) or b"").decode("utf-16-le", "replace").split("\0", 1)[0] if has(_TEXT) else ""
        picture, files = has(_DIB) or has(_DIB5) or has(_BITMAP), has(_FILES)
    found = {}
    if picture or files:
        for turn in range(10):                      # it opens the clipboard itself, and does not wait for it
            try:
                got = ImageGrab.grabclipboard()
                break
            except OSError:
                if turn == 9:
                    raise
                time.sleep(0.05)
        if isinstance(got, Image.Image):
            found["image"] = got
        elif got:
            found["files"] = [str(name) for name in got]
    if text:
        found["text"] = text
    return {"kind": next((kind for kind in ("files", "text", "image") if kind in found), "other"), **found}


def _put(formats):
    """All of them at once, in place of what was there. Everything is made before the clipboard is emptied."""
    with _own_clipboard(2.0):
        if not _user32.EmptyClipboard():
            raise _ClipboardUnavailable("the clipboard could not be emptied")
        for number, data in formats:
            _write_clipboard_format(number, data)


def write_text(text):
    text = text.replace("\r\n", "\n").replace("\n", "\r\n")
    _put([(_TEXT, text.encode("utf-16-le", "surrogatepass") + b"\0\0")])


def write_image(picture):
    """As PNG too, which keeps what is see-through for the programs that know it. The others get it on white."""
    png, bitmap = io.BytesIO(), io.BytesIO()
    if picture.mode not in ("RGB", "RGBA"):
        picture = picture.convert("RGBA" if "transparency" in picture.info or "A" in picture.getbands() else "RGB")
    picture.save(png, "PNG")
    flat = picture
    if picture.mode == "RGBA":
        flat = Image.new("RGB", picture.size, "white")
        flat.paste(picture, mask=picture.getchannel("A"))
    flat.save(bitmap, "BMP")
    _put([(_format("PNG"), png.getvalue()), (_DIB, bitmap.getvalue()[14:])])


def write_files(paths):
    """As Explorer does with Ctrl+C: pasting copies them."""
    names = "".join(os.path.normpath(path) + "\0" for path in paths) + "\0"
    _put([(_FILES, struct.pack("<IiiII", 20, 0, 0, 0, 1) + names.encode("utf-16-le", "surrogatepass")),
          (_format("Preferred DropEffect"), struct.pack("<I", 1))])
