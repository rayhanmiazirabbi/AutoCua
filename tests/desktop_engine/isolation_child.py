"""What keeps a program from the clipboard: job limits, and another window station. All in private window
stations, whose clipboards are not the user's."""
import ctypes
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

import win32api
import win32clipboard
import win32con
import win32gui
import win32job
import win32process

HERE = Path(__file__).parent
user32 = ctypes.WinDLL("user32", use_last_error=True)
for name in ("CreateWindowStationW", "CreateDesktopW", "OpenInputDesktop", "GetProcessWindowStation"):
    getattr(user32, name).restype = wintypes.HANDLE
user32.CreateWindowStationW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
user32.SetProcessWindowStation.argtypes = user32.SetThreadDesktop.argtypes = [wintypes.HANDLE]
user32.CreateDesktopW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                  ctypes.c_void_p]
users = win32clipboard.GetClipboardSequenceNumber()
home = user32.GetProcessWindowStation()
station = user32.CreateWindowStationW(None, 0, 0x37F, None)
if not station or not user32.SetProcessWindowStation(station):
    print("NO-STATION")
    sys.exit()
called = ctypes.create_unicode_buffer(256)
user32.GetUserObjectInformationW(wintypes.HANDLE(station), 2, called, 512, None)
desk = user32.CreateDesktopW("one", None, None, 0, 0x10000000, None)


def job(limited):
    made = win32job.CreateJobObject(None, "")
    if limited:                         # JOB_OBJECT_UILIMIT_READCLIPBOARD | WRITECLIPBOARD
        win32job.SetInformationJobObject(made, win32job.JobObjectBasicUIRestrictions, {"UIRestrictionsClass": 0x2 | 0x4})
    return made


def run(jobs, *options, script="clip_app.py", wait=20):
    start = win32process.STARTUPINFO()
    start.lpDesktop = called.value + r"\one"
    out = HERE / f"_out_{threading.get_ident()}.txt"
    command = f'cmd /c ""{sys.executable}" "{HERE / script}" {" ".join(options)} > "{out}" 2>&1"'
    process, thread, _, _ = win32process.CreateProcess(None, command, None, None, False,
                                                       win32con.CREATE_SUSPENDED | win32con.CREATE_NO_WINDOW, None, None, start)
    try:
        for each in jobs:
            win32job.AssignProcessToJobObject(each, process)
    except Exception as e:
        win32api.TerminateProcess(process, 1)
        return f"not started: {e}"
    win32process.ResumeThread(thread)
    ctypes.windll.kernel32.WaitForSingleObject(int(process), wait * 1000)
    text = out.read_text(errors="replace")
    out.unlink()
    return " | ".join(text.split("\n")).strip(" |")


def put(text):
    win32clipboard.OpenClipboard()
    win32clipboard.EmptyClipboard()
    win32clipboard.SetClipboardText(text, 13)
    win32clipboard.CloseClipboard()


def get():
    win32clipboard.OpenClipboard()
    try:
        return win32clipboard.GetClipboardData(13) if win32clipboard.IsClipboardFormatAvailable(13) else "nothing: emptied"
    finally:
        win32clipboard.CloseClipboard()


def checks():
    user32.SetThreadDesktop(desk)
    for name, jobs, options in (("no-job", [], ()), ("plain-job", [job(False)], ()), ("limited", [job(True)], ()),
                                ("limited-child", [job(True)], ("--child",)),
                                ("limited-only-empties", [job(True)], ("--only-empty",)),
                                ("limited-inside-plain", [job(False), job(True)], ()),
                                ("plain-inside-limited", [job(True), job(False)], ())):
        put("users-text")
        said = run(jobs, "agents-text", *options)
        print(name, "KEPT" if get() == "users-text" else f"LOST({get()})", "::", said, flush=True)


def paints():
    """Whether PrintWindow gives a picture of a program on this station: how the Agent screen would see it."""
    user32.SetThreadDesktop(desk)
    start = win32process.STARTUPINFO()
    start.lpDesktop = called.value + r"\one"
    process, _, pid, _ = win32process.CreateProcess(None, f'"{sys.executable}" "{HERE / "form_app.py"}"', None, None, False,
                                                    win32con.CREATE_NO_WINDOW, None, None, start)
    try:
        end, found = time.monotonic() + 8, []
        while not found and time.monotonic() < end:
            time.sleep(0.2)
            win32gui.EnumDesktopWindows(desk, lambda h, _: found.append(h) if win32gui.GetWindowText(h) == "autocua-form"
                                        else None, None)
        if not found:
            print("station-window none")
            return
        time.sleep(0.5)
        left, top, right, bottom = win32gui.GetWindowRect(found[0])
        screen = win32gui.GetDC(0)
        dc = win32gui.CreateCompatibleDC(screen)
        bitmap = win32gui.CreateCompatibleBitmap(screen, right - left, bottom - top)
        win32gui.SelectObject(dc, bitmap)
        for flags in (2, 0):
            done = ctypes.windll.user32.PrintWindow(found[0], dc, flags)
            colours = {win32gui.GetPixel(dc, x, y) for x in range(5, right - left, 40) for y in range(5, bottom - top, 20)}
            print("station-window", f"PrintWindow({flags})", "returned", done, "colours", len(colours), flush=True)
        enabled = ctypes.c_int()
        ctypes.windll.dwmapi.DwmIsCompositionEnabled(ctypes.byref(enabled))
        cloaked = wintypes.DWORD()
        code = ctypes.windll.dwmapi.DwmGetWindowAttribute(found[0], 14, ctypes.byref(cloaked), 4)
        print("station-window dwm attribute", hex(code & 0xFFFFFFFF))
    finally:
        win32api.TerminateProcess(process, 0)


thread = threading.Thread(target=checks)
thread.start()
thread.join()
thread = threading.Thread(target=paints)
thread.start()
thread.join()
user32.SetProcessWindowStation(home)
print("users-clipboard", "untouched" if win32clipboard.GetClipboardSequenceNumber() == users else "changed (by the user or another program)")
