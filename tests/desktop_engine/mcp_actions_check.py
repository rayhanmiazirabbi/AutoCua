"""desktop_scan's kept scanner, and actions that say what became of them, through the MCP server.
`mcp_actions_check.py --url http://127.0.0.1:8766/mcp --mcp-root DIR [--json OUT]`   In a disposable window, with the real mouse."""
import argparse
import asyncio
import json
import os
import re
import sys
import time
from pathlib import Path

import action_kit as kit

import httpx2  # noqa: E402
from dotenv import dotenv_values  # noqa: E402
from mcp import ClientSession  # noqa: E402
from mcp.client.streamable_http import streamable_http_client  # noqa: E402

parser = argparse.ArgumentParser()
parser.add_argument("--url", default="http://127.0.0.1:8766/mcp")
parser.add_argument("--mcp-root", default=str(kit.HERE.parents[2]))
parser.add_argument("--json")
given = parser.parse_args()
bad, numbers = 0, {}


def say(name, good, why=""):
    global bad
    bad += not good
    print("PASS" if good else "FAIL", name, "" if good else str(why)[:500], flush=True)


async def check(app, call):
    async def scan(**more):
        began = time.perf_counter()
        found, error = await call("desktop_scan", max_tree_chars=9000, **more)
        found["ms"] = (time.perf_counter() - began) * 1000
        assert not error, found
        return found

    def index(found, name):
        return re.search(rf'\[(\d+)\]<element name="{name}"', found["element_tree"])[1]

    async def act(found, action, name, **more):
        return await call("desktop_action", action=action, element_id=index(found, name), scan_id=found["scan_id"], expect_name=name, **more)

    app.tell("film off")
    first = [await scan() for _ in range(3)]
    kinds = [f["scan_kind"] for f in first]
    say("the scanner is kept from call to call", kinds[0] == "full" and kinds[2] in ("same", "part"), [(f["scan_kind"], f["scan_reason"]) for f in first])
    for name, options in (("kept", {}), ("full", {"full": True})):
        took = [await scan(include_image=False, **options) for _ in range(20)]
        numbers[name] = {"scan_ms": sorted(f["scan_ms"] for f in took), "call_ms": sorted(round(f["ms"], 1) for f in took)}
        say(f"{name} scans", {f["scan_kind"] for f in took} <= ({"same", "part"} if name == "kept" else {"full"}), {f["scan_kind"] for f in took})
    await scan(), await scan()
    found = await scan()
    lines = [[line.strip() for line in f["element_tree"].splitlines()] for f in (found, await scan(full=True))]
    # What OCR alone reads can differ by some words (incremental.py), and the numbers after it with that.
    elements = [[re.sub(r"^\[\d+\]", "", line) for line in tree if "OCR_TEXT" not in line] for tree in lines]
    say("a kept scan shows the elements a full one does", elements[0] == elements[1], set(elements[0]) ^ set(elements[1]))
    print("     lines only OCR reads that differ:", len({re.sub(r"^\[\d+\]", "", x) for x in lines[0]} ^ {re.sub(r"^\[\d+\]", "", x) for x in lines[1]}))

    found = await scan()
    said, error = await act(found, "click", "Apply")
    say("a click is verified", not error and said["result"]["verification"] == "verified", said)
    found = await scan()
    say("and the next scan reads only that", found["scan_kind"] == "part" and "Applied" in found["element_tree"], (found["scan_kind"], found["scan_reason"]))
    said, error = await act(found, "click", "Nothing", wait_seconds=0.5)
    say("one with no result is unverified, and says to look first", not error and said["result"]["verification"] == "unverified"
        and "before doing it again" in said["result"]["message"], said)
    said, error = await act(await scan(), "click", "Slow save", expect_text="Saved", wait_seconds=5)
    say("expect_text", said["result"]["verification"] == "verified" and "Saved" in said["result"]["observed"], said)
    said, error = await act(await scan(), "click", "Apply", expect_text="Never shown", wait_seconds=0.6)
    say("expect_text that does not come", said["result"]["verification"] == "unverified", said)
    said, error = await act(await scan(), "click", "Details", expect_window="Details")
    say("expect_window", said["result"]["verification"] == "verified", said)
    said, error = await call("desktop_action", action="hotkey", shortcut="alt+f4", app="Details")
    say("a shortcut is verified", said["result"]["verification"] == "verified", said)

    found = await scan()
    said, error = await call("desktop_watch_start", ocr=False, scan=True)
    say("desktop_watch_start beside the actions' own capture", not error and said["backend"] == "dxgi", said)
    for _ in range(30):
        said, _ = await call("desktop_watch_latest")
        if "scan" in said:
            break
        await asyncio.sleep(0.1)
    say("the watch's scan is of the same tree", "scan" in said and said["scan"]["result"]["kind"] in ("same", "part"), said.get("scan", {}).get("result", {}).get("kind"))
    said, error = await act(found, "click", "Agree")
    say("ids given out before the watch's scans still hold", not error and said["result"]["verification"] == "verified", said)
    said, error = await call("desktop_watch_stop")
    say("desktop_watch_stop", not error, said)
    said, error = await act(await scan(), "click", "Agree")
    say("and actions are watched on after it", not error and said["result"]["verification"] == "verified", said)
    say("every press was done once", [app.count("press", n) for n in ("Apply", "Nothing", "Slow save", "Details", "Agree")] == [2, 1, 1, 1, 2],
        [e for e in app.events() if e["event"] == "press"])


async def main():
    token = dotenv_values(Path(given.mcp_root) / ".env")["AUTOCUA_MCP_TOKEN"]
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=60) as client:
        async with streamable_http_client(given.url, http_client=client) as (r, w):
            async with ClientSession(r, w) as session:
                await session.initialize()

                async def call(tool, **arguments):
                    got = await session.call_tool(tool, arguments)
                    return json.loads(got.content[0].text), got.is_error

                with kit.App() as app:
                    await check(app, call)


asyncio.run(main())
if given.json:
    Path(given.json).write_text(json.dumps(numbers), encoding="utf-8")
middle = {k: {n: v[len(v) // 2] for n, v in d.items()} for k, d in numbers.items()}
print("median", middle, "\nfailures", bad)
sys.stdout.flush()
os._exit(bool(bad))
