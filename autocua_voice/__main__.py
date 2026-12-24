"""python -m autocua_voice [run | setup | mics | file WAV]"""

from __future__ import annotations

import argparse
import ctypes
import logging
import signal
import sys
import time
import wave
from pathlib import Path

from .hotkey import DEFAULT
from .setup import data_folder, setup


def _run(given: argparse.Namespace) -> int:
    from .hotkey import Hotkey, Keys, Shortcut
    from .listener import Listener
    from .mic import Mic, choose
    from .overlay import Overlay
    from .recognizer import Recognizer

    shortcut = Shortcut(given.shortcut)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW(None, False, "Local\\AutoCuaVoice")
    if ctypes.get_last_error() == 183:
        print("AutoCua Voice runs already.")
        return 1
    recognizer = Recognizer(data_folder(), given.language)
    if given.language not in recognizer.languages:
        print(f"This model knows {', '.join(recognizer.languages)}, not {given.language}.")
        return 1
    overlay = Overlay()
    listener = Listener(recognizer, Mic(given.mic), overlay.show, lambda text: print(f"{text}    [{listener.delay * 1000:.0f} ms]", flush=True))
    hotkey = Hotkey(Keys(listener.key, lambda: listener.listening, programs=given.accept_programs, shortcut=shortcut))
    if shortcut.taken():
        print(f"Another program uses {shortcut.name} too and does not get it while this runs. Choose one with --shortcut.")
    listener.start()
    hotkey.start()
    print(f"Microphone: {choose(given.mic)[1]}\nHold {shortcut.name} and speak, or tap it and speak. Esc cancels, Ctrl+C here ends.", flush=True)
    signal.signal(signal.SIGINT, lambda *_: overlay.close())        # tkinter swallows KeyboardInterrupt
    try:
        overlay.run()
    finally:
        hotkey.stop()
        listener.stop()
    return 0


def _file(given: argparse.Namespace) -> int:
    import numpy as np

    from .recognizer import RATE, Recognizer

    with wave.open(str(given.wav)) as file:
        if (file.getframerate(), file.getnchannels(), file.getsampwidth()) != (RATE, 1, 2):
            print("The file must be 16 kHz, mono, 16 bit.")
            return 1
        sound = np.frombuffer(file.readframes(file.getnframes()), np.int16) / 32768
    session = Recognizer(data_folder(), given.language).session()
    began = time.perf_counter()
    session.push(sound)
    text = session.finish()
    print(f"{text}\n{len(sound) / RATE:.1f} s of sound in {time.perf_counter() - began:.2f} s")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="autocua_voice", description="Speak to AutoCua. For now it only shows and prints what it heard.")
    parser.add_argument("--language", default="en")
    parser.add_argument("--mic", default="", help="a part of the microphone's name (default: Windows' default)")
    parser.add_argument("--shortcut", default=DEFAULT, help="default: %(default)s")
    parser.add_argument("--accept-programs", action="store_true",
                        help="also take the shortcut from programs, as some remote desktops need. Agents can then press it, too.")
    does = parser.add_subparsers(dest="does")
    does.add_parser("run", help="listen for the shortcut (the default)")
    does.add_parser("setup", help="fetch and build TinyASR").add_argument("--source", type=Path, help="a checkout of it to use")
    does.add_parser("mics", help="list the microphones")
    does.add_parser("file", help="the text of a WAV file").add_argument("wav", type=Path)
    given = parser.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    try:
        if given.does == "setup":
            setup(data_folder(), given.source)
        elif given.does == "mics":
            from .mic import microphones
            for _, name, default in microphones():
                print(name + ("  (default)" if default else ""))
        elif given.does == "file":
            return _file(given)
        else:
            return _run(given)
    except RuntimeError as e:
        print(e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
