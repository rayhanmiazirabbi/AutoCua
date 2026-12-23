"""The MCP server's desktop, watch and Agent screen tools at work in disposable windows, over HTTP.

    mcp_check.py --url http://127.0.0.1:8766/mcp --mcp-root DIR

It uses the real mouse for some seconds, in its own windows, once nobody has touched it for 5 s. It does not
use the user's clipboard: desktop_action's `input` (a paste) and `screenshot_element` (a copy) are left out.
"""
import argparse
import asyncio
import json
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import httpx2
import win32clipboard
import win32gui
from dotenv import dotenv_values
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

parser = argparse.ArgumentParser()
parser.add_argument("--url", default="http://127.0.0.1:8766/mcp")
parser.add_argument("--mcp-root", default=str(HERE.parents[2]))
given = parser.parse_args()
bad, done = 0, set()


def say(name, good, why=""):
    global bad
    bad += not good
    print("PASS" if good else "FAIL", name, "" if good else str(why)[:300], flush=True)


async def main():
    import win32api

    end = time.monotonic() + 40
    while (win32api.GetTickCount() - win32api.GetLastInputInfo()) & 0xFFFFFFFF < 5000:
        if time.monotonic() > end:
            print("BUSY")
            return
        await asyncio.sleep(0.3)
    clipboard, front, pointer = (win32clipboard.GetClipboardSequenceNumber(), win32gui.GetForegroundWindow(),
                                 win32api.GetCursorPos())
    app = subprocess.Popen([sys.executable, str(HERE / "input_app.py"), "600", "300"], stdout=subprocess.PIPE, text=True)
    lines, hwnd = [], int(app.stdout.readline().split()[1])
    threading.Thread(target=lambda: lines.extend(iter(lambda: app.stdout.readline().strip(), "")), daemon=True).start()
    form = subprocess.Popen([sys.executable, str(HERE / "form_app.py")])
    token = dotenv_values(Path(given.mcp_root) / ".env")["AUTOCUA_MCP_TOKEN"]
    try:
        async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=60) as client:
            async with streamable_http_client(given.url, http_client=client) as (r, w):
                async with ClientSession(r, w) as session:
                    await session.initialize()

                    async def call(tool, **arguments):
                        done.add(tool)
                        got = await session.call_tool(tool, arguments)
                        return json.loads(got.content[0].text), got.is_error, len(got.content) > 1

                    async def mouse(want, **arguments):
                        del lines[:]
                        said, error, _ = await call("desktop_mouse_coords", **arguments)
                        await asyncio.sleep(0.2)
                        say("mouse " + arguments["action"], not error and all(any(l.startswith(x) for l in lines) for x in want),
                            (said, lines))

                    await mouse(["move 50 60"], action="move", x=650, y=360)
                    await mouse(["ldown 50 60", "lup 50 60"], action="click", x=650, y=360)
                    await asyncio.sleep(0.6)
                    await mouse(["ldown", "ldouble"], action="double_click", x=700, y=360)
                    await mouse(["rdown", "rup"], action="right_click", x=700, y=360)
                    await mouse(["ldown 20 40", "lup 220 140"], action="drag", x=620, y=340, end_x=820, end_y=440)
                    say("mouse was held during the drag", sum(l.endswith("held") for l in lines) > 10, lines)
                    del lines[:]
                    said, error, _ = await call("desktop_action", action="typewrite", text="Hello 42", app="autocua-input")
                    await asyncio.sleep(0.2)
                    text = "".join(chr(int(l.split()[1], 16)) for l in lines if l.startswith("char"))
                    say("typewrite", not error and text == "Hello 42", (said, text))
                    del lines[:]
                    said, error, _ = await call("desktop_action", action="hotkey", shortcut="shift+f7", app="autocua-input")
                    await asyncio.sleep(0.2)
                    say("hotkey", not error and [l.split()[:2] for l in lines if l.startswith("down")] ==
                        [["down", "0x10"], ["down", "0x76"]], lines)
                    said, error, _ = await call("desktop_action", action="release_all")
                    say("release_all", not error, said)

                    win32gui.ShowWindow(hwnd, 0)        # it is always on top: the scan would be of it
                    said, error, _ = await call("desktop_action", action="hotkey", shortcut="shift", app="autocua-form")
                    say("app brings a window to the front", not error and said["foreground"] == "autocua-form", said)
                    found, error, picture = await call("desktop_scan", max_tree_chars=6000)
                    button = re.search(r'\[(\d+)\]<element name="Select"', found["element_tree"])
                    say("desktop_scan", not error and picture and found["application"] == "autocua-form" and button, found)
                    if button:
                        for action in ("click", "double_click", "right_click"):
                            said, error, _ = await call("desktop_action", action=action, element_id=button[1],
                                                        scan_id=found["scan_id"], expect_name="Select")
                            say(f"element {action}", not error, said)
                        said, error, _ = await call("desktop_action", action="scroll", element_id=button[1], direction="left")
                        say("element scroll", not error, said)
                        said, error, _ = await call("desktop_action", action="click", element_id=button[1], scan_id="000000")
                        say("stale scan refused", error, said)
                    win32gui.ShowWindow(hwnd, 4)
                    said, error, picture = await call("desktop_screenshot")
                    say("desktop_screenshot", not error and picture and said["original_size"] == [
                        win32api.GetSystemMetrics(0), win32api.GetSystemMetrics(1)], said)
                    said, error, _ = await call("desktop_ocr")
                    say("desktop_ocr", not error and said["line_count"] > 0, said)

                    said, error, _ = await call("desktop_watch_start", ocr=True, scan=True)
                    say("desktop_watch_start", not error and said["backend"] == "dxgi", said)
                    seen = 0
                    for _ in range(30):
                        said, error, _ = await call("desktop_watch_latest")
                        if "ocr" in said and "scan" in said:
                            break
                        await asyncio.sleep(0.5)
                    say("watch gives OCR and a scan", "ocr" in said and "scan" in said and said["ocr"]["result"], said.get("workers"))
                    seen = said["sequence"]
                    waiting = asyncio.create_task(call("desktop_watch_latest", after=seen, wait_ms=3000, include_image=True))
                    await asyncio.sleep(0.2)
                    win32gui.MoveWindow(hwnd, 640, 320, 400, 300, True)
                    said, error, picture = await waiting
                    say("watch waits for a change, with its picture", not error and said["changed"] and picture, said)
                    said, error, _ = await call("desktop_screenshot")
                    say("desktop_screenshot while watching", not error, said)
                    said, error, _ = await call("desktop_scan", include_image=False)
                    say("desktop_scan while watching", not error, said)
                    said, error, _ = await call("desktop_watch_stop")
                    say("desktop_watch_stop", not error and said["stopped"], said)
                    said, error, _ = await call("desktop_watch_latest")
                    say("watch says it is off", error, said)

                    said, error, _ = await call("agent_screen_start")
                    say("agent_screen_start", not error, said)
                    said, error, _ = await call("agent_screen_launch", command=f'"{sys.executable}" "{HERE / "form_app.py"}"')
                    say("agent_screen_launch", not error and "autocua-form" in str(said), said)
                    await asyncio.sleep(1)
                    found, error, picture = await call("agent_screen_scan")
                    edit = re.search(r'\[(\d+)\]<element [^>]*type="Edit"', found["element_tree"])
                    button = re.search(r'\[(\d+)\]<element name="Select"', found["element_tree"])
                    say("agent_screen_scan", not error and picture and edit and button and '"Start"' not in found["element_tree"], found)
                    if edit and button:
                        said, error, _ = await call("agent_screen_action", action="input", element_id=edit[1], text="agent 1",
                                                    scan_id=found["scan_id"])
                        say("agent input is verified", not error and said["result"]["verification"] == "verified", said)
                        for arguments in ({"action": "typewrite", "text": " more"}, {"action": "hotkey", "shortcut": "ctrl+a"},
                                          {"action": "click", "element_id": button[1]},
                                          {"action": "double_click", "element_id": button[1]},
                                          {"action": "right_click", "element_id": button[1]}):
                            said, error, _ = await call("agent_screen_action", **arguments)
                            say("agent " + arguments["action"], not error, said)
                    for tool, arguments in (("agent_screen_screenshot", {}), ("agent_screen_status", {}),
                                            ("agent_screen_run_shell", {"command": "echo ok"}), ("agent_screen_stop", {})):
                        said, error, _ = await call(tool, **arguments)
                        say(tool, not error, said)
                    say("the clipboard was not touched", win32clipboard.GetClipboardSequenceNumber() == clipboard,
                        "changed, by this or by somebody using the machine")
    finally:
        for process in (app, form):
            process.kill()
        win32api.SetCursorPos(pointer)
        try:
            win32gui.SetForegroundWindow(front)
        except Exception:
            pass
    print("tools used:", ", ".join(sorted(done)))


asyncio.run(main())
print("failures", bad)
sys.exit(bool(bad))
