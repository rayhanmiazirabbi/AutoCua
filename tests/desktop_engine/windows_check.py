"""Phase 2 of the MCP server's desktop tools, over HTTP, in disposable windows: windows, icons by the clock, find, read, wait,
background input. Two real clicks, once nobody has touched the machine for 5 s.

    windows_check.py --url http://127.0.0.1:8766/mcp --mcp-root DIR
"""
import argparse
import asyncio
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import action_kit as kit
import httpx2
import win32api
import win32gui
from dotenv import dotenv_values
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

HERE = Path(__file__).resolve().parent
parser = argparse.ArgumentParser()
parser.add_argument("--url", default="http://127.0.0.1:8766/mcp")
parser.add_argument("--mcp-root", required=True)
given = parser.parse_args()
bad = 0


def say(name, good, why=""):
    global bad
    bad += not good
    print("PASS" if good else "FAIL", name, "" if good else json.dumps(why, default=str)[:700], flush=True)


class Desk:
    def __init__(self, *options):
        self.process = subprocess.Popen([sys.executable, str(HERE / "desk_app.py"), *options], stdout=subprocess.PIPE, text=True)
        self.hwnd = int(self.process.stdout.readline().split()[1])
        self.lines = []
        threading.Thread(target=lambda: self.lines.extend(iter(lambda: self.process.stdout.readline().strip(), "")), daemon=True).start()


async def checks(call, app, desk, fixed):
    async def ok(what, tool, test, /, **arguments):
        got, error = await call(tool, **arguments)
        try:
            say(what, not error and test(got), got)
        except (KeyError, IndexError, TypeError) as e:
            say(what, False, (repr(e), got))
        return got

    async def no(what, words, tool, /, **arguments):
        got, error = await call(tool, **arguments)
        say(what, error and words in got["error"], got)
        return got

    seen = lambda got: got["verification"] == "verified"
    D = desk.hwnd
    # ---- windows
    got = await ok("list has state and program", "desktop_list_windows", lambda g: any(
        w["hwnd"] == D and w["state"] == "normal" and w["program"].lower().startswith("python") for w in g["windows"]))
    await ok("maximize", "desktop_window", lambda g: seen(g) and win32gui.GetWindowPlacement(D)[1] == 3, action="maximize", window=D)
    await ok("minimize", "desktop_window", lambda g: seen(g) and win32gui.IsIconic(D), action="minimize", window=D)
    await ok("restore brings back the maximized", "desktop_window", lambda g: seen(g) and g["window"]["state"] == "maximized", action="restore", window=D)
    await ok("move and resize a maximized one", "desktop_window", lambda g: seen(g) and g["window"]["rect"] == {
        "left": 80, "top": 90, "right": 680, "bottom": 440}, action="move", window=D, x=80, y=90, width=600, height=350)
    await ok("to the other monitor and back", "desktop_window", lambda g: seen(g) and g["window"]["rect"]["left"] == 2000,
             action="move", window=D, x=2000, y=300)
    await ok("resize only", "desktop_window", lambda g: seen(g) and g["window"]["rect"]["right"] == 2500, action="resize", window=D, width=500)
    await ok("and back", "desktop_window", seen, action="move", window=D, x=60, y=60)
    await no("not off every monitor", "off every monitor", "desktop_window", action="move", window=D, x=-9000, y=10)
    await no("a fixed size", "fixed size", "desktop_window", action="resize", window=fixed.hwnd, width=700)
    await no("one that cannot be maximized", "cannot be maximized", "desktop_window", action="maximize", window=fixed.hwnd)
    got = await no("two titles that fit", "2 windows", "desktop_window", action="minimize", window="autocua-des")
    say("names them", len(got.get("candidates", [])) == 2, got)
    await no("not the taskbar", "taskbar", "desktop_window", action="close", window=win32gui.FindWindow("Shell_TrayWnd", None))
    await no("no such window", "No open window", "desktop_window", action="close", window="no such window here")
    # ---- find and read
    F = {"window": D}
    await ok("by control id", "desktop_find", lambda g: g["matched_by"] == "control_id" and g["elements"][0]["name"] == "Do it", control_id=202, **F)
    await ok("by name and type", "desktop_find", lambda g: g["found"] == 1 and g["matched_by"] == "all of it", name="do it", type="Button", **F)
    got = await ok("by a part of the name", "desktop_find", lambda g: g["matched_by"] == "part of the name" and g["found"] == 1, name="othing ye", type="Text", **F)
    label = got["elements"][0]["element_id"]
    got = await ok("both twins", "desktop_find", lambda g: g["found"] == 2, name="Twin", **F)
    await ok("another name is told", "desktop_find", lambda g: g["elements"][0].get("differs") == {"name": "Do it"}, automation_id="202", name="Gone", **F)
    await no("one that is not there", "No such element", "desktop_find", name="zzqx", type="Button", class_name="Button", wait_seconds=0.2, **F)
    await no("an unknown type", "Unknown type", "desktop_find", type="Knob", **F)
    await ok("a password is not read", "desktop_read_element", lambda g: g["element"]["password"] and "hidden words" not in json.dumps(g), control_id=203, **F)
    await no("read asks which twin", "2 elements fit", "desktop_read_element", name="Twin", **F)
    # ---- in the background, with another window in front
    front = lambda: win32gui.GetForegroundWindow()
    await call("desktop_window", action="activate", window=fixed.hwnd)
    was, pointer = front(), win32api.GetCursorPos()
    say("another window is in front", was == fixed.hwnd, win32gui.GetWindowText(was))
    B = "desktop_background_action"
    await ok("press a Win32 button", B, lambda g: "pressed" in desk.lines, action="click", control_id=202, **F)
    await ok("the found label still means it", "desktop_read_element", lambda g: g["element"]["name"] == "Pressed it", element_id=label)
    await ok("text into a Win32 field", B, seen, action="input", control_id=201, text="ünï 1\u09ac", **F)
    await ok("it holds it", "desktop_read_element", lambda g: g["element"]["text"] == "ünï 1\u09ac", control_id=201, **F)
    await no("not one of two twins", "2 elements fit", B, action="click", name="Twin", **F)
    W = {"window": app.hwnd}
    await ok("tick a WPF box", B, lambda g: seen(g) and app.count("press", "Agree") <= 1, action="click", name="Agree", type="CheckBox", **W)
    await ok("it is ticked", "desktop_read_element", lambda g: g["element"]["checked"] is True, name="Agree", type="CheckBox", **W)
    await ok("choose a WPF radio button", B, seen, action="click", name="Large", type="RadioButton", **W)
    await ok("text into a WPF field", B, seen, action="input", name="Name field", text="quiet words", **W)
    await ok("scroll a list", B, lambda g: seen(g) and app.count("scrolled", "0") == 0, action="scroll", name="Rows", type="List", direction="down", **W)
    await ok("and to its start again", B, lambda g: seen(g) and g["at_end"], action="scroll", name="Rows", type="List", direction="up", **W)
    presses = app.count("press", "Nothing")
    await ok("a button without effect is unverified", B, lambda g: not seen(g) and app.count("press", "Nothing") == presses + 1, action="click", name="Nothing", type="Button", **W)
    app.tell("disable Send")
    await no("a greyed out one is refused", "greyed out", B, action="click", name="Send", type="Button", **W)
    began = time.monotonic()
    got = await ok("a press that opens a dialog", B, lambda g: seen(g) and "Details" in g["observed"], action="click", name="Details", type="Button", **W)
    say("does not hang on it", time.monotonic() - began < 5, time.monotonic() - began)
    await no("the window behind it is held back", "dialog open", B, action="click", name="Apply", type="Button", **W)
    await ok("close the dialog", B, seen, action="click", name="Close it", window="Details")
    say("the pointer did not move", win32api.GetCursorPos() == pointer, (pointer, win32api.GetCursorPos()))
    # ---- wait
    await call("desktop_window", action="activate", window=fixed.hwnd)
    waiting = asyncio.create_task(call("desktop_wait_for", text="Finished (change", window=app.hwnd, timeout_seconds=8))
    await asyncio.sleep(0.2)
    await call(B, action="click", name="Very slow", type="Button", **W)
    began = time.monotonic()
    other, _ = await call("desktop_find", control_id=202, **F)
    say("another call gets its turn meanwhile", time.monotonic() - began < 1.5 and other["ok"], time.monotonic() - began)
    got, error = await waiting
    say("wait for a text", not error and got["met"] and got["waited_seconds"] > 1.5, got)
    await ok("wait for what does not come", "desktop_wait_for", lambda g: not g["met"] and 0.9 < g["waited_seconds"] < 2.5, text="zzqx", timeout_seconds=1, **W)
    got, _ = await call("desktop_find", name="Play", type="Button", **W)
    play = got["elements"][0]["element_id"]
    await ok("an element is there", "desktop_wait_for", lambda g: g["met"], element_id=play, timeout_seconds=1)
    app.tell("remove Play")
    await ok("wait until it is gone", "desktop_wait_for", lambda g: g["met"], element_id=play, state="gone", timeout_seconds=2)
    await no("and it cannot be used", "gone", B, action="click", element_id=play)
    await ok("wait for a greyed out one", "desktop_wait_for", lambda g: g["met"], name="Send", type="Button", state="disabled", timeout_seconds=1, **W)
    await ok("no window of that name", "desktop_wait_for", lambda g: g["met"], window="no such window here", state="gone", timeout_seconds=1)
    await no("nothing to wait for", "Say what", "desktop_wait_for")
    # ---- close
    got = await ok("closing asks, and is not answered", "desktop_window", lambda g: not seen(g) and any("Save changes" in t for t in g["dialog"]["texts"])
                   and len(g["dialog"]["buttons"]) >= 3, action="close", window=D)
    await no("nor asked twice", "dialog open", "desktop_window", action="close", window=D)
    if "dialog" in got:
        await call(B, action="click", control_id=2, window=got["dialog"]["hwnd"])          # Cancel
    say("Cancel leaves it open", win32gui.IsWindow(D) and desk.process.poll() is None)
    # ---- the icons by the clock, and two real clicks
    await ok("icons", "desktop_tray", lambda g: any(i["name"] == "Disposable test icon" for i in g["icons"]) and g["count"] > 3)
    await no("not AutoCua's own", "", "desktop_tray", action="click", icon="AutoCua")
    await no("no such icon", "0 icons", "desktop_tray", action="click", icon="zzqx")
    kit.wait_for_quiet()
    await ok("a click on the icon", "desktop_tray", lambda g: seen(g) and "icon left" in desk.lines, action="click", icon="Disposable test icon")
    await call("desktop_window", action="activate", window=app.hwnd)
    got, _ = await call("desktop_find", name="Apply", type="Button", **W)
    before = app.count("press", "Apply")
    await ok("desktop_action on a found element", "desktop_action", lambda g: g["result"]["verification"] == "verified" and app.count("press", "Apply") == before + 1,
             action="click", element_id=got["elements"][0]["element_id"], expect_name="Apply")


async def main():
    token = dotenv_values(Path(given.mcp_root) / ".env")["AUTOCUA_MCP_TOKEN"]
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=60) as client:
        async with streamable_http_client(given.url, http_client=client) as (r, w):
            async with ClientSession(r, w) as session:
                await session.initialize()

                async def call(tool_name, /, **arguments):
                    got = await session.call_tool(tool_name, arguments)
                    try:
                        return json.loads(got.content[0].text), got.is_error
                    except ValueError:
                        return {"error": got.content[0].text}, True

                desk = fixed = None
                try:
                    with kit.App("quiet") as app:
                        desk, fixed = Desk(), Desk("fixed")
                        await checks(call, app, desk, fixed)
                finally:
                    for one in (desk, fixed):
                        if one is not None:
                            one.process.kill()
    print("ALL GOOD" if not bad else f"{bad} FAILED")
    return bad


sys.exit(asyncio.run(main()))
