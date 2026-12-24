"""AutoCua Voice (autocua_voice): installed, started, set up and ended. It runs in an environment and a process of its own."""

from __future__ import annotations

import ctypes
import importlib.util
import json
import logging
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

import psutil

from autocua_mcp.providers import PROVIDER_ENV_VARS

from .home import Home
from .server import HIDDEN, Trouble, spawn

try:
    from autocua_voice import config, history, mapping, setup, wording
except ImportError:                         # an installation without it
    config = history = mapping = setup = wording = None                   # type: ignore[assignment]

logger = logging.getLogger("autocua_desktop")
_NEEDS = ("tinyasr.dll", "asr.tzf", "vad.onnx", "speaker.onnx")
_LANGUAGES = ("asr-bn.tzf", "lid.bin")       # an installation from before these goes on without them, in English
_NO_WINDOW = 0x08000000


class Voice:
    def __init__(self, home: Home):
        self.home, self.folder = home, home.data / "voice"
        self.log = home.own / "voice.log"
        self.lock = threading.RLock()       # one start, stop or change at a time
        self.work: dict[str, Any] | None = None     # the installation or the enrollment that goes on, or went on last
        self._child: subprocess.Popen[Any] | None = None    # its process
        self._profile: tuple[float, dict[str, Any] | None] = (0.0, None)

    # ---- what is so

    @property
    def python(self) -> Path:
        return setup.python(self.folder)

    def look(self) -> dict[str, Any]:
        if config is None:
            return {"state": "missing"}
        settings, running = config.load(self.folder), self._running()
        installed = self.python.is_file() and all((self.folder / name).is_file() for name in _NEEDS)
        key = PROVIDER_ENV_VARS.get(settings["provider"], "")
        return {"state": "on" if running else "off", "installed": installed, "languages": all((self.folder / name).is_file() for name in _LANGUAGES),
                "usual": {"dictate_words": mapping.DICTATION, "dictate_signs": wording.SIGNS, "dictate_programs": mapping.PROGRAMS}, "running": running and {k: running.get(k) for k in ("mic", "shortcut", "taken", "dictate_taken", "wake")},
                "enrolled": self._enrolled(), "settings": settings, "key": settings["provider"] == "ollama" or bool(self.home.env().get(key) or os.environ.get(key)),
                "tools": {name: bool(shutil.which(name)) for name in ("git", "cargo")} if not installed else {}, "work": dict(self.work) if self.work else None}

    def _running(self) -> dict[str, Any] | None:
        try:
            told = json.loads((self.folder / config.RUNNING).read_text(encoding="utf-8"))
            if abs(psutil.Process(told["pid"]).create_time() - told["created"]) < 0.01:
                return told
        except (OSError, ValueError, KeyError, TypeError, psutil.Error):
            pass
        return None

    def _enrolled(self) -> dict[str, Any] | None:
        path = self.folder / config.PROFILE
        try:
            at = path.stat().st_mtime
            if at != self._profile[0]:
                told = json.loads(path.read_text(encoding="utf-8"))
                self._profile = (at, {"mic": str(told["mic"]), "made": str(told["made"])})
            return self._profile[1]
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError):
            return {"mic": "", "made": "", "bad": True}

    # ---- its process

    def _command(self, *given: str, python: Path | None = None) -> dict[str, Any]:
        """What Popen needs to run `python -m autocua_voice`."""
        package = importlib.util.find_spec("AutoCua")
        env = {**os.environ, "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1", "PYTHONPATH": str(Path(config.__file__).resolve().parents[1])}
        env.pop("PYTHONHOME", None)
        if package and package.origin:
            env["AUTOCUA_VOICE_PATH"] = str(Path(package.origin).resolve().parents[1])
        return {"args": [str(python or self.python), "-m", "autocua_voice", *given], "env": env, "cwd": str(self.folder)}

    def _ready(self) -> None:
        if config is None:
            raise Trouble("AutoCua Voice is not part of this installation.")
        if not self.look()["installed"]:
            raise Trouble("Install Voice first.")

    def _idle(self) -> None:
        if self.work and self.work["state"] == "going":
            raise Trouble("Wait until " + ("the installation is over." if self.work["kind"] != "enroll" else "your voice is enrolled."))

    def start(self) -> None:
        with self.lock:
            self._ready()
            self._idle()
            if self._running():
                return
            before = self.log.stat().st_size if self.log.exists() else 0
            how = self._command("run")
            process = spawn(how["args"], self.log, env=how["env"], cwd=how["cwd"])
            end = time.monotonic() + 20
            while time.monotonic() < end:
                if self._running():
                    return
                if process.poll() is not None:
                    raise Trouble(self._last_line(before) or "Voice ended at once. See the log.")
                time.sleep(0.1)
            process.kill()
            raise Trouble("Voice did not start within 20 seconds. See the log.")

    def _last_line(self, after: int) -> str:
        try:
            with open(self.log, "rb") as file:
                file.seek(after if after <= self.log.stat().st_size else 0)
                lines = file.read().decode("utf-8", "replace").strip().splitlines()
            return lines[-1][:300] if lines else ""
        except OSError:
            return ""

    def stop(self) -> None:
        with self.lock:
            running = self._running() if config else None
            if not running:
                return
            process = psutil.Process(running["pid"])
            kernel32 = ctypes.WinDLL("kernel32")
            kernel32.OpenEventW.restype = ctypes.c_void_p
            event = kernel32.OpenEventW(2, False, config.QUIT)
            if event:
                kernel32.SetEvent(ctypes.c_void_p(event))
                kernel32.CloseHandle(ctypes.c_void_p(event))
            try:
                process.wait(6)
            except psutil.TimeoutExpired:
                process.kill()
            (self.folder / config.RUNNING).unlink(missing_ok=True)

    def set(self, **new: Any) -> None:
        """A change counts at once: one that runs is started again."""
        if config is None:
            raise Trouble("AutoCua Voice is not part of this installation.")
        with self.lock:
            self._idle()
            before = config.load(self.folder)
            if new.get("history") == "off":
                history.clear(self.folder)
            if config.save(self.folder, **new) != before and self._running():
                self.stop()
                self.start()

    def taken(self, which: str = "shortcut") -> bool:
        """Whether another program has the shortcut, too. `which`: its setting."""
        from autocua_voice.hotkey import Shortcut

        keys = config.load(self.folder)[which]
        return bool(keys) and Shortcut(keys).taken()

    # ---- the microphones

    def ask(self, what: str) -> Any:
        """mics or level: the answer of a process of its own, for the sound package is not in this one."""
        self._ready()
        how = self._command(what, "--json")
        try:
            done = subprocess.run(**how, capture_output=True, timeout=30, creationflags=_NO_WINDOW)
        except subprocess.TimeoutExpired:
            raise Trouble("The microphone does not answer.") from None
        if done.returncode:
            raise Trouble(done.stderr.decode("utf-8", "replace").strip()[-300:] or "The microphone could not be asked.")
        return json.loads(done.stdout)

    # ---- what takes longer

    def install(self) -> None:
        if config is None:
            raise Trouble("AutoCua Voice is not part of this installation.")
        missing = [name for name in ("git", "cargo") if not shutil.which(name)]
        if missing:
            raise Trouble(f"Not found: {' and '.join('Rust (cargo)' if name == 'cargo' else 'Git' for name in missing)}. Install it, then start this app again.")
        self.folder.mkdir(parents=True, exist_ok=True)
        self._go("install", self._command("setup", "--packages", python=Path(self.home.python)), lambda line: {"step": line})

    def install_languages(self) -> None:
        """Bengali and the language detection, for an installation without them."""
        self._ready()
        if not shutil.which("git"):
            raise Trouble("Not found: Git. Install it, then start this app again.")
        self._go("languages", self._command("setup", "--models"), lambda line: {"step": line})

    def enroll(self) -> None:
        self._ready()

        def read(line: str) -> dict[str, Any]:
            try:
                told = json.loads(line)
            except ValueError:
                return {}
            return {key: told.get(key) for key in ("number", "of", "sentence")} if told["what"] == "read" else {"last": told["what"], "heard": told.get("heard")}
        self._go("enroll", self._command("enroll", "--json"), read)

    def _go(self, kind: str, how: dict[str, Any], read: Callable[[str], dict[str, Any]]) -> None:
        """Run it, and put what it says into `work`. A voice that runs has the microphone and the files: it is ended for that time."""
        with self.lock:
            self._idle()
            again = bool(self._running())
            self.stop()
            work: dict[str, Any] = {"kind": kind, "state": "going"}
            try:
                child = subprocess.Popen(**how, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=HIDDEN)
            except OSError as e:
                raise Trouble(f"It could not be started: {e}") from e
            self.work, self._child = work, child

        def follow() -> None:
            wrong: list[str] = []
            listen = threading.Thread(target=lambda: wrong.append(child.stderr.read().decode("utf-8", "replace")), daemon=True)
            listen.start()
            for line in child.stdout:
                if said := line.decode("utf-8", "replace").strip():
                    work.update(read(said))
            code = child.wait()
            listen.join(2)
            told = "".join(wrong).strip()
            if code and work["state"] == "going":
                logger.error("voice %s: %s", kind, told[-2000:])
                work["error"] = told[-600:] or "It ended without a word."
            if work["state"] == "going":
                work["state"] = "failed" if code else "done"
            if again:
                try:
                    self.start()
                except Trouble as e:
                    logger.error("voice did not start again: %s", e)
        threading.Thread(target=follow, name=f"voice {kind}", daemon=True).start()

    def cancel(self) -> None:
        """End what goes on. An installation can be started again from where it was."""
        child, work = self._child, self.work
        if child and work and work["state"] == "going":
            work["state"] = "cancelled"
            try:
                below = psutil.Process(child.pid).children(recursive=True)
            except psutil.Error:
                below = []
            for one in [child, *below]:
                try:
                    one.kill()
                except (psutil.Error, OSError):
                    pass

    def forget(self) -> None:
        with self.lock:
            self._idle()
            again = bool(self._running())
            self.stop()
            (self.folder / config.PROFILE).unlink(missing_ok=True)
            if again:
                self.start()

    def texts(self) -> list[dict[str, Any]]:
        """What was dictated lately, the newest first."""
        return history.read(self.folder, config.load(self.folder)["history"])[::-1] if config else []

    def forget_texts(self) -> None:
        if config:
            history.clear(self.folder)

    def models(self) -> dict[str, list[str]]:
        """The models AutoCua knows, by provider."""
        package = importlib.util.find_spec("AutoCua")
        try:
            told = json.loads((Path(package.origin).parent / "llm_provider" / "thinking.json").read_text(encoding="utf-8"))
            known = {name: sorted(found) for name, found in told.items() if isinstance(found, dict)}
        except (OSError, ValueError, AttributeError, TypeError):
            known = {}
        return {name: known.get(name, []) for name in PROVIDER_ENV_VARS}
