"""The file tools over HTTP: search, the rule for files, a stop, and what the action log keeps. All in a folder of its own.

    files_mcp_check.py --url http://127.0.0.1:8766/mcp --mcp-root DIR     (AutoCua_DATA_DIR: the server's, a test's own folder)
"""
import argparse
import asyncio
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

import httpx2
from dotenv import dotenv_values
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from AutoCua.windows.safety import rules, state

parser = argparse.ArgumentParser()
parser.add_argument("--url", default="http://127.0.0.1:8766/mcp")
parser.add_argument("--mcp-root", required=True)
given = parser.parse_args()
bad = 0


def say(name, good, why=""):
    global bad
    bad += not good
    print("PASS" if good else "FAIL", name, "" if good else str(why)[:600], flush=True)


async def main(folder):
    token = dotenv_values(Path(given.mcp_root) / ".env")["AUTOCUA_MCP_TOKEN"]
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=90) as client:
        async with streamable_http_client(given.url, http_client=client) as (r, w):
            async with ClientSession(r, w) as session:
                await session.initialize()

                async def call(tool_name, /, **arguments):
                    got = await session.call_tool(tool_name, arguments)
                    return json.loads(got.content[0].text)

                tools = {tool.name for tool in (await session.list_tools()).tools}
                say("tools", {"file_search", "file_grep", "file_index", "file_read", "file_write", "file_edit", "file_manage"} <= tools, tools)
                state.write_json(rules.path(), rules.DEFAULT)
                state.resume()
                drive = folder.drive
                for _ in range(240):
                    ready = [d for d in (await call("file_index"))["drives"] if d["drive"] == drive and d["ready"]]
                    if ready:
                        break
                    await asyncio.sleep(0.25)
                say(f"{drive} is indexed", ready)
                tag = f"q{time.time_ns()}z"
                file = str(folder / f"{tag}.txt")
                told = await call("file_write", path=file, content="alpha\nsecretword\n")
                say("write", told["ok"], told)
                told = await call("file_search", query=tag)
                say("found on all drives", [Path(r["path"]).name for r in told.get("results", [])] == [f"{tag}.txt"], told)
                told = await call("file_grep", pattern="secretw.rd", path=str(folder))
                say("grep", told["ok"] and told["files"][0]["lines"][0]["line"] == 2, told)
                told = await call("file_edit", path=file, edits=[{"old": "alpha", "new": "beta"}])
                say("edit", told["ok"] and "beta" in (await call("file_read", paths=file))["text"], told)
                state.write_json(rules.path(), {**rules.DEFAULT, "tools": {"files": "block"}})
                told = await call("file_manage", action="delete", paths=file)
                say("a rule", not told["ok"] and Path(file).exists() and (await call("file_read", paths=file))["ok"], told)
                state.write_json(rules.path(), rules.DEFAULT)
                told = await call("file_manage", action="delete", paths=[file])
                say("to the bin", told["ok"] and not Path(file).exists(), told)
                say("gone from the index", (await call("file_search", query=tag))["total"] == 0)
                rows = (await call("action_log", minutes=5))["actions"]
                text = json.dumps(rows)
                say("the log has the path, not the text", tag in text and "secretw" not in text and "beta" not in text, text)
                times = []
                for _ in range(20):
                    began = time.perf_counter()
                    told = await call("file_search", query="report")
                    times.append((time.perf_counter() - began) * 1000)
                print(f"'report' over HTTP: median {sorted(times)[10]:.0f} ms, {told['total']} hits, {told['ms']} ms of it the search, {told.get('notes')}")


folder = Path(tempfile.mkdtemp(prefix="files_mcp_", dir=Path.cwd() / "work"))
try:
    asyncio.run(main(folder))
finally:
    shutil.rmtree(folder)
sys.exit(bad > 0)
