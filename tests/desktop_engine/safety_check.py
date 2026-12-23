"""The MCP server's rules, stop and log at work, over HTTP. It uses no mouse or key: only a message to a guardian of its own.

    safety_check.py --url http://127.0.0.1:8766/mcp --mcp-root DIR     (AutoCua_DATA_DIR: the server's, a test's own folder)
"""
import argparse
import asyncio
import ctypes
import json
import subprocess
import sys
import time
from pathlib import Path

import httpx2
import psutil
from dotenv import dotenv_values
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from AutoCua.windows.safety import guardian_running, rules, state

parser = argparse.ArgumentParser()
parser.add_argument("--url", default="http://127.0.0.1:8766/mcp")
parser.add_argument("--mcp-root", required=True)
given = parser.parse_args()
bad = 0


def say(name, good, why=""):
    global bad
    bad += not good
    print("PASS" if good else "FAIL", name, "" if good else str(why)[:600], flush=True)


def rule(**told):
    state.write_json(rules.path(), {**rules.DEFAULT, **told})


async def main():
    token = dotenv_values(Path(given.mcp_root) / ".env")["AUTOCUA_MCP_TOKEN"]
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=90) as client:
        async with streamable_http_client(given.url, http_client=client) as (r, w):
            async with ClientSession(r, w) as session:
                await session.initialize()

                async def call(tool_name, /, **arguments):
                    got = await session.call_tool(tool_name, arguments)
                    return json.loads(got.content[0].text), got.is_error

                names = {tool.name for tool in (await session.list_tools()).tools}
                say(f"tools ({len(names)})", {"safety_status", "action_log", "desktop_scan", "agent_run_start", "android_scan"} <= names, names)
                rule()
                state.resume()
                for _ in range(50):
                    if guardian_running() and (state.folder() / "guardian.json").exists():
                        break
                    await asyncio.sleep(0.1)
                await asyncio.sleep(0.5)
                told, _ = await call("safety_status")
                say("status", told["guardian_running"] and not told["stopped"] and told["hotkey"] and told["rules"]["default"] == "allow", told)
                print("     hotkey:", told["hotkey"])

                got, error = await call("shell_run", command="echo allowed --password hunter2")
                say("shell allowed by default", not error, got)
                for tool, arguments in (("desktop_screenshot", {}), ("desktop_list_windows", {}), ("desktop_scan", {"include_image": False}),
                                        ("autocua_status", {}), ("agent_run_list", {})):
                    got, error = await call(tool, **arguments)
                    say(tool, not error, got)

                rule(tools={"shell": "block"})
                got, error = await call("shell_run", command="echo no")
                say("shell blocked", error and got["refused"] == "blocked", got)
                got, error = await call("agent_run_start", mode="coder", task="nothing")
                say("a coder needs the shell", error and got["refused"] == "blocked", got)
                got, error = await call("agent_screen_launch", command="powershell -c dir")
                say("a shell started as an app", error and got["refused"] == "blocked", got)
                rule(default="block")
                got, error = await call("desktop_mouse_coords", action="click", x=400, y=400)
                say("a click in a blocked app", error and "rules do not allow" in got["error"], got)
                got, error = await call("desktop_action", action="typewrite", text="never typed")
                say("typing in a blocked app", error and "rules do not allow" in got["error"], got)
                got, error = await call("desktop_action", action="hotkey", shortcut="shift")
                say("a shortcut in a blocked app", error and "rules do not allow" in got["error"], got)
                (rules.path()).write_text("{oops")
                got, error = await call("shell_run", command="echo no")
                say("a mistake in the rules blocks", error and got["refused"] == "blocked", got)

                rule(tools={"shell": "ask"})
                asked = asyncio.create_task(call("shell_run", command="echo asked"))
                user32, hwnd = ctypes.windll.user32, 0
                user32.FindWindowW.restype = ctypes.c_void_p
                for _ in range(60):
                    await asyncio.sleep(0.1)
                    hwnd = user32.FindWindowW("AutoCuaQuestion", None)
                    if hwnd and user32.IsWindowVisible(ctypes.c_void_p(hwnd)):
                        break
                say("the question shows", bool(hwnd))
                await asyncio.sleep(1.2)
                box = ctypes.wintypes.RECT()
                user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(box))
                from PIL import ImageGrab
                user32.SetProcessDPIAware()
                ImageGrab.grab((box.left, box.top, box.right, box.bottom)).save(state.folder() / "question.png")
                for message in (0x0201, 0x0202, 0x0010, 0x0111):            # a press and a close by a program
                    user32.PostMessageW(ctypes.c_void_p(hwnd), message, 1, (150 << 16) | 60)
                await asyncio.sleep(1)
                say("a program cannot answer or close it", not asked.done())
                state.stop("the check")
                user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
                pid = ctypes.c_uint32()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                psutil.Process(pid.value).kill()                            # this check's own server's question
                got, error = await asked
                say("no answer means no", error and got["refused"] == "stopped", got)
                for tool, arguments in (("shell_run", {"command": "echo"}), ("desktop_screenshot", {}), ("agent_screen_start", {}),
                                        ("desktop_action", {"action": "typewrite", "text": "x"})):
                    got, error = await call(tool, **arguments)
                    say(f"stopped: {tool}", error and got["refused"] == "stopped", got)
                got, error = await call("action_log", limit=3)
                say("stopped: the log can be read", not error and got["count"] == 3, got)
                state.resume()
                rule()

                # The hotkey's own message to this server's guardian: a run and a command end, all is stopped.
                run = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
                state.register(run.pid, "job")
                slow = asyncio.create_task(call("shell_run", command="ping -n 40 127.0.0.1"))
                await asyncio.sleep(1.5)
                user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
                mine = state.read_json(state.folder() / "guardian.json")["pid"]
                found = []
                each = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_ssize_t)

                def look(window, _):
                    of, kind = ctypes.c_uint32(), ctypes.create_unicode_buffer(64)
                    user32.GetWindowThreadProcessId(window, ctypes.byref(of))
                    user32.GetClassNameW(ctypes.c_void_p(window), kind, 64)
                    if of.value == mine and kind.value == "AutoCuaGuardian":
                        found.append(window)
                    return 1

                user32.EnumWindows(each(look), 0)
                began = time.monotonic()
                user32.PostMessageW(found[0], 0x0312, 1, 0)
                try:
                    run.wait(5)
                except subprocess.TimeoutExpired:
                    pass
                say(f"the hotkey ends a run ({(time.monotonic() - began) * 1000:.0f} ms)", run.poll() is not None)
                try:
                    await asyncio.wait_for(asyncio.shield(slow), 8)
                    say(f"and the command going on ({(time.monotonic() - began) * 1000:.0f} ms)", True)
                except asyncio.TimeoutError:
                    say("and the command going on", False)
                    await slow
                say("and stops everything", state.stopped() and state.details()["by"] == state.read_json(state.folder() / "guardian.json")["hotkey"], state.details())
                state.resume()

                psutil.Process(mine).kill()
                await asyncio.sleep(0.5)
                await call("autocua_status")
                await asyncio.sleep(2)
                say("a guardian that was ended comes back", guardian_running())

                got, _ = await call("action_log", limit=200)
                text = json.dumps(got)
                say("no typed text or password in the log", "never typed" not in text and "hunter2" not in text)
                got, _ = await call("action_log", summary=True)
                say("summary", any(row["tool"] == "shell_run" and row["refused"] for row in got["tools"]), got)
                got, _ = await call("action_log", tool="desktop_mouse_coords")
                say("the app is logged", got["count"] and got["actions"][0]["status"] == "refused" and got["actions"][0].get("app"), got)
    print("ALL GOOD" if not bad else f"{bad} FAILED")
    return bad


sys.exit(asyncio.run(main()))
