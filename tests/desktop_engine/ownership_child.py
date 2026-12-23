"""What does stopping the Agent screen end? Only disposable programs of its own. One JSON object a case."""
import json
import os
import subprocess
import sys
import time

import action_kit as kit

import psutil  # noqa: E402
import win32gui  # noqa: E402

from AutoCua.agent_screen.windows import service as screen  # noqa: E402

APP, BASE = str(kit.HERE / "both_app.py"), sys._base_executable


def say(case, good, said=None):
    print(json.dumps({"case": case, "good": bool(good), "said": said}, default=str), flush=True)


def pid_of(title):
    return next((p.pid for p in psutil.process_iter(["cmdline", "exe"]) if title in (p.info["cmdline"] or ())
                 and os.path.normcase(p.info["exe"] or "") == os.path.normcase(os.path.realpath(BASE))), None)


def until(met, seconds=8):
    end = time.monotonic() + seconds
    while not met() and time.monotonic() < end:
        time.sleep(0.05)
    return bool(met())


if screen._windows_there(apps=True):
    print("BUSY")
    sys.exit()
mine = subprocess.Popen([BASE, APP, "autocua-own-users", "alone"])      # the user's: started on their desktop
names = ("autocua-own-alone", "autocua-own-both", "autocua-own-stub")
try:
    desk = screen.agent_screen()
    desk.launch(f'"{BASE}" "{APP}" autocua-own-alone alone')
    desk.launch(f'"{BASE}" "{APP}" autocua-own-both')
    desk.launch(f'"{sys.executable}" "{APP}" autocua-own-stub')         # through a virtual environment's launcher
    say("the programs are up", until(lambda: all(map(pid_of, names)) and win32gui.FindWindow(None, "autocua-own-both-users")
                                     and win32gui.FindWindow(None, "autocua-own-stub-users")), list(map(pid_of, names)))
    pids = dict(zip(names, map(pid_of, names)))
    explorers = [p.pid for p in psutil.Process().children(recursive=True) if p.name().lower() == "explorer.exe"]
    time.sleep(1.5)
    began = time.perf_counter()
    left = screen.stop()
    took = round((time.perf_counter() - began) * 1000)
    say("a program of the Agent screen's alone is ended", until(lambda: not psutil.pid_exists(pids["autocua-own-alone"]), 3))
    say("its Explorer is ended", explorers and until(lambda: not any(map(psutil.pid_exists, explorers)), 3), explorers)
    for name in names[1:]:
        time.sleep(0.3)
        say(f"{name}: with a window on the user's desktop, it is left running", psutil.pid_exists(pids[name])
            and win32gui.FindWindow(None, name + "-users"), [took, left])
    say("they are named", {pids[n] for n in names[1:]} <= {each["pid"] for each in left}, left)
    say("and their windows here were asked to close", not screen._windows_there(apps=True), screen._windows_there(apps=True))
    say("the user's own program is untouched", mine.poll() is None and win32gui.FindWindow(None, "autocua-own-users"))
    say("a second stop does nothing", screen.stop() == [])
finally:
    screen.stop()
    mine.kill()
    for name in names:
        pid = pid_of(name)
        if pid:
            psutil.Process(pid).kill()
