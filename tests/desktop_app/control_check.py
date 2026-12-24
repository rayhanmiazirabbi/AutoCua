"""A real server, run by the app's own parts: started, asked, guarded, told to end, killed and started again.

    control_check.py --home DIR         DIR has a .env with AUTOCUA_MCP_PORT of a free port. Never the live one's folder.

AutoCua with its compiled module has to be importable. With --screen it also opens the Agent Screen: only where its desktop
has a name of its own, for the live server's is shared by all.
"""
import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
parser = argparse.ArgumentParser()
parser.add_argument("--home", required=True)
parser.add_argument("--screen", action="store_true")
given = parser.parse_args()

from autocua_desktop.api import Api
from autocua_desktop.home import Home
from autocua_desktop.server import Server, Trouble
from autocua_desktop.tunnel import Tunnel
from autocua_desktop.watch import Watch

home = Home(given.home)
server = Server(home)
tunnel = Tunnel(home, server)
watch = Watch(home, server, tunnel, lambda *a: print("  notice:", *a))
api = Api(home, server, tunnel, watch)
if server.port == 8765:
    sys.exit("That is the live server's port.")
bad = 0


def say(name, good, why=""):
    global bad
    bad += not good
    print("PASS" if good else "FAIL", name, "" if good else str(why)[:400], flush=True)


def code(path, **headers):
    try:
        with urllib.request.urlopen(urllib.request.Request(server.url + path, headers=headers), timeout=5) as answer:
            return answer.status
    except urllib.error.HTTPError as e:
        return e.code


def tools(token):
    try:
        return len(server.tools(token=token))
    except Trouble as e:
        return str(e)


try:
    began = time.perf_counter()
    told = api.server_start()
    say(f"start ({time.perf_counter() - began:.1f} s)", told["ok"], told)
    now = api.state()
    say("state", now["server"]["state"] == "on" and now["control"] and now["server"]["restart"] is False, now)
    say("a second start changes nothing", api.server_start()["ok"] and watch.look()["server"]["pid"] == now["server"]["pid"])

    say("test as a client", (t := api.test())["ok"] and t["tools"] > 60, t)
    key = {"X-AutoCua-Control": server.key}
    say("control needs its key", code("/control/state") == 401 and code("/control/state", **{"X-AutoCua-Control": "x"}) == 401)
    say("control is not reached by a tunnel", all(code("/control/state", **key, **{h: "1.2.3.4"}) == 404 for h in ("X-Forwarded-For", "CF-Connecting-IP", "Forwarded")))
    say("the main token does not open control", code("/control/state", Authorization=f"Bearer {api.main_show()['token']}") == 401)
    say("control's key does not open the tools", code("/mcp", **key) == 401)

    made = api.token_create(f"check {time.time()}")
    say("a named token counts", tools(made["token"]) == t["tools"], tools(made["token"]))
    api.token_revoke(made["row"]["id"])
    say("a revoked one does not", tools(made["token"]) == "The token was refused.", tools(made["token"]))
    old = api.main_show()["token"]
    say("a new main token needs no restart", api.main_new()["restart"] is False and tools(old) == "The token was refused." and tools(None) == t["tools"])

    api.set_server("AUTOCUA_MCP_LOG_LEVEL", "WARNING" if home.server_settings()["AUTOCUA_MCP_LOG_LEVEL"] == "INFO" else "INFO")
    say("a changed setting asks for a restart", api.state()["server"]["restart"] is True)
    say("the port is not changed under a running server", not api.set_server("AUTOCUA_MCP_PORT", "9999")["ok"])
    pid = api.state()["server"]["pid"]
    say("restart", api.server_restart()["ok"] and api.state()["server"]["pid"] != pid and api.state()["server"]["restart"] is False, api.state()["server"])

    api.stop_all()
    say("stopped: the page still sees", api.state()["safety"]["stopped"] and api.state()["control"])
    api.resume()
    say("resumed", not api.state()["safety"]["stopped"])

    if given.screen:
        say("Agent Screen starts", (r := api.agent_screen("start"))["ok"] and api.state()["control"]["agent_screen"]["running"], r)
        time.sleep(1)
        say("its picture", (p := api.picture(800))["ok"] and len(p["jpeg"] or "") > 1000, p)
        say("Agent Screen ends", (r := api.agent_screen("stop"))["ok"] and not api.state()["control"]["agent_screen"]["running"], r)

    import psutil

    watch.start()
    psutil.Process(api.state()["server"]["pid"]).kill()
    end = time.monotonic() + 25
    while time.monotonic() < end and not (server.health() and watch.now["server"]["state"] == "on"):
        time.sleep(0.2)
    say("a killed server comes back by itself", server.health() is not None)
    began = time.perf_counter()
    told = api.server_stop()
    say(f"stop ({time.perf_counter() - began:.1f} s), in order", told["ok"] and "runs_ended" in told and server.health() is None, told)
    time.sleep(5)
    say("a stopped one does not", server.health() is None)
finally:
    watch.end()
    api.server_stop()
print(json.dumps({"failed": bad}))
sys.exit(bool(bad))
