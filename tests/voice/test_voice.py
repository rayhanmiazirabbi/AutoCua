"""The voice package without a microphone, a keyboard hook or a window. The last tests need TinyASR (autocua_voice setup)."""
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

np = pytest.importorskip("numpy")
if sys.platform != "win32":
    pytest.skip("Windows only", allow_module_level=True)

from autocua_voice.hotkey import Keys, Shortcut
from autocua_voice.listener import Listener
from autocua_voice.recognizer import RATE, Recognizer, RecognizerError, join
from autocua_voice.setup import data_folder

CTRL, SHIFT, ALT, SPACE, ESC = 0xA2, 0xA0, 0xA4, 0x20, 0x1B


# ---- the keys

@pytest.fixture
def keys():
    told = []
    made = Keys(lambda what, at: told.append(what), lambda: made.on)
    made.on, made.told = False, told
    return made


def press(keys, key, down=True, injected=False):
    return keys.press(key, down, injected, 0.0)


def test_shortcut_is_told_once_and_kept_from_others(keys):
    press(keys, CTRL), press(keys, SHIFT)
    assert press(keys, SPACE) and press(keys, SPACE)        # the second is the key repeating
    assert press(keys, SPACE, down=False)
    assert keys.told == ["down", "up"]


def test_space_alone_is_left_alone(keys):
    press(keys, CTRL)
    assert not press(keys, SPACE) and not press(keys, SPACE, down=False)
    assert keys.told == []


def test_let_go_of_ctrl_first_still_ends(keys):
    press(keys, CTRL), press(keys, SHIFT), press(keys, SPACE)
    press(keys, CTRL, down=False), press(keys, SHIFT, down=False)
    assert press(keys, SPACE, down=False) and keys.told == ["down", "up"]


def test_programs_do_not_press_it(keys):
    for key in (CTRL, SHIFT, SPACE):
        assert not press(keys, key, injected=True)
    press(keys, CTRL), press(keys, SHIFT)
    assert not press(keys, SPACE, injected=True) and keys.told == []
    keys.programs = True
    assert press(keys, SPACE, injected=True) and keys.told == ["down"]


def test_modifier_let_go_unseen(keys):
    press(keys, CTRL), press(keys, SHIFT)
    keys.held = lambda key: False
    assert not press(keys, SPACE)


def test_esc_only_while_listening(keys):
    assert not press(keys, ESC) and not press(keys, ESC, down=False)
    keys.on = True
    assert press(keys, ESC)
    keys.on = False                                         # the turn is over before the key is let go
    assert press(keys, ESC) and press(keys, ESC, down=False)
    assert keys.told == ["cancel"]


def test_another_modifier_is_another_shortcut(keys):
    press(keys, CTRL), press(keys, SHIFT), press(keys, ALT)
    assert not press(keys, SPACE)


def test_shortcuts():
    assert (Shortcut("alt + ctrl+f9").name, Shortcut("Ctrl+Alt+F9").key) == ("Ctrl+Alt+F9", 0x78)
    assert Shortcut("Ctrl+v").key == 0x56
    for wrong in ("Space", "Shift+A", "Ctrl+Enter", "Ctrl+F25", "Hyper+Ctrl+A", ""):
        with pytest.raises(RuntimeError):
            Shortcut(wrong)


# ---- the turns

class FakeMic:
    """Gives a sound at the speed of a real microphone, then silence."""
    name = "Fake"

    def __init__(self, sound=None):
        self.sound = np.zeros(0, np.float32) if sound is None else sound
        self.opened = self.closed = 0
        self._over = None

    def open(self, give):
        self.opened += 1
        self._over = over = threading.Event()

        def run():
            at, next_at = 0, time.perf_counter()
            while not over.is_set():
                block = self.sound[at:at + 640]
                give(np.pad(block, (0, 640 - len(block))).astype(np.float32))
                at, next_at = at + 640, next_at + 0.04
                time.sleep(max(0, next_at - time.perf_counter()))
        threading.Thread(target=run, daemon=True).start()

    def close(self):
        if self._over and not self._over.is_set():
            self.closed += 1
            self._over.set()


class FakeSession:
    """Hears "hello" after 0.4 s and its end after 0.8 s."""
    def __init__(self):
        self.n, self.final, self.open, self.turn_over = 0, "", "", False

    @property
    def text(self):
        return self.final or self.open

    def push(self, sound):
        self.n += len(sound)
        if self.n > 0.8 * RATE:
            self.final, self.open, self.turn_over = "Hello.", "", True
        elif self.n > 0.4 * RATE:
            self.open = "hello"

    def finish(self):
        return self.final or self.open

    def close(self):
        pass


class FakeRecognizer:
    session = staticmethod(FakeSession)


@pytest.fixture
def make():
    made = []

    def do(recognizer=FakeRecognizer, mic=None):
        shown, texts = [], []
        one = Listener(recognizer, mic or FakeMic(), shown.append, texts.append)
        one.shown, one.texts = shown, texts
        one.start()
        made.append(one)
        return one
    yield do
    for one in made:
        one.stop()
        assert not one._thread.is_alive()


def key(listener, what):
    listener.key(what, time.monotonic())


def until(check, most=5.0):
    end = time.monotonic() + most
    while not check():
        assert time.monotonic() < end, "it did not happen in time"
        time.sleep(0.01)


def test_held(make):
    one = make()
    key(one, "down"), time.sleep(1.2)
    assert one.listening and one.texts == []                # the end of the sentence does not end it while held
    key(one, "up")
    until(lambda: one.texts and not one.listening)
    assert one.texts == ["Hello."] and one.shown[-1].state == "done" and one.mic.closed == 1


def test_tapped_ends_by_itself(make):
    one = make()
    key(one, "down"), time.sleep(0.1), key(one, "up")
    until(lambda: one.texts)
    assert one.texts == ["Hello."] and one.mic.closed == 1


def test_tapped_twice(make):
    one = make()
    key(one, "down"), key(one, "up"), time.sleep(0.6), key(one, "down"), key(one, "up")
    until(lambda: one.texts)
    time.sleep(0.2)
    assert one.texts == ["hello"] and one.mic.opened == 1


def test_cancelled(make):
    one = make()
    key(one, "down"), time.sleep(0.6), key(one, "cancel")
    until(lambda: one.shown and one.shown[-1].state == "cancelled")
    until(lambda: not one.listening)
    assert one.texts == [] and one.mic.closed == 1


def test_a_microphone_that_fails_does_not_end_it(make):
    one = make()
    works, one.mic.open = one.mic.open, lambda give: (_ for _ in ()).throw(RuntimeError("unplugged"))
    key(one, "down"), key(one, "up")
    until(lambda: one.shown and one.shown[-1].state == "error")
    assert "unplugged" in one.shown[-1].note
    one.mic.open = works
    key(one, "down"), key(one, "up")
    until(lambda: one.texts)


def test_silent_microphone_is_told(make):
    one = make()
    key(one, "down")
    until(lambda: one.shown and one.shown[-1].note == "No sound from Fake")
    key(one, "cancel")


def test_join():
    assert join([{"text": "a"}, {"text": "b"}, {"text": "c", "join": True}]) == "a bc"


# ---- with TinyASR

needs_model = pytest.mark.skipif(not (data_folder() / "tinyasr.dll").is_file(), reason="python -m autocua_voice setup")
SENTENCE = "Open Chrome and search for the weather tomorrow."


@pytest.fixture(scope="module")
def recognizer():
    made = Recognizer(data_folder())
    yield made
    made.close()


@pytest.fixture(scope="module")
def speech(tmp_path_factory):
    """Windows' own voice says the sentence."""
    path = tmp_path_factory.mktemp("speech") / "said.wav"
    subprocess.run(["powershell", "-NoProfile", "-Command", f"""Add-Type -AssemblyName System.Speech
        $s = New-Object System.Speech.Synthesis.SpeechSynthesizer
        $s.SetOutputToWaveFile('{path}', (New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, 'Sixteen', 'Mono')))
        $s.Speak('{SENTENCE}'); $s.Dispose()"""], check=True, timeout=60)
    with wave.open(str(path)) as file:
        return np.frombuffer(file.readframes(file.getnframes()), np.int16).astype(np.float32) / 32768


@needs_model
def test_real_speech_tapped(make, recognizer, speech):
    one = make(recognizer, FakeMic(speech))
    key(one, "down"), key(one, "up")
    until(lambda: one.texts, 12)
    assert one.texts == [SENTENCE]
    assert any(s.state == "listening" and (s.final or s.open) for s in one.shown)       # it was seen while spoken


@needs_model
def test_real_silence(recognizer):
    session = recognizer.session()
    session.push(np.zeros(3 * RATE, np.float32))
    assert session.finish() == "" and session.finish() == ""


@needs_model
def test_language_it_does_not_have(recognizer):
    recognizer.language = "bn"
    try:
        with pytest.raises(RecognizerError):
            recognizer.session()
    finally:
        recognizer.language = "en"


def test_without_the_dll(tmp_path):
    with pytest.raises(RecognizerError, match="setup"):
        Recognizer(tmp_path)
