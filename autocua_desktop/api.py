"""What the page can ask for. Each public method is window.pywebview.api.<name>(...), answers {"ok": True, ...} or
{"ok": False, "error": ...}, and runs on a thread of its own. No port is open for it: only this window's page reaches it."""

from __future__ import annotations

import base64
import functools
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import time
import webbrowser
from contextlib import closing
from pathlib import Path
from typing import Any

import psutil

from autocua_mcp import tokens
from autocua_mcp.providers import PROVIDER_ENV_VARS

from . import __version__, autostart, connect, tunnel as tunnels
from .home import KEYS, Home
from .server import Server, Trouble
from .tunnel import Tunnel
from .watch import Watch

logger = logging.getLogger("autocua_desktop")
_LINKS = {**tunnels.PAGES, "ngrok-token": "https://dashboard.ngrok.com/get-started/your-authtoken", "ngrok-domains": "https://dashboard.ngrok.com/domains"}
_JOB = re.compile(r"^[A-Za-z0-9_-]{4,64}$")


def _tail(path: Path, most: int = 80_000) -> str:
    try:
        with open(path, "rb") as file:
            file.seek(0, 2)
            size = file.tell()
            file.seek(max(0, size - most))
            text = file.read().decode("utf-8", "replace")
    except OSError:
        return ""
    return text if size <= most else text.split("\n", 1)[-1]


def _text(data: bytes | None) -> str | None:
    return base64.b64encode(data).decode("ascii") if data else None


class _Answers(type):
    """Every public method gives an answer the page can show, whatever happens in it."""

    def __new__(mcs, name, bases, space):
        for key, value in list(space.items()):
            if not key.startswith("_") and callable(value):
                space[key] = mcs.safe(value)
        return super().__new__(mcs, name, bases, space)

    @staticmethod
    def safe(method):
        @functools.wraps(method)
        def run(self, *args):
            try:
                return {"ok": True, **(method(self, *args) or {})}
            except (Trouble, ValueError) as e:
                return {"ok": False, "error": str(e)}
            except Exception as e:
                logger.exception("%s", method.__name__)
                return {"ok": False, "error": f"{type(e).__name__}: {e}"}
        return run


class Api(metaclass=_Answers):
    def __init__(self, home: Home, server: Server, tunnel: Tunnel, watch: Watch, app: Any = None):
        # With an underscore: pywebview offers the page everything else.
        self._home, self._server, self._tunnel, self._watch, self._app = home, server, tunnel, watch, app
        self._tools: list[dict[str, Any]] | None = None

    # ---- what is so

    def state(self) -> dict[str, Any]:
        return {"version": __version__, "open": self._home.asked_for(), **self._watch.now}

    def checks(self) -> dict[str, Any]:
        """Whether all that is needed is there."""
        import importlib.util

        found: list[dict[str, Any]] = []

        def say(name: str, good: bool | None, told: str) -> None:
            found.append({"name": name, "good": good, "told": told})

        package = importlib.util.find_spec("AutoCua")
        folder = Path(package.origin).parent if package and package.origin else None
        say("AutoCua package", folder is not None, str(folder or "Not installed for this Python"))
        native = folder and next((p for p in folder.glob("agent_native*.pyd")), None)
        say("Compiled module", bool(native), native.name if native else "Missing: agents and the Agent Screen need it")
        say("Settings file", self._home.env_file.is_file(), str(self._home.env_file))
        token = self._home.env().get(tokens.MAIN_NAME, "")
        say("Main token", len(token) >= 32, "Strong" if len(token) >= 32 else "Too short: make a new one" if token else "None yet: made at the first start")
        try:
            from AutoCua.utils.chrome import find_chrome
            chrome = find_chrome()
        except Exception:
            chrome = None
        say("Chrome", True if chrome else None, str(chrome or "Not found: the browser tools need it"))
        for name in ("ngrok", "cloudflared"):
            say(name, True if shutil.which(name) else None, shutil.which(name) or "Not installed (only needed for its tunnel)")
        used = shutil.disk_usage(self._home.folder)
        say("Disk space", used.free > 2e9, f"{used.free / 1e9:.0f} GB free")
        keys = [name for name in KEYS if KEYS[name] and self._home.env().get(name)]
        say("Model provider", True if keys else None, ", ".join(KEYS[k] for k in keys) or "No key: tools work, agents' own runs do not")
        return {"checks": found}

    # ---- the server

    def server_start(self) -> dict[str, Any]:
        self._watch.server_keeper.__init__()
        try:
            self._server.start()
            self._watch.server_keeper.wanted = True
            if self._home.settings["tunnel_with_server"]:
                try:
                    self._start_tunnel()
                except Trouble as e:
                    return {"note": f"The server runs, but the tunnel does not: {e}"}
        finally:
            self._watch.look()
        return {}

    def server_stop(self) -> dict[str, Any]:
        self._watch.server_keeper.wanted = False
        try:
            return self._server.stop()
        finally:
            self._watch.look()

    def server_restart(self) -> dict[str, Any]:
        with self._server.lock:             # the watch must not start it in between
            self._watch.server_keeper.wanted = False
            self._server.stop()
            self._server.start()
            self._watch.server_keeper.wanted = True
        self._watch.look()
        return {}

    def set_server(self, name: str, value: str) -> dict[str, Any]:
        if name == "AUTOCUA_MCP_PORT" and str(value) != str(self._server.port) and self._server.look()["state"] in ("on", "starting", "busy"):
            raise Trouble("Stop the server first: it is found by its port.")
        self._home.set_server(name, value)
        self._watch.look()
        return {}

    def tools(self, again: bool = False) -> dict[str, Any]:
        if again or self._tools is None:
            self._tools = [{"name": t["name"], "about": " ".join((t.get("description") or "").split()),
                            "takes": list((t.get("inputSchema") or {}).get("properties") or {})} for t in self._server.tools()]
        return {"tools": self._tools}

    def test(self, public: bool = False) -> dict[str, Any]:
        """Ask for the tools as a client does, by the local or the public address."""
        base = None
        if public:
            base = self._tunnel.look().get("url")
            if not base:
                raise Trouble("The tunnel is not on.")
        began = time.perf_counter()
        count = len(self._server.tools(base))
        return {"tools": count, "ms": round((time.perf_counter() - began) * 1000)}

    # ---- the tunnel

    def _start_tunnel(self) -> None:
        self._watch.tunnel_keeper.__init__()
        self._tunnel.start()
        self._watch.tunnel_keeper.wanted = True

    def tunnel_start(self) -> dict[str, Any]:
        if self._server.health() is None:
            raise Trouble("Start the server first: the tunnel would lead nowhere.")
        try:
            self._start_tunnel()
        finally:
            self._watch.look()
        return {}

    def tunnel_stop(self) -> dict[str, Any]:
        self._watch.tunnel_keeper.wanted = False
        try:
            self._tunnel.stop()
        finally:
            self._watch.look()
        return {}

    def tunnel_programs(self) -> dict[str, Any]:
        return {"found": {name: bool(shutil.which(name)) for name in tunnels.PAGES}}

    def authtoken(self, token: str) -> dict[str, Any]:
        self._tunnel.set_authtoken(token)
        return {}

    # ---- tokens and clients

    def token_list(self) -> dict[str, Any]:
        main = self._home.env().get(tokens.MAIN_NAME, "")
        found = tokens.listed(self._home.data)
        found[0].update(name="Main token", hint=main[-4:] if len(main) > 8 else "")
        return {"tokens": found}

    def token_create(self, name: str, days: float | None = None) -> dict[str, Any]:
        token, row = tokens.create(self._home.data, str(name), float(days) if days else None)
        return {"token": token, "row": row}

    def token_revoke(self, token_id: str) -> dict[str, Any]:
        if not tokens.revoke(self._home.data, token_id):
            raise Trouble("That token is gone already.")
        return {}

    def main_show(self) -> dict[str, Any]:
        return {"token": self._home.env().get(tokens.MAIN_NAME, "")}

    def main_new(self) -> dict[str, Any]:
        """A new main token. The old one ends at once, or with the next start of a server that cannot follow .env."""
        self._home.set_env({tokens.MAIN_NAME: secrets.token_urlsafe(32)})
        running = self._watch.look()
        return {"restart": running["server"]["state"] == "on" and running["control"] is None}

    def copy(self, text: str) -> dict[str, Any]:
        import pyperclip

        pyperclip.copy(str(text))
        return {}

    def _address(self, public: bool) -> str:
        if public:
            url = self._watch.now.get("public") or (f"https://{self._home.settings['domain']}/mcp" if self._home.settings["domain"] else None)
            if not url:
                raise Trouble("There is no public address: start the tunnel first.")
            return url
        return self._server.url + "/mcp"

    def snippets(self, public: bool = False) -> dict[str, Any]:
        return {"snippets": connect.snippets(self._address(public))}

    def copy_snippet(self, client: str, public: bool = False, token: str | None = None) -> dict[str, Any]:
        token = token or self._home.env().get(tokens.MAIN_NAME, "")
        return self.copy.__wrapped__(self, connect.snippets(self._address(public), token)[client]["text"])

    # ---- the Agent Screen and what agents run

    def screen_start(self) -> dict[str, Any]:
        """Start the server's own."""
        try:
            self._server.control("agent_screen", {"action": "start"}, timeout=40)
        finally:
            self._watch.look()
        return {}

    def screen_close(self, pid: int) -> dict[str, Any]:
        self._watch.screens.give()
        try:
            if pid == (self._watch.now.get("control") or {}).get("pid"):    # the server has more to clear away with it
                self._server.control("agent_screen", {"action": "stop"}, timeout=40)
            else:
                self._watch.screens.close(pid)
        finally:
            self._watch.look()
        return {}

    def screen_small(self, pid: int, edge: int = 480) -> dict[str, Any]:
        return {"jpeg": _text(self._watch.screens.small(pid, int(edge))) if self._watch.visible else None}

    def screen_film(self, pid: int, edge: int, seen: int = 0) -> dict[str, Any]:
        """The next picture once it shows something else than number `seen`."""
        if not self._watch.visible:         # the window is hidden: nobody looks
            return {"seen": seen, "jpeg": None, "hidden": True}
        seen, data = self._watch.screens.film(pid, int(edge), int(seen))
        return {"seen": seen, "jpeg": _text(data)}

    def screen_take(self, pid: int) -> dict[str, Any]:
        try:
            self._watch.screens.take(pid)
        finally:
            self._watch.look()
        return {}

    def screen_give(self) -> dict[str, Any]:
        self._watch.screens.give()
        self._watch.look()
        return {}

    def screen_whole(self, pid: int) -> dict[str, Any]:
        try:
            self._watch.screens.whole(pid)
        finally:
            self._watch.look()
        return {}

    def screen_act(self, pid: int, events: list[dict[str, Any]]) -> dict[str, Any]:
        """What the user did with the mouse and keyboard over the picture, in its order."""
        return {"failed": self._watch.screens.act(pid, events)}

    def runs(self) -> dict[str, Any]:
        """This server's runs and commands, then runs of earlier ones from what they left on the disk."""
        control = self._watch.now.get("control") or {}
        found = [{**run, "kind": "agent", "began": time.time() - run["elapsed_seconds"]} for run in control.get("runs", [])]
        found += [{"job_id": job["job_id"], "kind": "shell", "task": job.get("name") or job["command"], "status": job["status"],
                   "elapsed_seconds": job["seconds"]} for job in control.get("shell_jobs", [])]
        known = {run["job_id"] for run in found}
        folders = sorted((self._home.data / "mcp_jobs").glob("*/config.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:60]
        for path in folders:
            if path.parent.name in known:
                continue
            try:
                told = json.loads(path.read_text(encoding="utf-8"))["kwargs"]
                result = path.parent / "result.json"
                said = json.loads(result.read_text(encoding="utf-8", errors="replace")) if result.is_file() else {}
            except (OSError, ValueError, KeyError):
                continue
            began = path.stat().st_mtime
            found.append({"job_id": path.parent.name, "kind": "agent", "task": str(told.get("task", ""))[:300], "mode": told.get("mode"),
                          "provider": told.get("provider"), "model": told.get("model"), "status": str(said.get("status") or "ended") if isinstance(said, dict) else "ended",
                          "began": began, "elapsed_seconds": round(result.stat().st_mtime - began, 1) if said else None})
        return {"runs": found}

    def run_log(self, job_id: str, kind: str = "agent") -> dict[str, Any]:
        if not _JOB.match(str(job_id)):
            raise ValueError("That is not a run.")
        if kind == "shell":
            job = next((j for j in (self._watch.now.get("control") or {}).get("shell_jobs", []) if j["job_id"] == job_id), None)
            return {"text": _tail(Path(job["output_file"])) if job else ""}
        return {"text": _tail(self._home.data / "mcp_jobs" / job_id / "run.log")}

    def run_stop(self, job_id: str, kind: str = "agent") -> dict[str, Any]:
        self._server.control("stop_work", {"job_id": job_id, "kind": kind}, timeout=15)
        self._watch.look()
        return {}

    # ---- rules, the stop and the action log

    def stop_all(self) -> dict[str, Any]:
        from AutoCua.windows.safety import guardian

        try:
            return {"ended": len(guardian.stop_all("AutoCua Control"))}
        finally:
            self._watch.look()

    def resume(self) -> dict[str, Any]:
        from AutoCua.windows.safety import state

        state.resume()
        self._watch.look()
        return {}

    def rules(self) -> dict[str, Any]:
        from AutoCua.windows.safety import rules

        rules.write_default()
        try:
            return {"rules": rules.load(), "names": rules.TOOLS}
        except rules.BadRules as e:
            return {"bad": str(e)}

    def rule_set(self, kind: str, name: str, answer: str | None) -> dict[str, Any]:
        """`kind`: default, uac, tools or apps. A program's rule without an answer goes."""
        from AutoCua.windows.safety import rules, state

        try:
            rules.load()                    # never write over a file with a mistake in it
        except rules.BadRules as e:
            raise Trouble(f"The rules file has a mistake in it. Mend it first: {e}") from e
        told = state.read_json(rules.path()) or json.loads(json.dumps(rules.DEFAULT))
        if kind in ("default", "uac"):
            if answer not in (rules.ANSWERS if kind == "default" else ("allow", "block")):
                raise ValueError("That is not an answer.")
            told[kind] = answer
        elif kind in ("tools", "apps"):
            name = str(name).strip()
            if (kind == "tools" and name not in rules.TOOLS) or not name:
                raise ValueError("Name a program." if kind == "apps" else "There is no such kind of tool.")
            if kind == "apps" and not name.lower().endswith((".exe", ".com")):
                raise ValueError("Name a program by its file, like notepad.exe.")
            group = {k: v for k, v in (told.get(kind) or {}).items() if kind == "tools" or rules._key(k) != rules._key(name)}
            if answer is not None:
                if answer not in rules.ANSWERS:
                    raise ValueError("That is not an answer.")
                group[name] = answer
            told[kind] = group
        else:
            raise ValueError("There is no such rule.")
        state.write_json(rules.path(), told)
        return self.rules.__wrapped__(self)

    def programs(self) -> dict[str, Any]:
        """The names of the programs that run now, to choose from."""
        found = {(p.info["name"] or "") for p in psutil.process_iter(["name"])}
        return {"programs": sorted((n for n in found if n.lower().endswith(".exe")), key=str.lower)}

    def pick_program(self) -> dict[str, Any]:
        return {"path": self._app.choose_program() if self._app else None}

    def activity(self, tool: str = "", app: str = "", status: str = "", minutes: float | None = None) -> dict[str, Any]:
        from AutoCua.windows.safety import log

        return {"actions": log.read(tool or None, app or None, status or None, minutes or None, 300)}

    def hours(self) -> dict[str, Any]:
        """Calls in each of the last 24 hours, the oldest first, and what they add up to."""
        path = self._home.data / "safety" / "actions.db"
        now = time.time()
        first = (int(now // 3600) - 23) * 3600
        found = [{"at": first + n * 3600, "calls": 0, "failed": 0, "refused": 0} for n in range(24)]
        callers: list[dict[str, Any]] = []
        if path.exists():
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
                for hour, calls, failed, refused in db.execute(
                        "SELECT CAST((at - ?) / 3600 AS INTEGER), COUNT(*), SUM(status = 'error'), SUM(status = 'refused') FROM actions "
                        "WHERE at >= ? GROUP BY 1", (first, first)):
                    if 0 <= hour < 24:
                        found[hour].update(calls=calls, failed=failed or 0, refused=refused or 0)
                callers = [{"name": name or "Unnamed", "calls": calls, "at": at} for name, calls, at in db.execute(
                    "SELECT caller, COUNT(*), MAX(at) FROM actions WHERE at >= ? AND source = 'mcp' GROUP BY caller ORDER BY 3 DESC LIMIT 6", (first,))]
        return {"hours": found, "callers": callers}

    # ---- voice

    def voice_start(self) -> dict[str, Any]:
        try:
            self._watch.voice.start()
        finally:
            self._watch.look()
        return {}

    def voice_stop(self) -> dict[str, Any]:
        try:
            self._watch.voice.stop()
        finally:
            self._watch.look()
        return {}

    def voice_set(self, name: str, value: Any) -> dict[str, Any]:
        """`taken`: another program has the new shortcut, too."""
        try:
            self._watch.voice.set(**{str(name): value})
        finally:
            self._watch.look()
        return {"taken": name in ("shortcut", "dictate_shortcut") and self._watch.voice.taken(name)}

    def voice_model(self, provider: str, model: str) -> dict[str, Any]:
        """Both at once: a model belongs to its provider."""
        if provider not in PROVIDER_ENV_VARS:
            raise ValueError("There is no such provider.")
        try:
            self._watch.voice.set(provider=provider, model=model)
        finally:
            self._watch.look()
        return {}

    def voice_mics(self) -> dict[str, Any]:
        return {"mics": self._watch.voice.ask("mics")}

    def voice_level(self) -> dict[str, Any]:
        return self._watch.voice.ask("level")

    def voice_models(self) -> dict[str, Any]:
        return {"models": self._watch.voice.models()}

    def voice_install(self) -> dict[str, Any]:
        self._watch.voice.install()
        self._watch.look()
        return {}

    def voice_texts(self) -> dict[str, Any]:
        return {"texts": self._watch.voice.texts()}

    def voice_forget_texts(self) -> dict[str, Any]:
        self._watch.voice.forget_texts()
        return {}

    def voice_languages(self) -> dict[str, Any]:
        self._watch.voice.install_languages()
        self._watch.look()
        return {}

    def voice_enroll(self) -> dict[str, Any]:
        self._watch.voice.enroll()
        self._watch.look()
        return {}

    def voice_work(self) -> dict[str, Any]:
        """How the installation or enrollment goes."""
        return {"work": dict(self._watch.voice.work or {})}

    def voice_cancel(self) -> dict[str, Any]:
        self._watch.voice.cancel()
        self._watch.look()
        return {}

    def voice_forget(self) -> dict[str, Any]:
        self._watch.voice.forget()
        self._watch.look()
        return {}

    # ---- keys

    def keys(self) -> dict[str, Any]:
        env = self._home.env()
        plain = {"OLLAMA_HOST", "AWS_BEDROCK_REGION", "VERTEX_PROJECT_ID", "VERTEX_LOCATION", "IOS_BUNDLE_ID_PREFIX"}
        return {"keys": [{"name": name, "provider": provider, "set": bool(env.get(name)), "secret": name not in plain,
                          "shown": env.get(name, "") if name in plain else env.get(name, "")[-4:] if len(env.get(name, "")) > 12 else ""}
                         for name, provider in KEYS.items()]}

    def key_set(self, name: str, value: str) -> dict[str, Any]:
        self._home.set_key(name, str(value))
        self._watch.look()
        return {}

    # ---- the app itself

    def set(self, name: str, value: Any) -> dict[str, Any]:
        self._home.set(name, value)
        if name == "theme" and self._app:
            self._app.paint()
        self._watch.look()
        return {}

    def startup(self) -> dict[str, Any]:
        return {"autostart": autostart.state()}

    def set_autostart(self, on: bool) -> dict[str, Any]:
        autostart.set_on(bool(on))
        return {"autostart": autostart.state()}

    def shortcut(self, where: str) -> dict[str, Any]:
        autostart.shortcut(where)
        return {}

    def log(self, which: str = "server") -> dict[str, Any]:
        path = {"server": self._home.server_log, "tunnel": self._home.tunnel_log, "voice": self._watch.voice.log, "app": self._home.app_log}[which]
        return {"text": _tail(path), "path": str(path)}

    def open(self, what: str) -> dict[str, Any]:
        """A folder or page of the app's own list: the page cannot name others."""
        places = {"home": self._home.folder, "data": self._home.data, "logs": self._home.own, "safety": self._home.data / "safety"}
        if what in places:
            places[what].mkdir(parents=True, exist_ok=True)
            os.startfile(places[what])
        elif what == "rules":
            import subprocess

            subprocess.Popen(["notepad.exe", str(self._home.data / "safety" / "rules.json")])
        elif what in _LINKS:
            webbrowser.open(_LINKS[what])
        else:
            raise ValueError("That is not on the list.")
        return {}

    def quit(self) -> dict[str, Any]:
        if self._app:
            self._app.quit()
        return {}
