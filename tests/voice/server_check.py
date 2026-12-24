"""The voice's side against a real server: runs started, asked about and ended, and the stop. Agents are stubs: no model is asked.

    server_check.py --home DIR --python PYTHON      DIR: a folder of its own with AutoCua (its agent_launcher is replaced), autocua_mcp
                                                    and a .env with AUTOCUA_MCP_PORT of a free port. Never the live one's.
"""
import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--home", required=True, type=Path)
parser.add_argument("--python", required=True, help="one that has the server's packages")
given = parser.parse_args()
home = given.home.resolve()
if "AUTOCUA_MCP_PORT=8765" in (home / ".env").read_text() or not (home / "AutoCua").is_dir() or (home / "start_mcp.ps1").exists():
    sys.exit("Give it a folder of its own, not the live server's.")
sys.path[:0] = [str(Path(__file__).resolve().parents[2])]
from autocua_voice.server import Server, Trouble

(home / "AutoCua/agent_launcher.py").write_text('''import time
def run_agent(task, **_):
    if task.startswith("sleep"):
        time.sleep(60)
    return {"status": "success", "message": "did: " + task}
''')
server = Server(home)
bad = 0


def say(name, good, why=""):
    global bad
    bad += not good
    print("PASS" if good else "FAIL", name, "" if good else str(why)[:400], flush=True)


def trouble(do, *args, **more):
    try:
        return f"no trouble: {do(*args, **more)}"
    except Trouble as e:
        return str(e)


def until(check, most=20):
    end = time.monotonic() + most
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.1)
    return False


say("no server", "Start it" in (t := trouble(server.runs)), t)
server._state.resume()
env = {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY")}
env.update(PYTHONPATH=str(home), AUTOCUA_MCP_HOME=str(home), PYTHONUTF8="1", OPENAI_API_KEY="stub")
port = next(line.split("=")[1] for line in (home / ".env").read_text().split() if line.startswith("AUTOCUA_MCP_PORT="))
process = subprocess.Popen([given.python, "-m", "autocua_mcp.server", "--transport", "streamable-http", "--port", port], cwd=home, env=env,
                           stdout=open(home / "server.log", "w"), stderr=subprocess.STDOUT, creationflags=0x08000000)
try:
    say("server is up", until(lambda: "no trouble" in trouble(server.runs), 40), trouble(server.runs))
    say("no runs yet", server.runs() == [])
    say("a missing key is told", "ANTHROPIC_API_KEY" in (t := trouble(server.start, "x")), t)
    say("a wrong mode is told", "mode is one of" in (t := trouble(server.start, "x", mode="mobile use, ios")), t)
    say("an empty task is told", "characters" in (t := trouble(server.start, " ")), t)
    job = server.start("quick", provider="openai", model="m")
    say("a run ends", until(lambda: server.run(job)["status"] != "running") and server.run(job)["message"] == "did: quick", server.run(job))
    job = server.start("sleep", provider="openai", model="m")
    say("one at a time", "at work already" in (t := trouble(server.start, "y", provider="openai")), t)
    server.end(job)
    say("a run is cancelled", until(lambda: server.run(job)["status"] == "stopped"), server.run(job))
    job = server.start("sleep", provider="openai", model="m")
    time.sleep(1)
    began = time.perf_counter()
    ended = server.stop_all()
    say(f"stop ends it ({time.perf_counter() - began:.2f} s)", ended >= 1 and server.stopped() and until(lambda: server.run(job)["status"] == "stopped"), server.run(job))
    say("nothing starts while stopped", "stopped" in (t := trouble(server.start, "y", provider="openai")), t)
    say("the server still answers", process.poll() is None and len(server.runs()) == 3)
    say("another job's number", "not one of" in (t := trouble(server.run, "zzz")), t)
finally:
    server._state.resume()
    try:
        server._ask("shutdown", {})
        process.wait(10)
    except Exception:
        process.kill()
print("all good" if not bad else f"{bad} failed")
sys.exit(bool(bad))
