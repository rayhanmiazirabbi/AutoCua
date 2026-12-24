"""Agent Screens in the control app, live: several at once, watched, taken over, worked in as the user does, handed back.

    screens_check.py --home DIR         as for control_check.py: a .env there with AUTOCUA_MCP_PORT of a free port.

The desktops get a name of their own. Chrome (with a profile of its own) and Character Map are opened there. The user's mouse,
keyboard and screen are not used."""
import argparse
import io
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if "--child" in sys.argv:           # another process with an Agent Screen, as an agent's run is one
    from AutoCua.agent_screen.windows import service, turns

    turns.tell(who="Second agent", purpose="Looks at a table of characters")
    service.agent_screen().launch("charmap.exe", "Character Map")
    print("up", flush=True)
    for word in sys.stdin:
        if word.strip() == "act":
            with turns.agent_acts():
                pass
            print("acted", flush=True)
        elif word.strip() == "place":
            from AutoCua.agent_screen.windows import hands

            with turns.users_hand():
                print(json.dumps(hands._there(lambda: hands._box(hands.windows()[0]["id"]))), flush=True)
    service.stop()
    sys.exit()

sys.path.insert(0, str(ROOT))
os.environ["AUTOCUA_AGENT_SCREEN_DESKTOP"] = "AutoCuaCheck"
os.environ["AUTOCUA_AGENT_SCREEN_VIEWER"] = "0"
parser = argparse.ArgumentParser()
parser.add_argument("--home", required=True)
given = parser.parse_args()

from PIL import Image

from autocua_desktop.api import Api
from autocua_desktop.home import Home
from autocua_desktop.server import Server
from autocua_desktop.tunnel import Tunnel
from autocua_desktop.watch import Watch

home = Home(given.home)
server = Server(home)
tunnel = Tunnel(home, server)
watch = Watch(home, server, tunnel, lambda *a: print("  notice:", *a))
api = Api(home, server, tunnel, watch)
if server.port == 8765:
    sys.exit("That is the live server's port.")
PAGE = """<!doctype html><title>-</title><body style="margin:0;font:20px sans-serif;height:4000px">
<input id=t style="position:fixed;left:5%;top:10%;width:40%;height:8%"><button id=b style="position:fixed;left:55%;top:10%;width:20%;height:8%">Press</button>
<input id=r type=range value=0 style="position:fixed;left:5%;top:40%;width:80%"><div id=d style="position:fixed;left:55%;top:60%;width:20%;height:10%;background:#ccc">two</div>
<script>let n=0,two=0,k="";const say=()=>document.title=["autocua-check",t.value,n,two,r.value,Math.round(scrollY),k].join("|");
b.onclick=()=>{n++;say()};d.ondblclick=()=>{two++;say()};t.oninput=r.oninput=say;onscroll=say;onkeydown=e=>{k=(e.ctrlKey?"^":"")+e.key;say()};say()</script>"""
bad = 0


def say(name, good, why=""):
    global bad
    bad += not good
    print("PASS" if good else "FAIL", name, "" if good else str(why)[:500], flush=True)


def until(met, seconds=8.0):
    end = time.monotonic() + seconds
    while not (found := met()) and time.monotonic() < end:
        time.sleep(0.1)
    return found


def screens():
    return {one["pid"]: one for one in watch.look()["screens"]}


def do(*events):
    told = api.screen_act(mine, list(events))
    if not told["ok"] or told["failed"]:
        print("  not done:", told)
    return told


def page():
    title = next((w["title"] for w in screens()[mine]["windows"] if w["title"].startswith("autocua-check")), "")
    return dict(zip(("name", "text", "pressed", "double", "range", "scroll", "key"), title.split("|")))


def click(x, y, **more):
    return do({"do": "click", "x": x, "y": y, "button": 0, "count": 1, **more})


child = None
folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
try:
    from AutoCua.utils.chrome import find_chrome

    say("the server starts", (t := api.server_start())["ok"], t)
    say("its Agent Screen starts", (t := api.screen_start())["ok"], t)
    mine = watch.look()["control"]["pid"]
    child = subprocess.Popen([sys.executable, __file__, "--child"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    child.stdout.readline()
    two = screens()
    other = next((pid for pid in two if pid != mine), None)
    say("both are seen", len(two) == 2 and two[other]["who"] == "Second agent", two)
    say("each has a desktop of its own", len({one["name"] for one in two.values()}) == 2, two)

    site = Path(folder.name, "page.html")
    site.write_text(PAGE, encoding="utf-8")
    command = f'"{find_chrome()}" --user-data-dir="{folder.name}\\profile" --no-first-run --no-default-browser-check --app={site.as_uri()}'
    from autocua_desktop.server import tokens
    import urllib.request

    asked = urllib.request.Request(server.url + "/mcp", data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "agent_screen_launch", "arguments": {"command": command, "name": "Chrome"}}}).encode(), headers={
        "Authorization": f"Bearer {home.env()[tokens.MAIN_NAME]}", "Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
    urllib.request.urlopen(asked, timeout=60).read()
    say("an app opens there", until(page, 20), screens()[mine])
    time.sleep(1.5)
    say("and only there", not any(w["title"].startswith("autocua") for w in screens()[other]["windows"]))

    small = api.screen_small(other, 480)
    say("a small picture", small["ok"] and small["jpeg"], small)
    import base64

    began, seen, count = time.monotonic(), 0, 0
    while time.monotonic() - began < 2:
        told = api.screen_film(mine, 1280, seen)
        count, seen = count + bool(told.get("jpeg")), told.get("seen", seen)
        last = told.get("jpeg") or last if count > 1 else told.get("jpeg")
    say(f"the film ({count / 2:.0f} pictures a second)", count > 4 and Image.open(io.BytesIO(base64.b64decode(last))).width == 1280, told)

    say("nothing goes through before it is taken over", not click(0.5, 0.5)["ok"])
    began = time.monotonic()
    say("taken over", (t := api.screen_take(mine))["ok"] and screens()[mine]["turn"] == "user" and screens()[mine]["here"], t)
    print(f"  after {time.monotonic() - began:.2f} s")
    say("the other agent is not held", screens()[other]["turn"] != "user")

    from AutoCua.agent_screen.windows import link

    box = two[mine]["size"]
    began = time.monotonic()
    click(0.65, 0.2)
    print(f"  a click took {time.monotonic() - began:.2f} s;", page())
    # The page's own place: found by its button, for the window's title bar takes some of the height.
    top = next((y / 100 for y in range(8, 30, 2) if (click(0.65, y / 100), time.sleep(0.15), int(page().get("pressed") or 0))[2]), None)
    say("a click", top, page())
    pressed = int(page()["pressed"])
    click(0.25, top)
    began = time.monotonic()
    do({"do": "text", "text": "Hello, wörld ক"})
    say(f"typing ({time.monotonic() - began:.2f} s)", until(lambda: page()["text"] == "Hello, wörld ক", 2), page())
    do({"do": "key", "key": "ctrl+a"}, {"do": "text", "text": "b"}, {"do": "key", "key": "backspace"}, {"do": "text", "text": "ok"})
    say("keys and text in their order", until(lambda: page()["text"] == "ok", 2), page())
    began = time.monotonic()
    do(*[{"do": "key", "key": "left"}] * 10)
    print(f"  ten arrow keys took {time.monotonic() - began:.2f} s")
    click(0.65, 0.68)
    click(0.65, 0.68, count=2)
    say("a double click", until(lambda: page()["double"] == "1", 2), page())
    slider = next((y / 100 for y in range(38, 60) if (click(0.4, y / 100), time.sleep(0.1), page()["range"] != "0")[2]), 0.45)
    before = page()["range"]
    do({"do": "down", "x": 0.4, "y": slider}, *[{"do": "move", "x": 0.4 + n / 40, "y": slider} for n in range(1, 9)], {"do": "up", "x": 0.6, "y": slider})
    say("a drag", until(lambda: int(page()["range"]) > int(before) + 10, 2), (before, page()))
    do({"do": "wheel", "x": 0.3, "y": 0.8, "dy": 360, "dx": 0})
    say("the wheel", until(lambda: int(page()["scroll"]) > 50, 3), page())

    window = next(w for w in screens()[mine]["windows"] if w["title"].startswith("autocua"))
    say("a refused key says so", "Windows" in str(do({"do": "key", "key": "alt+tab"})["failed"]))
    say("handed back", api.screen_give()["ok"] and screens()[mine]["turn"] != "user")
    say("nothing goes through after", not click(0.5, 0.5)["ok"])

    mine, first = other, mine
    say("the other one is taken over", api.screen_take(mine)["ok"] and screens()[mine]["turn"] == "user" and screens()[first]["turn"] != "user")
    window = screens()[mine]["windows"][0]

    def place():
        child.stdin.write("place\n")
        child.stdin.flush()
        return json.loads(child.stdout.readline())

    was, (wide, high) = place(), screens()[mine]["size"]
    x, y = (was[0] + 150) / wide, (was[1] + 15) / high
    do({"do": "down", "x": x, "y": y}, {"do": "move", "x": x + 0.05, "y": y + 0.05}, {"do": "up", "x": x + 0.1, "y": y + 0.1})
    say("a window is dragged by its title", until(lambda: place()[0] > was[0] + 50 and place()[1] > was[1] + 30, 2), (was, place()))
    was = place()
    bar = next((x for x in range(was[2] - 180, was[2] - 60, 15) if (click(x / wide, (was[1] + 15) / high), time.sleep(0.2), screens()[mine]["windows"][0]["minimized"])[2]), None)
    if bar:
        do({"do": "bring", "id": window["id"]})
        say("a minimized window comes back", until(lambda: not screens()[mine]["windows"][0]["minimized"], 3), screens()[mine]["windows"])
    else:
        say("minimized", False, screens()[mine]["windows"])

    child.stdin.write("act\n")
    child.stdin.flush()
    time.sleep(0.3)
    watch.screens._lines[(mine, "hands")].close()       # as when the app ends
    say("an app that ends hands it back, and the agent goes on", child.stdout.readline().strip() == "acted" and screens()[mine]["turn"] != "user")
    say("the second one closes", (t := api.screen_close(mine))["ok"] and mine not in screens(), t)
    say("the first one is as it was", first in screens() and page)
    say("it closes, too", (t := api.screen_close(first))["ok"] and not screens(), t)
finally:
    if child:
        child.stdin.close()
        child.wait(20)
    api.server_stop()
    time.sleep(1)
    folder.cleanup()
print(json.dumps({"failed": bad}))
sys.exit(bool(bad))
