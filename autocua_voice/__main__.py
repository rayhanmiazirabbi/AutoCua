"""python -m autocua_voice [run | setup | enroll | forget | mics | level | file WAV]"""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
import os
import signal
import sys
import threading
import time
import wave
from pathlib import Path
from typing import Any

from . import config
from .mapping import REWRITES
from .setup import data_folder, packages, setup


def _say(line: str) -> None:
    """For someone at a console. What was said must not end in a log file."""
    if sys.stdout is not None and sys.stdout.isatty():
        print(line, flush=True)


def _alone() -> None:
    """RuntimeError when another one runs: two would both take the shortcut and the microphone."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW(None, False, "Local\\AutoCuaVoice")
    if ctypes.get_last_error() == 183:
        raise RuntimeError("AutoCua Voice runs already. End it first.")


def _when_told_to_quit(do) -> None:
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.CreateEventW.restype = ctypes.c_void_p
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    event = kernel32.CreateEventW(None, False, False, config.QUIT)
    kernel32.ResetEvent(ctypes.c_void_p(event))         # one that was meant for the last one
    threading.Thread(target=lambda: kernel32.WaitForSingleObject(event, 0xFFFFFFFF) == 0 and do(), name="quit", daemon=True).start()


def _run(given: argparse.Namespace) -> int:
    from .aloud import Aloud
    from .apps import Apps
    from .commands import Commands, is_stop
    from .dictation import Dictation
    from .history import History
    from .hotkey import Hotkey, Keys, Shortcut
    from .keyboard import Keyboard
    from .listener import Listener
    from .mic import Mic, choose
    from .overlay import Overlay
    from .recognizer import Languages
    from .server import Server
    from .sounds import Sounds
    from .speaker import NoProfile, Profile, Speaker
    from .wording import Wording

    shortcut, dictate = Shortcut(given.shortcut), Shortcut(given.dictate_shortcut) if given.dictate_shortcut else None
    if dictate and dictate.name == shortcut.name:
        raise RuntimeError(f"{shortcut.name} cannot be both shortcuts.")
    wake = config.checked("wake_word", given.wake_word) if given.wake else ""
    _alone()
    check, folder = None, data_folder()
    try:
        mic = choose(given.mic)[1]
    except RuntimeError as e:           # it can be plugged in later: each turn looks for it again
        mic = given.mic
        _say(str(e))
    try:
        profile = Profile.load(folder)
        speaker = Speaker(folder)
        check = lambda speech: profile.check(speaker, speech, config.STRICT[given.strictness])
        if profile.mic != mic:
            _say(f"Your voice was enrolled with {profile.mic}. If it is not recognized with {mic}, enroll again.")
    except NoProfile as e:
        _say(f"{e}\nUntil then any voice counts.")
    recognizer = Languages(folder, given.language, names=", ".join(one["write"] for one in given.dictate_names))
    if recognizer.note:
        _say(recognizer.note)
    overlay, aloud, wording, server = Overlay(given.glow), Aloud(), Wording(given.dictate_names, given.dictate_signs), Server(given.home)

    def show(what: Any) -> None:
        if what.state == "opening" or what.state == "listening" and not what.note:
            aloud.hush()                    # the user speaks now
        overlay.show(what)

    def heard(text: str, how: str) -> None:
        score = f", {listener.verdict.score:.2f}, worst part {listener.verdict.worst:.2f}" if listener.verdict else ""
        _say(f"{text}    [{how}{score}, {listener.delay * 1000:.0f} ms]")
        commands.take(text, how)
    # From here on AutoCua's data folder is that of the server.
    keys = Keys(lambda what, at: listener.key(what, at), lambda: listener.listening, programs=given.accept_programs, shortcut=shortcut,
                asking=lambda: listener.asking, dictate=dictate)
    keyboard = Keyboard(keys)
    commands = Commands(server, Apps(), show, lambda: listener.listening, say=_say, always_ask=given.ask_first == "always",
                        aloud=aloud.say if given.aloud else lambda text: None, own=given.commands, keyboard=keyboard,
                        dictate=lambda: listener.start_dictation(), provider=given.provider, model=given.model, mode=given.mode)
    listener = Listener(recognizer, Mic(given.mic), show, heard, check, commands.question, is_stop,
                        Dictation(keyboard, given.dictate_when == "live", given.dictate_enter, given.dictate_copy, given.dictate_space,
                                  given.dictate_words, wording, given.dictate_edits, given.dictate_programs,
                                  lambda text, how: server.rewrite(text, how, given.provider, given.model), given.dictate_polish,
                                  History(folder, given.history)), wake, None if given.dictate_close == "never" else float(given.dictate_close), commands.known, wording.names,
                        Sounds() if given.sounds else lambda on: None)
    hotkey = Hotkey(keys)
    taken, dictate_taken = shortcut.taken(), bool(dictate and dictate.taken())
    for one, option, has in ((shortcut, "--shortcut", taken), (dictate, "--dictate-shortcut", dictate_taken)):
        if has:
            _say(f"Another program uses {one.name} too and does not get it while this runs. Choose one with {option}.")
    commands.start()
    listener.start()
    hotkey.start()
    _say(f"Microphone: {mic}\nHold {shortcut.name} and speak, or tap it and speak. Esc cancels, Ctrl+C here ends."
         + (f"\n{dictate.name} types what you say where the cursor is." if dictate else "")
         + (f"\nOr say: {wake}. The microphone is open all the time for it." if wake else ""))
    signal.signal(signal.SIGINT, lambda *_: overlay.close())        # tkinter swallows KeyboardInterrupt
    _when_told_to_quit(overlay.close)
    import psutil

    config.write(folder / config.RUNNING, {"pid": os.getpid(), "created": psutil.Process().create_time(), "mic": mic,
                                           "shortcut": shortcut.name, "taken": taken, "dictate_taken": dictate_taken, "wake": wake})
    try:
        overlay.run()
    finally:
        (folder / config.RUNNING).unlink(missing_ok=True)
        aloud.hush()
        hotkey.stop()
        listener.stop()
        commands.close()
    return 0


def _enroll(given: argparse.Namespace) -> int:
    """With --json for the desktop app: one line of JSON for each step, and no question at the start."""
    import queue

    from .enroll import SAYS, SENTENCES, enroll
    from .listener import Listener, Shown
    from .mic import Mic, choose
    from .recognizer import Languages
    from .speaker import Speaker

    def tell(what: str, **facts: Any) -> None:
        print(json.dumps({"what": what, **facts}) if given.json else SAYS[what].format(**facts), flush=True)

    _alone()
    mic, folder = choose(given.mic)[1], data_folder()
    speaker, recognizer = Speaker(folder), Languages(folder, "en")         # the sentences are English
    over: queue.Queue[str | RuntimeError] = queue.Queue()

    def show(what: Shown) -> None:
        if what.state == "error" or what.note.startswith("No sound"):
            over.put(RuntimeError(what.note))
        elif what.state == "nothing":
            over.put("")
    listener = Listener(recognizer, Mic(given.mic), show, lambda text, _how: over.put(text))

    def listen():
        while not over.empty():
            over.get()
        now = time.monotonic()
        listener.key("down", now)           # a tap: it ends when the sentence does
        listener.key("up", now)
        while True:
            try:
                got = over.get(timeout=0.2)     # short, so that Ctrl+C is seen
            except queue.Empty:
                continue
            if isinstance(got, RuntimeError):
                raise got
            return got, listener.speech
    if not given.json:
        print(f"Microphone: {mic}\nYou read {len(SENTENCES)} sentences. Only numbers that describe your voice are saved, on this computer. No sound is.")
    listener.start()
    try:
        if not given.json:
            input("Press Enter to begin. ")
        enroll(speaker, listen, tell, mic).save(folder)
        if not given.json:
            print("\nYour voice is enrolled. Start with: python -m autocua_voice")
        return 0
    except (KeyboardInterrupt, EOFError):
        print("\nNothing was saved.")
        return 1
    finally:
        listener.stop()


def _forget() -> int:
    path = data_folder() / config.PROFILE
    print("Your voice is forgotten." if path.is_file() else "No voice is enrolled.")
    path.unlink(missing_ok=True)
    return 0


def _mics(given: argparse.Namespace) -> int:
    from .mic import microphones

    found = [{"name": name, "default": default} for _, name, default in microphones()]
    print(json.dumps(found) if given.json else "\n".join(one["name"] + ("  (default)" if one["default"] else "") for one in found))
    return 0


def _level(given: argparse.Namespace) -> int:
    """How loud the microphone is for three seconds. The sound is not kept."""
    from .listener import SILENT
    from .mic import Mic

    mic, peaks = Mic(given.mic), []
    try:
        mic.open(lambda sound: peaks.append(float(abs(sound).max())))
        time.sleep(3)
    finally:
        mic.close()
    peak = max(peaks, default=0.0)
    said = "silent" if peak < SILENT else "quiet" if peak < 0.03 else "loud" if peak > 0.98 else "good"
    print(json.dumps({"mic": mic.name, "peak": round(peak, 5), "said": said}) if given.json else f"{mic.name}: {said} ({peak:.4f} of 1)")
    return 0


def _file(given: argparse.Namespace) -> int:
    import numpy as np

    from .recognizer import RATE, Languages

    with wave.open(str(given.wav)) as file:
        if (file.getframerate(), file.getnchannels(), file.getsampwidth()) != (RATE, 1, 2):
            raise RuntimeError("The file must be 16 kHz, mono, 16 bit.")
        sound = np.frombuffer(file.readframes(file.getnframes()), np.int16) / 32768
    session = Languages(data_folder(), given.language).session()
    began = time.perf_counter()
    for at in range(0, len(sound), RATE // 5):      # as it would be spoken: the language is looked at now and then
        session.push(sound[at:at + RATE // 5])
    text = session.finish()
    print(f"{text}\n{len(sound) / RATE:.1f} s of sound in {time.perf_counter() - began:.2f} s")
    return 0


def main() -> int:
    if more := os.environ.get("AUTOCUA_VOICE_PATH"):        # where AutoCua is, last: this environment's own packages come first
        sys.path.append(more)
    parser = argparse.ArgumentParser(prog="autocua_voice", description="Speak to AutoCua. The defaults are from AutoCua Control's Voice page.")
    parser.add_argument("--language", choices=config.LANGUAGES, help="auto: English or Bengali, whichever is spoken (now: %(default)s)")
    parser.add_argument("--mic", help="a part of the microphone's name (now: '%(default)s'; '' is Windows' default)")
    parser.add_argument("--shortcut", help="now: %(default)s")
    parser.add_argument("--accept-programs", action="store_true",
                        help="also take the shortcut from programs, as some remote desktops need. Agents can then press it, too.")
    toggles = {"action": argparse.BooleanOptionalAction}
    parser.add_argument("--wake", **toggles, help="listen for the wake word; the microphone is then open all the time")
    parser.add_argument("--wake-word", help="now: %(default)s")
    parser.add_argument("--dictate-shortcut", help="types what you say where the cursor is; '' is off (now: '%(default)s')")
    parser.add_argument("--dictate-when", choices=("release", "live"), help="type each phrase when it is over, or while you speak (now: %(default)s)")
    parser.add_argument("--dictate-enter", **toggles, help="press Enter at the end")
    parser.add_argument("--dictate-copy", **toggles, help="copy the text, too")
    parser.add_argument("--dictate-space", **toggles, help="type a space after each phrase")
    parser.add_argument("--dictate-close", choices=config.CLOSE, help="seconds without speech after which it ends, when it was tapped (now: %(default)s)")
    parser.add_argument("--dictate-edits", **toggles, help="\"replace Tom with Jim\", \"delete the last word\"")
    parser.add_argument("--dictate-polish", choices=("off", *REWRITES), help="what a model does with each text before it is sent (now: %(default)s)")
    parser.add_argument("--history", choices=tuple(config.KEEPS), help="how long what was dictated is kept, on this computer (now: %(default)s)")
    parser.add_argument("--aloud", **toggles, help="say what an agent answers")
    parser.add_argument("--glow", choices=config.GLOW, help="of the edges of the screen, while it listens (now: %(default)s)")
    parser.add_argument("--sounds", **toggles, help="a short sound when it begins to listen, and when it stops")
    parser.add_argument("--strictness", choices=tuple(config.STRICT), help="how much a voice must be like yours (now: %(default)s)")
    parser.add_argument("--ask-first", choices=("risky", "always"), help="when to ask before an agent starts (now: %(default)s)")
    parser.add_argument("--home", type=Path, help="the folder with .env and AutoCua_data of the server that starts the agents (default: this one)")
    parser.add_argument("--provider", help="whose model the agents use (now: %(default)s)")
    parser.add_argument("--model", help="'' is none: then only commands work (now: '%(default)s')")
    parser.add_argument("--mode", choices=config.MODES, help="now: %(default)s")
    does = parser.add_subparsers(dest="does")
    does.add_parser("run", help="listen for the shortcut (the default)")
    one = does.add_parser("setup", help="fetch and build TinyASR, fetch the speaker model")
    one.add_argument("--source", type=Path, help="a checkout of it to use")
    one.add_argument("--models", action="store_true", help="only TinyASR's models, for an installation without some of them")
    one.add_argument("--packages", action="store_true", help="first make an environment with the packages, in the data folder")
    for name, about in (("enroll", "have it know your voice"), ("mics", "list the microphones"), ("level", "how loud the microphone is")):
        does.add_parser(name, help=about).add_argument("--json", action="store_true")
    does.add_parser("forget", help="delete the enrolled voice")
    does.add_parser("file", help="the text of a WAV file").add_argument("wav", type=Path)
    parser.set_defaults(**config.load(data_folder()))
    given = parser.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(message)s")
    try:
        if given.does == "setup":
            if given.packages:
                packages(data_folder())
            setup(data_folder(), given.source, build=not given.models)
            return 0
        if given.does == "forget":
            return _forget()
        return {"enroll": _enroll, "mics": _mics, "level": _level, "file": _file}.get(given.does, _run)(given)
    except (RuntimeError, OSError) as e:
        print(e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
