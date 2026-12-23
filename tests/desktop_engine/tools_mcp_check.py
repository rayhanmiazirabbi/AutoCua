"""The transfer, job, program, user and picture tools over HTTP. It opens small windows of its own on the user's desktop, minimized or
behind theirs, and for a moment a notice and a question. The user's clipboard is not touched.

    tools_mcp_check.py --url http://127.0.0.1:8766/mcp --mcp-root DIR     (AutoCua_DATA_DIR: the server's, a test's own folder)
"""
import argparse
import asyncio
import base64
import io
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

import httpx2
from dotenv import dotenv_values
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from PIL import Image

from AutoCua.windows.safety import rules, state

parser = argparse.ArgumentParser()
parser.add_argument("--url", default="http://127.0.0.1:8766/mcp")
parser.add_argument("--mcp-root", required=True)
given = parser.parse_args()
APP = str(Path(__file__).with_name("tools_app.py"))
PYTHON = str(Path(sys.executable).with_name("pythonw.exe"))       # without a console window
bad = 0


def say(name, good, why=""):
    global bad
    bad += not good
    print("PASS" if good else "FAIL", name, "" if good else str(why)[:700], flush=True)


async def main(folder):
    token = dotenv_values(Path(given.mcp_root) / ".env")["AUTOCUA_MCP_TOKEN"]
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=90) as client:
        async with streamable_http_client(given.url, http_client=client) as (r, w):
            async with ClientSession(r, w) as session:
                await session.initialize()

                async def full(tool_name, /, **arguments):
                    got = await session.call_tool(tool_name, arguments)
                    return json.loads(got.content[0].text), got.content[1:]

                async def call(tool_name, /, **arguments):
                    return (await full(tool_name, **arguments))[0]

                new = {"file_download", "file_upload", "file_hash", "file_archive", "file_watch", "shell_job_start", "shell_job_status",
                       "shell_job_output", "shell_job_stop", "desktop_launch", "process_list", "process_stop", "user_presence", "user_notify",
                       "user_ask", "clipboard_get", "clipboard_set", "print_status", "print_file"}
                tools = {tool.name for tool in (await session.list_tools()).tools}
                say("tools", new <= tools, new - tools)
                state.write_json(rules.path(), rules.DEFAULT)
                state.resume()

                # files, with the largest part there is
                data = os.urandom((2 << 20) + 5000)
                target = str(folder / "big.bin")
                told = await call("file_upload", data=base64.b64encode(data[:2 << 20]).decode(), path=target, last=False)
                say("the largest part arrives", told.get("next_offset") == 2 << 20, told)
                told = await call("file_upload", data=base64.b64encode(data[2 << 20:]).decode(), upload_id=told.get("upload_id"), offset=2 << 20)
                say("upload", told["ok"] and Path(target).read_bytes() == data, told)
                first, more = await full("file_download", path=target)
                second, rest = await full("file_download", path=target, offset=first["next_offset"], version=first["version"])
                say("download", base64.b64decode(more[0].resource.blob) + base64.b64decode(rest[0].resource.blob) == data, first)

                # a watch, while a job makes the file
                watch = await call("file_watch", path=str(folder), names="*.txt", wait_seconds=0)
                job = await call("shell_job_start", command="Start-Sleep 1; 'done' | Set-Content out.txt; 'written'", cwd=str(folder))
                told = await call("file_watch", watch_id=watch["watch_id"], wait_seconds=20)
                say("a job's file is seen", [Path(e["path"]).name for e in told["events"]] == ["out.txt"], told)
                told = await call("shell_job_status", job_id=job["job_id"])
                say("the job", told["status"] == "success" and "written" in told["last_lines"], told)

                # programs
                tag = f"tools{time.time_ns()}"
                before = await call("user_presence")
                say("presence", before["ok"] and before["idle_seconds"] >= 0 and before["locked"] is not None, before)
                told = await call("desktop_launch", target=PYTHON, args=[APP, tag], window="minimized", wait_seconds=15)
                window = (told.get("windows") or [{}])[0]
                say("launched minimized", window.get("title") == tag and window["state"] == "minimized", told)
                say("the user's window stays in front", (await call("user_presence"))["in_front"] != tag)
                listed = await call("process_list", name=tag)
                say("listed as started here", listed["total"] == 1 and listed["processes"][0].get("started_here"), listed)
                error = (await call("desktop_screenshot", window=tag)).get("error", "")
                say("no picture of a minimized one", "minimized" in error, error)
                ended = await call("process_stop", pid=listed["processes"][0]["pid"])
                say("ended politely", ended.get("ended") and (await call("process_list", name=tag))["total"] == 0, ended)
                told = await call("process_stop", pid=os.getpid())
                say("another's process is left alone", not told["ok"] and "not started" in told["error"], told)
                told = await call("desktop_launch", target=PYTHON, args=[APP, tag + "b", "ask"], window="background", wait_seconds=15)
                window = (told.get("windows") or [{}])[0]
                await asyncio.sleep(0.5)
                shot, picture = await full("desktop_screenshot", window=window.get("hwnd"))
                seen = Image.open(io.BytesIO(base64.b64decode(picture[0].data))) if picture else None
                middle = seen.getpixel((seen.width // 2, seen.height // 2)) if seen else (0, 0, 0)
                say("a window behind others has its picture", middle[0] > 230 and middle[1] < 40, (shot, middle))
                pid = (await call("process_list", name=tag + "b"))["processes"][0]["pid"]
                told = await call("process_stop", pid=pid)
                say("a question of its program is told, not answered", told.get("ended") is False and "Save changes?" in str(told.get("dialog")), told)
                told = await call("process_stop", pid=pid, force=True)
                say("ended by force", told.get("ended"), told)
                told = await call("desktop_launch", target="ms-settings:display")
                say("other addresses are refused", not told["ok"], told)
                told = await call("desktop_launch", target="no-such-program-here")
                say("an unknown program", "not" in told.get("error", "") or "No program" in told["error"], told)

                # pictures
                told, picture = await full("desktop_screenshot", region=[10, 20, 210, 120])
                say("a region", told["returned_size"] == [200, 100] and told["place"]["left"] == 10, told)
                told, picture = await full("desktop_screenshot", monitor=0, max_width=800)
                say("all monitors", told["ok"] and len(picture) == 1 and told["monitors"][0]["primary"], told)
                say("a monitor that is not there", not (await call("desktop_screenshot", monitor=9))["ok"])
                told, picture = await full("desktop_screenshot")
                say("the primary one as before", told["ok"] and "place" not in told and len(picture) == 1, told)

                # the user
                told = await call("user_notify", message="A test of AutoCua's notices. Nothing to do.")
                say("a notice", told["ok"], told)
                print("     shown:", told.get("shown"))
                told = await call("user_ask", question="A test of AutoCua's questions. It goes away by itself.", choices=["One", "Two"], wait_seconds=2)
                say("a question waits", told["ok"] and told["answer"] is None and told["why"] == "waiting", told)
                other = await call("user_ask", question="Another?", wait_seconds=0)
                say("one at a time", not other["ok"], other)
                told = await call("user_ask", question_id=told["question_id"], close=True)
                say("it is taken away", told["ok"] and told["answer"] is None and told["why"] == "closed", told)

                # the viewer and printers: only looked at
                told = await call("agent_screen_viewer", action="status")
                say("the viewer's status", told["ok"] and "open" in told["viewer"], told)
                told = await call("print_status")
                say("printers", told["ok"] and all("state" in p or "error" in p for p in told["printers"]), told)
                told = await call("print_status", printer="Microsoft Print to PDF", cancel_job=1)
                say("only its own print jobs", not told["ok"], told)

                # rules, stop, log
                state.write_json(rules.path(), {**rules.DEFAULT, "tools": {"clipboard": "block", "print": "block", "shell": "block"}})
                for tool, arguments in (("clipboard_get", {}), ("clipboard_set", {"text": "secretword"}), ("shell_job_start", {"command": "1"}),
                                        ("desktop_launch", {"target": "cmd", "window": "minimized"})):
                    told = await call(tool, **arguments)
                    say(f"a rule blocks {tool}", not told["ok"] and "rules" in told["error"], told)
                state.write_json(rules.path(), rules.DEFAULT)
                job = await call("shell_job_start", command="ping -n 60 127.0.0.1")
                state.stop("a test")
                await asyncio.sleep(0.2)          # other processes look at it every 0.05 s
                told = await call("user_notify", message="secretword")
                refused = not told["ok"]
                for _ in range(40):
                    told = await call("shell_job_status", job_id=job["job_id"])
                    if told["status"] != "running":
                        break
                    await asyncio.sleep(0.1)
                state.resume()
                say("a stop ends jobs and refuses the rest", refused and told["status"] == "stopped by the user", told)
                text = json.dumps((await call("action_log", minutes=5, limit=200))["actions"])
                say("the log has no texts", "secretword" not in text and "big.bin" in text and "A test of" not in text)


folder = Path(tempfile.mkdtemp(prefix="tools_mcp_", dir=Path.cwd() / "work"))
try:
    asyncio.run(main(folder))
finally:
    state.write_json(rules.path(), rules.DEFAULT)
    state.resume()
    shutil.rmtree(folder)
sys.exit(bad > 0)
