"""A disposable program that tries the clipboard of its window station: `clip_app.py TEXT [--child]`. Prints what worked."""
import subprocess
import sys

import win32clipboard as c
import win32con
import win32gui

text = sys.argv[1]
if "--child" in sys.argv:
    sys.exit(subprocess.call([sys.executable, __file__, text]))


def attempt(name, work):
    try:
        print(name, work() or "done", flush=True)
    except Exception as e:
        print(name, "refused", str(e)[:80], flush=True)


def write():
    c.OpenClipboard()
    try:
        c.EmptyClipboard()
        c.SetClipboardText(text, 13)
    finally:
        c.CloseClipboard()


def empty():
    c.OpenClipboard()
    try:
        c.EmptyClipboard()
    finally:
        c.CloseClipboard()


def read():
    c.OpenClipboard()
    try:
        return "read:" + c.GetClipboardData(13)
    finally:
        c.CloseClipboard()


def control():
    """As a user's Ctrl+C in a text box: the control writes, not this program."""
    edit = win32gui.CreateWindowEx(0, "EDIT", None, win32con.WS_POPUP, 0, 0, 100, 30, 0, 0, 0, None)
    win32gui.SetWindowText(edit, text + "-edit")
    win32gui.SendMessage(edit, 0x00B1, 0, -1)
    win32gui.SendMessage(edit, 0x0301, 0, 0)


attempt("read", read)
if "--only-empty" in sys.argv:
    attempt("empty", empty)
    sys.exit()
attempt("write", write)
attempt("edit-copy", control)
