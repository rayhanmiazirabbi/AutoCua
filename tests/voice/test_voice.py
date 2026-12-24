"""The voice package without a microphone, a keyboard hook or a window. The last tests need TinyASR (autocua_voice setup)."""
import io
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

from autocua_voice.apps import Apps
from autocua_voice.commands import _MORE, Commands, is_stop, kind_of
from autocua_voice.enroll import SAYS, SENTENCES, NotEnrolled, alike, enroll
from autocua_voice.hotkey import Keys, Shortcut
from autocua_voice.listener import Listener
from autocua_voice.recognizer import RATE, Either, Languages, Recognizer, RecognizerError, join
from autocua_voice.server import Trouble
from autocua_voice.setup import data_folder
from autocua_voice import config
from autocua_voice.config import PROFILE
from autocua_voice.dictation import Dictation
from autocua_voice.keyboard import Keyboard, keys_of
from autocua_voice import history
from autocua_voice.history import History
from autocua_voice.wording import SIGNS, Wording
from autocua_voice.mapping import DICTATION, REWRITES, Words, after_wake, checked, find, plain, wake_end, words_checked
from autocua_voice.speaker import MODEL, NoProfile, Profile, Speaker, Verdict, speech_of

CTRL, SHIFT, ALT, SPACE, ESC, ENTER = 0xA2, 0xA0, 0xA4, 0x20, 0x1B, 0x0D


# ---- the keys

@pytest.fixture
def keys():
    told = []
    made = Keys(lambda what, at: told.append(what), lambda: made.on, asking=lambda: made.asks)
    made.on, made.asks, made.told = False, False, told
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


def test_enter_only_when_asked_and_by_hand(keys):
    assert not press(keys, ENTER) and not press(keys, ENTER, down=False)
    keys.asks = True
    assert not press(keys, ENTER, injected=True)
    press(keys, SHIFT)
    assert not press(keys, ENTER)                           # Shift+Enter is for the program in front
    press(keys, SHIFT, down=False)
    assert press(keys, ENTER)
    keys.asks = False
    assert press(keys, ENTER) and press(keys, ENTER, down=False) and not press(keys, ENTER)
    assert keys.told == ["yes"]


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
        self.words, self.maybe = [{"text": "Hello.", "start": 0.1, "end": 0.4}], []

    @property
    def text(self):
        return self.final or self.open

    @property
    def texts(self):
        return [self.text]

    @property
    def rests(self):
        return bool(self.turn_over and self.final and not self.open)

    def push(self, sound):
        self.n += len(sound)
        if self.n > 0.8 * RATE:
            self.final, self.open, self.turn_over = "Hello.", "", True
        elif self.n > 0.4 * RATE:
            self.open = "hello"

    def finish(self, wanted=None):
        return self.final or self.open

    def close(self):
        pass


class FakeRecognizer:
    session = staticmethod(FakeSession)


class Saying:
    """A recognizer: each session hears the next text after 0.2 s, and its end after 0.4 s. After the last one there is quiet."""
    def __init__(self, *texts):
        self.texts = list(texts)

    def session(self):
        made, text = FakeSession(), self.texts.pop(0) if self.texts else ""

        def push(sound):
            made.n += len(sound)
            if text and made.n > 0.4 * RATE:
                made.final, made.open, made.turn_over = text, "", True
            elif text and made.n > 0.2 * RATE:
                made.open = text
        made.push = push
        return made


@pytest.fixture
def make():
    made = []

    def do(recognizer=FakeRecognizer, mic=None, check=None, **more):
        shown, texts, hows = [], [], []
        one = Listener(recognizer, mic or FakeMic(), shown.append, lambda text, how: (hows.append(how), texts.append(text)), check, **more)
        one.shown, one.texts, one.hows = shown, texts, hows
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


def test_a_sentence_that_never_counts_as_finished(make, monkeypatch):
    monkeypatch.setattr("autocua_voice.listener.NO_MORE", 0.8)
    monkeypatch.setattr(FakeSession, "turn_over", property(lambda self: False, lambda self, value: None), raising=False)
    one = make()
    tap(one), until(lambda: one.texts)
    assert one.texts == ["Hello."]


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


def tap(one):
    key(one, "down"), key(one, "up")


def other(speech):
    return Verdict(False, 0.1, 0.1)


def test_how_it_is_known(make):
    one = make()
    tap(one), until(lambda: one.hows)
    assert one.hows == ["unchecked"]
    got = []
    one = make(check=lambda speech: got.append(len(speech)) or Verdict(True, 0.8, 0.8))
    tap(one), until(lambda: one.hows)
    assert one.hows == ["you"] and abs(got[0] / RATE - 0.46) < 0.01        # only the word's part, with its margins


@pytest.mark.parametrize("answer, hows", [("yes", ["confirmed"]), ("cancel", [])])
def test_another_voice_is_asked_about(make, answer, hows):
    one = make(check=other)
    tap(one), until(lambda: one.asking)
    assert one.shown[-1].state == "ask" and one.shown[-1].final == "Hello." and one.texts == []
    key(one, answer), until(lambda: not one.listening)
    assert one.hows == hows


def test_no_answer_is_no(make, monkeypatch):
    monkeypatch.setattr("autocua_voice.listener.ASKS", 0.3)
    one = make(check=other)
    tap(one), until(lambda: one.asking), until(lambda: not one.listening)
    assert one.texts == [] and one.shown[-1].state == "cancelled"


def test_speaking_again_instead_of_an_answer(make):
    one = make(check=other)
    tap(one), until(lambda: one.asking)
    one.check = lambda speech: Verdict(True, 0.8, 0.8)
    tap(one), until(lambda: one.texts)
    assert one.hows == ["you"] and one.mic.opened == 2


def test_a_check_that_fails_lets_nothing_through(make):
    one = make(check=lambda speech: 1 / 0)
    tap(one), until(lambda: one.shown and one.shown[-1].state == "error")
    assert one.texts == []


def test_stop_is_taken_from_anyone(make):
    for check in (other, lambda speech: 1 / 0):         # even when the check fails
        one = make(check=check, urgent=lambda text: text == "Hello.", question=lambda text: "Sure?")
        tap(one), until(lambda: one.texts)
        assert one.hows == ["anyone"] and not one.asking


@pytest.mark.parametrize("answer, hows", [("yes", ["confirmed"]), ("cancel", [])])
def test_what_needs_a_yes(make, answer, hows):
    one = make(check=lambda speech: Verdict(True, 0.8, 0.8), question=lambda text: "Sure?")
    tap(one), until(lambda: one.asking)
    assert one.shown[-1].note == "Sure?" and one.texts == []
    key(one, answer), until(lambda: not one.listening)
    assert one.hows == hows


# ---- the commands

@pytest.mark.parametrize("kind, texts", [
    ("stop", ["Stop.", "Stop, stop, stop!", "Please stop.", "Stop all agents.", "AutoCua, stop everything now.", "Stop the agent.", "Halt!", "Auto CUA, stop."]),
    ("resume", ["Resume.", "Resume AutoCua.", "Let the agents act again."]),
    ("cancel", ["Cancel.", "Cancel the run.", "End the task."]),
    ("status", ["Status.", "What is the status of the server?", "What's the status?", "What are you doing?"]),
    ("task", ["Stop the music.", "Stop sharing my screen.", "Cancel my order.", "Do not stop.", "What is the status of my order?", "Resume the video.", ""]),
])
def test_kinds(kind, texts):
    assert [(text, kind_of(text)) for text in texts] == [(text, kind) for text in texts]


APPS = Apps([("Google Chrome", "Chrome"), ("Word 2013", "W"), ("WordPad", "P"), ("Visual Studio Code", "VS"), ("OpenCode", "OC"),
             ("Jupyter Notebook", "J1"), ("My Notebook", "J2"), ("Uninstall Foo", "U"), ("Foo", "file://x/foo.html"), ("Notepad", "N")])


def test_apps():
    assert [(APPS.find(said) or ("", None))[1] for said in ("chrome", "Google Chrome", "word", "code", "Notepad")] == ["Chrome", "Chrome", "W", "VS", "N"]
    assert [APPS.find(said) for said in ("notebook", "foo", "uninstall foo", "newest invoice", "")] == [None] * 5       # two, or none


class FakeServer:
    def __init__(self):
        self.did, self.off, self.fails, self.told, self.key = [], False, "", {"status": "running"}, True

    def stop_all(self):
        self.did.append("stop")
        if self.fails:
            raise OSError(self.fails)

    def stopped(self):
        return self.off

    def runs(self):
        return [{"status": "success", "elapsed_seconds": 5, "task": "old"}, {"status": "running", "elapsed_seconds": 200, "task": "Find it" + _MORE}]

    def start(self, task, **how):
        if self.fails:
            raise Trouble(self.fails)
        self.did.append((task, how))
        return "job1"

    def run(self, job):
        return self.told

    def has_key(self, provider):
        return self.key

    def end(self, job):
        self.did.append(f"end {job}")


class FakeKeyboard:
    """One text field, and what was done besides."""
    def __init__(self):
        self.text, self.did, self.window = "", [], 1

    def front(self):
        return self.window

    def moved(self):
        was, self.touched = getattr(self, "touched", False), False
        return was

    def free(self, wait=0.0):
        self.did.append("free")

    def type(self, text):
        self.text += text

    def back(self, count):
        self.text = self.text[:len(self.text) - count]

    def press(self, keys):
        self.did.append(keys)
        if keys == [0x10, 0x0D]:
            self.text += "\n"

    def program(self, window):
        return {1: "chat", 2: "WINWORD"}.get(window, "")

    def clipboard(self):
        return "from the clipboard"

    def copy(self, text):
        self.did.append(text)


OWN = checked([
    {"say": "Save it, save the file", "do": "keys", "what": "Ctrl+S"},
    {"say": "search for *", "do": "open", "what": "https://example.com/?q=*"},
    {"say": "sign off", "do": "type", "what": "Best regards"},
    {"say": "turn on the lights", "do": "run", "what": "exit"},
    {"say": "tell * hello", "do": "agent", "what": "Send * a greeting"},
    {"say": "daily report", "do": "agent", "what": "Write the daily report", "ask": True},
    {"say": "lock down", "do": "keys", "what": "F5", "ask": True}])


@pytest.fixture
def commands():
    shown, opened = [], []
    made = Commands(FakeServer(), APPS, shown.append, open_app=opened.append, own=OWN, keyboard=FakeKeyboard(), provider="p", model="m")
    made.shown, made.opened = shown, opened
    made.start()
    yield made
    made.close()
    assert not made._thread.is_alive()


def said(commands, text, how="you"):
    n = len(commands.shown)
    commands.take(text, how)
    until(lambda: len(commands.shown) > n)
    return commands.shown[n]


def test_a_task_goes_to_an_agent(commands):
    assert said(commands, "Find the newest invoice.").state == "told"
    assert commands.server.did == [("Find the newest invoice." + _MORE, {"provider": "p", "model": "m"})] and commands.job == "job1"
    commands.server.told = {"status": "success", "message": "It is\non the desktop."}
    until(lambda: len(commands.shown) == 2)
    assert (commands.shown[1].final, commands.shown[1].note, commands.job) == ("Done.", "It is on the desktop.", "")


def test_a_program_is_opened_here(commands):
    assert said(commands, "Open Chrome, please.").note == "Opening Google Chrome"
    assert commands.opened == ["Chrome"] and commands.server.did == []
    said(commands, "Open Chrome and look for shoes.")
    assert commands.opened == ["Chrome"] and len(commands.server.did) == 1


def test_any_voice_counts_when_none_is_enrolled(make, commands):
    said(commands, "Open Chrome.", "unchecked"), said(commands, "Save it.", "unchecked")
    assert commands.opened == ["Chrome"] and commands.keyboard.did == ["free", [0x11, 0x53]]
    assert said(commands, "Find the newest invoice.", "unchecked").state == "told" and commands.job == "job1"
    one = make(question=lambda text: "Sure?")                   # what is risky is asked about, still
    tap(one), until(lambda: one.asking)
    assert one.texts == []
    key(one, "yes"), until(lambda: one.texts)
    assert one.hows == ["confirmed"]


def test_without_a_model_only_commands(commands):
    for agent, key in (({"provider": "p", "model": ""}, True), ({"provider": "p", "model": "m"}, False)):
        commands.agent, commands.server.key = agent, key
        assert "Without a model" in said(commands, "Find the newest invoice.").note
        assert "no model" in said(commands, "Tell Tom hello.").note and not commands.question("Send an email to Tom.")
    said(commands, "Open Chrome."), said(commands, "Save the file!")
    assert commands.opened == ["Chrome"] and commands.keyboard.did == ["free", [0x11, 0x53]] and commands.server.did == []


def test_own_commands(commands, monkeypatch):
    opened = []
    monkeypatch.setattr("os.startfile", opened.append)
    said(commands, "Please search for red shoes & socks.")
    assert opened == ["https://example.com/?q=red+shoes+%26+socks"]
    said(commands, "Sign off.")
    assert commands.keyboard.text == "Best regards"
    said(commands, "Tell Tom hello.", "confirmed")
    assert commands.server.did == [("Send Tom a greeting" + _MORE, {"provider": "p", "model": "m"})]


def test_what_is_only_like_a_command_is_asked_about(commands):
    commands.server.key = False
    assert "turn on the lights" in commands.question("Turn off the lights.")
    assert not commands.question("Turn on the lights.") and not commands.question("Find the newest invoice.")
    assert "Do" in commands.question("Lock down.") and "agent" not in commands.question("Lock down.")
    commands.server.key = True
    assert "agent" in commands.question("Tell Tom hello.") and "daily report" in commands.question("Daily report.")


def test_troubles_are_told(commands):
    commands.server.fails = "no key"
    assert (told := said(commands, "Find the newest invoice.")).state == "error" and told.note == "no key"
    assert "Ctrl+Alt+F12" in said(commands, "Stop.", "anyone").note
    assert said(commands, "Hello.").state == said(commands, "Resume.").state == said(commands, "Cancel.").state == "error"
    assert commands.server.did == ["stop"]


def test_cancel_ends_its_own_run(commands):
    said(commands, "Find the newest invoice."), said(commands, "Cancel.")
    assert commands.server.did[-1] == "end job1" and commands.job == ""


def test_always_asked(commands):
    commands.always_ask = True
    assert commands.question("Find the newest invoice.") and not commands.question("Open Chrome.") and not commands.question("Stop.")


def test_strictness():
    class Half:
        voice = staticmethod(lambda speech: np.array([0.55, (1 - 0.55 ** 2) ** 0.5], np.float32))
    profile = Profile(np.tile(np.array([1, 0], np.float32), (3, 1)))
    assert [profile.check(Half, np.ones(RATE, np.float32), limit).you for limit in (0.4, 0.5, 0.6)] == [True, True, False]


def test_what_is_asked_about(commands):
    for text in ("Send an email to Tom.", "Delete the folder.", "Buy two tickets.", "Reply to the last message.", "Get rid of old files.",
                 "Share this with everyone.", "Pay the bill.", "Empty the recycle bin.", "Approve it for me.", "Shut down the computer."):
        assert commands.question(text), text
    for text in ("Find the newest invoice.", "Open Chrome.", "Stop.", "Status.", "Cancel.", "Rename the folder to invoices.", "What was in my posture report?"):
        assert not commands.question(text), text


# ---- the user's commands, the wake word

def one(say="do it now", do="keys", what="F5"):
    return {"say": say, "do": do, "what": what}


def test_commands_are_checked():
    assert checked([one(" a b ,c  d", "type", "x\ny")]) == [{"say": "a b, c d", "do": "type", "what": "x\ny", "ask": False}]
    for wrong in ("x", [1], [{}], [one("")], [one("*")], [one("Stop!")], [one("please, stop it")], [one(do="fly")], [one(what=" ")], [one(what="Ctrl+Foo")],
                  [one(), one("Do it now!")], [one("a * b *", "type")], [one("run *", "run", "echo *")], [one("go to *", "open", "C:/*")],
                  [one("go to *", "open", "https://*/x")], [one("go to *, go", "open", "https://a.b/*")], [one("a b", "run", "x\ny")]):
        with pytest.raises(ValueError):
            checked(wrong)


def test_find():
    assert find(OWN, "Save it, please.").what == "Ctrl+S" and find(OWN, "Save it now.") is None
    assert find(OWN, "Hey, search for Tom's shoes.").what.endswith("q=Tom%27s+shoes")
    assert find(OWN, "Search for.") is None and find(OWN, "Never search for shoes.") is None and find(OWN, "") is None
    assert find(OWN, "Tell Tom Smith hello.").what == "Send Tom Smith a greeting"
    assert not find(OWN, "turn off the lights", 0.8).sure and find(OWN, "turn off the lights") is None


def test_after_wake():
    wake = "hey computer"
    for said, rest in (("Hey, computer!", ""), ("Hey computers, open Chrome.", "open Chrome."), ("Okay. Hey computer... stop", "stop"), ("Hey", None),
                       ("The computer is slow.", None), ("I told him, hey computer is silly.", None), ("Hey, come here.", None), ("", None)):
        assert after_wake(said, wake) == rest, said
    assert after_wake("Hey auto cua, status.", "hey autocua") == after_wake("Hey Autoqua, status.", "hey autocua") == "status."
    for wrong in ("", "hey", "stop agents", "a b c d e f"):
        with pytest.raises(ValueError):
            config.checked("wake_word", wrong)


def test_settings(tmp_path):
    assert config.save(tmp_path, dictate_shortcut="", model="")["dictate_shortcut"] == ""
    with pytest.raises(ValueError):
        config.save(tmp_path, dictate_shortcut="Ctrl+Shift+Space")
    config.save(tmp_path, dictate_shortcut="Ctrl+Alt+F8", commands=[one()])
    with pytest.raises(ValueError):
        config.save(tmp_path, shortcut="Ctrl+Alt+F8")
    assert config.load(tmp_path)["commands"] == checked([one()])


class WakeSession(FakeSession):
    """Hears "Hey computer" after 0.4 s, and "stop" after 0.8 s."""
    def __init__(self):
        super().__init__()
        self.words = [{"text": "Hey", "start": 0.1, "end": 0.4}]

    def push(self, sound):
        self.n += len(sound)
        if self.n > 0.8 * RATE:
            self.final, self.open, self.turn_over = "Hey computer, save it.", "", True
        elif self.n > 0.4 * RATE:
            self.open = "Hey, computer!"


class WakeRecognizer:
    """Only the first session hears something."""
    def __init__(self):
        self.made = 0

    def session(self):
        self.made += 1
        if self.made == 1:
            return WakeSession()
        quiet = FakeSession()
        quiet.push = lambda sound: None
        return quiet

    def wake_session(self, wake):
        return self.session()

    def after_wake(self, session, blocks, ends):
        return session


def test_the_wake_word_begins_a_turn(make):
    one = make(WakeRecognizer(), wake="hey computer")
    until(lambda: one.texts)
    assert one.texts == ["save it."] and one.hows == ["unchecked"] and one.mic.opened == 1 and one.mic.closed == 0
    assert all(not s.final.startswith("Hey") for s in one.shown)
    until(lambda: not one.listening)
    key(one, "down"), time.sleep(0.5), key(one, "up")                 # the shortcut works, with the same open microphone
    until(lambda: one.shown[-1].state == "nothing")
    assert one.mic.opened == 1


def test_the_wake_word_waits_for_a_microphone(make, monkeypatch):
    monkeypatch.setattr("autocua_voice.listener.RETRY", 0.1)
    mic = FakeMic()
    works, tries = mic.open, []
    mic.open = lambda give: works(give) if len(tries) > 3 else (tries.append(1), 1 / 0)
    one = make(WakeRecognizer(), mic, wake="hey computer")
    until(lambda: one.texts)
    assert sum(s.state == "error" for s in one.shown) == 1


def test_no_wake_word_no_open_microphone(make):
    one = make()
    time.sleep(0.2)
    assert one.mic.opened == 0


# ---- dictation

def test_dictation_at_the_end(make):
    board = FakeKeyboard()
    one = make(dictation=Dictation(board, enter=True, copy=True), check=other, question=lambda text: "Sure?")
    key(one, "dictate"), time.sleep(0.6), key(one, "up")
    until(lambda: one.shown and one.shown[-1].state == "done")
    text = board.text.strip()                               # "hello", or "Hello." when it was slow to end
    assert text in ("hello", "Hello.") and board.text == text + " " and [x for x in board.did if x != "free"] == [text, [0x0D]] and one.texts == []


def test_dictation_while_it_is_said():
    board = FakeKeyboard()
    board.text = "Before: "
    live = Dictation(board, live=True)
    live.begin()
    for text, typed in (("open", ""), ("open food", "open"), ("Open Chrome.", "Open"), ("Open Chrome and", "Open Chrome"), ("Open chrome, and look", "Open chrome, and")):
        live.heard(text)
        assert board.text == "Before: " + typed
    assert live.end("Open Chrome, and look.") == ("Typed", False) and board.text == "Before: Open Chrome, and look. "
    live.begin(), live.heard("a b"), live.heard("a b c"), live.cancel()
    assert board.text == "Before: Open Chrome, and look. "


def test_dictation_leaves_another_window_alone():
    board = FakeKeyboard()
    live = Dictation(board, live=True)
    live.begin(), live.heard("a b"), live.heard("a b c")
    board.window = 2
    live.heard("x y"), live.heard("x y z")
    assert "Ctrl+V" in live.end("x y z")[0] and board.text == "a b" and board.did[-1] == "x y z"


def test_cancelled_dictation_types_nothing(make):
    board = FakeKeyboard()
    one = make(dictation=Dictation(board))
    key(one, "dictate"), time.sleep(0.6), key(one, "cancel")
    until(lambda: one.shown and one.shown[-1].state == "cancelled")
    assert board.text == ""


def type_all(board, *texts, **how):
    made = Dictation(board, words=DICTATION, **how)
    made.start()
    told = []
    for text in texts:
        made.begin()
        words = text.split()
        for i in range(len(words)):
            made.heard(" ".join(words[:i + 1]))
        told.append(made.end(text))
    return made, told


@pytest.mark.parametrize("live", [False, True])
def test_words_do_something(live):
    for texts, text in ((("Hello there.", "How are you?"), "Hello there. How are you? "), (("Hello.", "Bad words.", "Undo that!"), "Hello. "),
                        (("Hello.", "Bad words.", "clear"), ""), (("Hello. Undo.", "Then?"), "Then? "), (("One.", "Two.", "Undo.", "Undo.", "Undo."), ""),
                        (("Send the file.", "I will send"), "Send the file. I will send "), (("আমি ভালো আছি।", "আনডু", "ঠিক আছে।"), "ঠিক আছে। ")):
        board = FakeKeyboard()
        type_all(board, *texts, live=live)
        assert board.text == text and [0x0D] not in board.did, texts
    board = FakeKeyboard()
    _, told = type_all(board, "Hello. How are you? Send.", "Undo.", "পাঠাও।", "Stop listening.", live=live)
    assert board.text == "Hello. How are you? " and board.did.count([0x0D]) == 2        # what was sent is not taken back
    assert told[0] == ("Typed, Sent", False) and "nothing" in told[1][0] and [over for _, over in told] == [False, False, False, True]


def test_what_was_typed_by_hand_is_left_alone():
    board = FakeKeyboard()
    made, _ = type_all(board, "Hello.")
    board.text, board.touched = board.text + "by hand", True
    made.look()
    assert "nothing" in made.end("Undo.")[0] and board.text == "Hello. by hand"
    live = Dictation(board, live=True)
    live.start(), live.heard("a b"), live.heard("a b c")
    board.touched = True
    live.look(), live.end("A b c d")                        # the cursor may be elsewhere: no backspace, only the rest
    assert board.text == "Hello. by handa b c d "


def test_undo_only_where_it_was_typed():
    board = FakeKeyboard()
    made, _ = type_all(board, "One.", "Two.")
    board.window = 2
    assert "nothing" in made.end("Clear.")[0] and board.text == "One. Two. "
    board.window = 1
    assert made.end("Clear.")[0] == "Cleared" and board.text == ""


def test_spaces_lines_copies_and_enter():
    board = FakeKeyboard()
    made, _ = type_all(board, "One.", "New line.", "Two.", "Copy that.", "Undo.", "Undo.", space=False)
    assert board.text == "One." and "One.\nTwo." in board.did
    assert [0x10, 0x0D] in board.did
    board = FakeKeyboard()
    made, _ = type_all(board, "One.", "Two.", space=False, enter=True, copy=True)
    assert board.text == "One. Two." and board.did.count([0x0D]) == 0 and made.close() == "Sent" and made.close() == ""
    assert "One. Two." in board.did
    assert type_all(board, "One.", "Send.", enter=True)[0].close() == ""


def test_words_can_be_changed():
    words = words_checked([{"say": "Over and out", "do": "close", "what": ""}, {"say": "tab", "do": "keys", "what": "Tab"}, {"say": "my mail", "do": "type", "what": "a@b.c "}])
    board = FakeKeyboard()
    made = Dictation(board, words=words)
    made.start()
    assert not made.end("Send.")[1] and made.end("Tab.")[0] == "Pressed" and made.end("My mail.")[0] == "Typed" and made.end("Over and out.")[1]
    assert board.text == "Send. a@b.c " and [0x09] in board.did
    for wrong in ("x", [{}], [{"say": "", "do": "send", "what": ""}], [{"say": "go *", "do": "send", "what": ""}], [{"say": "a", "do": "fly", "what": ""}],
                  [{"say": "a", "do": "keys", "what": "Foo"}], [{"say": "a, A!", "do": "send", "what": ""}], [{"say": "a", "do": "type", "what": " "}]):
        with pytest.raises(ValueError):
            words_checked(wrong)
    assert words_checked(DICTATION) == DICTATION and config.checked("dictate_words", []) == []


def typed(*texts, live=False, window=1, **how):
    board = FakeKeyboard()
    board.window = window
    made, told = type_all(board, *texts, live=live, **how)
    return board, made, told


@pytest.mark.parametrize("live", [False, True])
def test_names_and_signs(live):
    wording = Wording([{"say": "auto cua, otto qua", "write": "AutoCua"}], SIGNS)
    board, _, _ = typed("Hello comma how is otto qua question mark", "Good.", "Exclamation mark.", "Smiley emoji.", "Undo.", "the word comma", live=live, wording=wording)
    assert board.text == "Hello, how is AutoCua? Good! the word comma ".replace("the word comma", "comma")
    for said, text in (("Hello, comma, how are you? Question mark.", "Hello, how are you?"), ("well hyphen known", "well-known"), ("In a coma.", "In a coma."),
                       ("open bracket see below close bracket full stop next one", "(see below). Next one"), ("autocua and Auto Cua", "AutoCua and AutoCua"),
                       ("আমি ভালো আছি দাঁড়ি তুমি কেমন আছো প্রশ্নবোধক চিহ্ন", "আমি ভালো আছি। তুমি কেমন আছো?")):
        assert wording.written(said) == text


@pytest.mark.parametrize("live", [False, True])
def test_edits(live):
    for texts, text in ((("Meet Tom at five.", "Replace Tom with Jim."), "Meet Jim at five. "), (("Meet Tom at five.", "Change five to six.", "Undo."), "Meet Tom at five. "),
                        (("Meet Tom. Replace Tom with Jim.",), "Meet Jim. "), (("Hello.", "Replace the filter with a new one."), "Hello. Replace the filter with a new one. "),
                        (("One two three.", "Delete the last two words."), "One "), (("One. Two.", "Delete last sentence."), "One. "),
                        (("আমি ঢাকা যাব।", "ঢাকার বদলে খুলনা লেখো।"), "আমি খুলনা যাব। "), (("আমি ভাত খাই।", "শেষ শব্দটা মুছে দাও।"), "আমি ভাত "),
                        (("I met tom.", "Capitalize Tom."), "I met Tom. "), (("Replace a with b.",), "Replace a with b. ")):
        assert typed(*texts, live=live)[0].text == text, texts
    assert typed("Meet Tom.", "Replace Tom with Jim.", live=live, edits=False)[0].text == "Meet Tom. Replace Tom with Jim. "


@pytest.mark.parametrize("live", [False, True])
def test_a_text_with_blanks(live):
    words = [*DICTATION, {"say": "reply template", "do": "type", "what": "Hi {name},\nit is {thing}. Bye {name}! {clipboard}"}]

    def go(*texts):
        board, made = FakeKeyboard(), None
        made = Dictation(board, live=live, words=words)
        made.start()
        notes = []
        for text in texts:
            made.begin(), made.heard(text[:3]), made.heard(text)
            notes.append((made.end(text)[0], made.asks))
        return board, notes
    board, notes = go("Reply template.", "Tom.", "ready", "Next.")
    assert board.text == "Hi Tom,\nit is ready. Bye Tom! from the clipboard Next. "
    assert notes[:3] == [("Say: name", "name"), ("Say: thing", "thing"), ("Typed", "")]
    board, notes = go("Hello.", "Reply template.", "Undo.", "Tom.")
    assert board.text == "Hello. Tom. " and notes[2] == ("Taken back", "")


def test_programs_have_their_own_ways():
    programs = config.checked("dictate_programs", [{"app": "WinWord.exe, notepad", "send": "Ctrl+Enter", "line": "Enter", "when": "live", "polish": ""}])
    board = FakeKeyboard()
    board.window = 2
    made = Dictation(board, words=DICTATION, programs=programs)
    made.start(), made.heard("a b"), made.heard("a b c")
    assert board.text == "a b"                              # live here, though not elsewhere
    made.end("A b c."), made.end("New line."), made.end("Send.")
    assert [keys for keys in board.did if keys != "free"] == [[0x0D], [0x11, 0x0D]]
    for wrong in ([{"app": ""}], [{"app": "a"}, {"app": "A.exe"}], [{"app": "a", "send": "Foo"}], [{"app": "a", "when": "x"}], [{"app": "a", "polish": "x"}], [{"app": "C:/x"}]):
        with pytest.raises(ValueError):
            config.checked("dictate_programs", wrong)
    for wrong in ([{"say": "", "write": "x"}], [{"say": "a", "write": ""}], [{"say": "a, A", "write": "x"}], [{"say": "a"}]):
        with pytest.raises(ValueError):
            config.checked("dictate_signs", wrong)
    assert config.checked("dictate_names", [{"say": "", "write": "Rayhan"}])


@pytest.mark.parametrize("live", [False, True])
def test_a_model_rewrites(live):
    asked = []

    def model(text, how):
        asked.append((text, how))
        if "bad" in text:
            raise Trouble("no key")
        return text.upper()
    board, _, told = typed("Hello there.", "Fix that.", "Undo.", "Make it formal.", live=live, rewrite=model)
    assert board.text == "HELLO THERE. " and told[1][0] == "Rewritten" and asked[0] == ("Hello there.", REWRITES["fix"]) and asked[1][1] == REWRITES["formal"]
    board, made, told = typed("Hello.", "Send.", live=live, rewrite=model, polish="english")
    assert board.text == "HELLO. " and board.did[-1] == [0x0D] and told[1][0] == "Sent"
    board, made, told = typed("bad one", "Send.", live=live, rewrite=model, polish="fix")
    assert [0x0D] not in board.did and "Not sent: no key" in told[1][0]
    assert made.end("Send.")[0] == "Sent" and board.did[-1] == [0x0D]       # as it is, when it is said again
    board = FakeKeyboard()

    def slow(text, how):
        board.touched = True
        return "NEW"
    made, told = type_all(board, "Hello.", "Fix that.", live=live, rewrite=slow)
    assert board.text == "Hello. " and board.did[-1] == "NEW" and "moved" in told[1][0]


def test_history(tmp_path):
    kept = History(tmp_path, "day")
    board, _, _ = typed("One.", "Two.", "Clear.", "Three.", "Send.", "Four.", history=kept)
    texts = history.read(tmp_path, "day")
    assert [one["text"] for one in texts] == ["One. Two.", "Three.", "Four."] and texts[0]["program"] == "chat"
    old = [{**texts[0], "at": time.time() - 2 * 86400}, *texts[1:]]
    config.write(tmp_path / history.FILE, {"texts": old})
    assert len(history.read(tmp_path, "day")) == 2 and len(history.read(tmp_path, "week")) == 3
    History(tmp_path, "off").put("x", "y")
    assert not (tmp_path / history.FILE).exists()


def test_the_answer_is_said(commands):
    told = []
    commands.aloud = told.append
    said(commands, "Find the newest invoice.")
    commands.server.told = {"status": "success", "message": "It is\non the desktop."}
    until(lambda: told)
    assert told == ["It is on the desktop."]


def test_words_do_not_flash_up_while_live():
    words = Words(DICTATION)
    assert [words.begun(text) for text in ("send", "Send the", "Hello. new", "Hello. new thing", "stop listen")] == ["", "Send the", "Hello.", "Hello. new thing", ""]


def tap_dictation(one):
    key(one, "dictate"), key(one, "up")


def test_dictation_stays_open_until_the_word(make):
    board = FakeKeyboard()
    one = make(Saying("One.", "Two.", "Undo.", "Send.", "Stop listening.", "Not this."), dictation=Dictation(board, words=DICTATION))
    tap_dictation(one)
    until(lambda: one.shown and one.shown[-1].state == "done", 12)
    assert board.text == "One. " and board.did.count([0x0D]) == 1 and one.mic.opened == one.mic.closed == 1 and one.texts == []
    assert not one.listening or until(lambda: not one.listening) is None


@pytest.mark.parametrize("by, more", [("cancel", 0), ("dictate", 0), ("down", 1)])
def test_dictation_ends_by_key_and_keeps_what_was_said(make, by, more):
    board = FakeKeyboard()
    one = make(Saying("One.", "Two."), dictation=Dictation(board, words=DICTATION))
    tap_dictation(one)
    until(lambda: board.text == "One. Two. ")
    time.sleep(0.4)
    assert one.listening                                    # nothing more is said, and it goes on
    key(one, by), key(one, "up")
    until(lambda: one.mic.closed == 1)
    if more:                                                # the other shortcut begins its own turn
        until(lambda: one.mic.opened == 2), key(one, "cancel")
    until(lambda: not one.listening)
    assert board.text == "One. Two. "


def test_esc_keeps_the_phrase_that_is_being_said(make):
    board = FakeKeyboard()
    one = make(Saying("One."), dictation=Dictation(board))
    tap_dictation(one), time.sleep(0.32), key(one, "cancel")
    until(lambda: one.shown[-1].state == "done")
    assert board.text == "One. "


def test_dictation_ends_after_quiet(make, monkeypatch):
    monkeypatch.setattr("autocua_voice.listener.NOTHING_SAID", 1.5)
    board = FakeKeyboard()
    one = make(Saying("One."), dictation=Dictation(board), stays=1.0)
    tap_dictation(one)
    until(lambda: one.shown and one.shown[-1].state == "done")
    assert board.text == "One. " and one.mic.closed == 1
    one = make(Saying(), dictation=Dictation(board), stays=0.2)         # nothing said at all: a bit more time
    began = time.monotonic()
    tap_dictation(one)
    until(lambda: one.shown and one.shown[-1].state == "nothing")
    assert time.monotonic() - began > 1.2


def test_a_word_alone_does_not_wait_for_a_sentence_end(make, monkeypatch):
    monkeypatch.setattr(FakeSession, "turn_over", property(lambda self: False, lambda self, value: None), raising=False)
    board = FakeKeyboard()
    one = make(Saying("Send..."), dictation=Dictation(board, words=DICTATION))
    tap_dictation(one)
    until(lambda: [0x0D] in board.did, 2)
    key(one, "cancel")


def test_long_quiet_does_not_pile_up(make, monkeypatch):
    monkeypatch.setattr("autocua_voice.listener.IDLE_KEEPS", (0.3, 0.1))
    monkeypatch.setattr("autocua_voice.listener.IDLE", 0.3)
    board, hears = FakeKeyboard(), Saying("", "", "", "One.")
    one = make(hears, dictation=Dictation(board))
    tap_dictation(one)
    until(lambda: board.text == "One. ")
    assert any(s.idle for s in one.shown)
    key(one, "cancel")


def test_the_agents_can_be_stopped_while_dictating(make):
    board = FakeKeyboard()
    one = make(Saying("Stop all agents.", "Stop it."), dictation=Dictation(board), urgent=is_stop)
    tap_dictation(one)
    until(lambda: board.text)
    key(one, "cancel"), until(lambda: not one.listening)
    assert one.texts == ["Stop all agents."] and one.hows == ["anyone"] and board.text == "Stop it. "


# ---- which language it is

class OneLanguage:
    """A recognizer whose sessions always hear the same."""
    def __init__(self, language, text, after=0.2):
        self.language, self.text, self.after, self.made = language, text, after, []

    def session(self):
        made = FakeSession()
        made.language, made.over = self.language, False
        made.words = [{"text": word, "start": 0.2 * i, "end": 0.2 * i + 0.2} for i, word in enumerate(self.text.split())]

        def push(sound):
            made.n += len(sound)
            if self.text and made.n > self.after * RATE:
                made.open = self.text

        def finish(wanted=None):
            made.final, made.open = made.final or made.open, ""
            return made.final
        made.push, made.finish, made.close = push, finish, lambda: setattr(made, "over", True)
        self.made.append(made)
        return made


def languages(shares, en="Send.", bn="সেন্ট"):
    made = object.__new__(Languages)
    made.of, made.last, made.asked = {"en": OneLanguage("en", en), "bn": OneLanguage("bn", bn)}, "en", []

    class Detector:
        def look(self, sound):
            made.asked.append(len(sound) / RATE)
            given = shares[min(len(made.asked), len(shares)) - 1]
            return ({"en": given, "bn": 1 - given}, 1.0) if given is not None else ({}, 0.0)

        def speaks(self, sound):
            return bool(np.abs(sound).max() > 0.1)
    made.detector = Detector()
    return made


def hear(session, seconds, loud=0.5):
    for _ in range(round(seconds / 0.04)):
        session.push(np.full(640, loud, np.float32))


def test_bengali_sleeps_until_there_is_sound_and_ends_at_a_pause():
    of = languages([0.02], en="", bn="আমি ভালো আছি")
    one = of.session()
    hear(one, 5, 0.0)
    bengali = of.of["bn"].made[0]
    assert bengali.n == 0 and not one.rests
    hear(one, 0.04)
    assert bengali.n == Either.HELD * RATE                  # with what came just before
    hear(one, 1.5)
    assert one.text and not one.rests
    hear(one, 1.4, 0.0)
    assert one.rests and one.finish() == "আমি ভালো আছি" and one.words[0]["start"] == pytest.approx(5.04 - Either.HELD)


def test_the_language_is_told_apart():
    of = languages([0.02], en="ah me", bn="আমি ভালো আছি")
    one = of.session()
    hear(one, 0.6)
    assert isinstance(one, Either) and one.text == ""       # not known yet: nothing in the wrong letters
    hear(one, 1)
    assert one.text == "আমি ভালো আছি" and one.language == "bn"
    hear(one, 3)
    assert of.of["en"].made[0].over and not of.of["bn"].made[0].over        # it is sure: the other one ends
    assert one.finish() == "আমি ভালো আছি" and of.last == "bn"


def test_when_it_is_not_clear_the_last_language_counts():
    of = languages([0.45], en="hello", bn="হ্যালো")
    assert of.session().finish() == ""
    for last, text in (("en", "hello"), ("bn", "হ্যালো")):
        of.last = last
        one = of.session()
        hear(one, 1)
        assert one.finish() == text and of.last == last
    of = languages([None], en="", bn="হ্যালো")
    one = of.session()
    hear(one, 1)
    assert one.finish() == "হ্যালো"                          # the only one that heard something


def test_a_short_command_counts_in_any_language():
    wanted = Words(DICTATION).find
    of = languages([0.05])
    one = of.session()
    hear(one, 0.8)
    assert one.finish(wanted) == "Send." and of.last == "en"
    one = of.session()
    hear(one, 0.8)
    assert one.finish() == "সেন্ট"


def test_another_language_after_the_wake_word():
    of = languages([0.05], en="Hey computer crow", bn="ক্রোম খোলো")
    woken = of.of["en"].session()
    hear(woken, 1)
    ends = wake_end(woken.words, "hey computer")
    one = of.after_wake(woken, [np.zeros(RATE, np.float32)], ends)
    assert ends == pytest.approx(0.4)
    hear(one, 1.5)
    assert one.bare and one.finish() == "ক্রোম খোলো" and one.words[0]["start"] == pytest.approx(0.4)


def test_bengali_letters_stay_whole():
    assert plain("পাঠাও।") == "পাঠাও" and plain("ব\u09a1\u09bc") == plain("ব\u09dc") and is_stop("থামো!") and is_stop("সব বন্ধ করো।")
    assert kind_of("বাতিল করো।") == "cancel" and kind_of("ফাইলটা খুঁজে দাও।") == "task" and not is_stop("গান বন্ধ করো।")
    own = checked([one("গান চালাও", "keys", "Play"), one("* খুঁজে দাও", "open", "https://a.b/?q=*")])
    assert find(own, "গান চালাও।").what == "Play" and find(own, "লাল জুতা খুঁজে দাও।").what.startswith("https://a.b/?q=%E0")
    assert after_wake("হ্যালো কম্পিউটার, ক্রোম খোলো।", "হ্যালো কম্পিউটার") == "ক্রোম খোলো।"


def test_a_task_in_other_letters_is_asked_about(commands):
    assert commands.question("টমকে ইমেইল পাঠিয়ে দাও।") and not commands.question("থামো।")


def test_without_the_other_models_it_is_english(tmp_path, monkeypatch):
    class Known:
        def __init__(self, folder, language, threads):
            self.language = language
    monkeypatch.setattr("autocua_voice.recognizer.Recognizer", Known)
    made = Languages(tmp_path)
    assert list(made.of) == ["en"] and "setup" in made.note


# ---- the sounds

def test_sounds_at_the_start_and_the_end(make):
    told = []
    one = make(cue=told.append)
    key(one, "down"), until(lambda: told == [True])
    key(one, "cancel"), until(lambda: not one.listening)
    assert told == [True, False]
    tap(one), until(lambda: one.texts)
    assert told == [True, False] * 2
    key(one, "down"), until(lambda: len(told) == 5)
    works, one.mic.open = one.mic.open, lambda give: (_ for _ in ()).throw(RuntimeError("unplugged"))
    key(one, "cancel"), until(lambda: not one.listening)
    tap(one), until(lambda: one.shown[-1].state == "error")
    assert told == [True, False] * 3            # none for a microphone that did not open
    one.mic.open = works


def test_sounds_of_a_dictation(make):
    told, board = [], FakeKeyboard()
    one = make(Saying("One.", "Two."), dictation=Dictation(board), cue=told.append)
    tap_dictation(one), until(lambda: board.text == "One. Two. ")
    assert told == [True]                       # once, not for each phrase
    key(one, "cancel"), until(lambda: not one.listening)
    assert told == [True, False]


def test_sounds_when_a_turn_fails(make):
    told = []
    one = make(cue=told.append)
    one._hear = lambda *_: 1 / 0
    tap(one), until(lambda: one.shown and one.shown[-1].state == "error")
    until(lambda: told == [True, False])


def test_sounds_are_short_and_soft():
    from autocua_voice.sounds import _made

    with wave.open(io.BytesIO(_made(587.33, 880.0))) as file:
        assert file.getnframes() / file.getframerate() < 0.3
        sound = np.frombuffer(file.readframes(file.getnframes()), np.int16) / 32768
    assert 0.05 < abs(sound).max() < 0.2 and abs(sound[0]) < 0.001 and abs(sound[-1]) < 0.001


# ---- the glow

def test_glow():
    from autocua_voice.glow import Glow

    made = Glow("strong")
    made.moves = True
    try:
        made.start((0, 0, 640, 400), "dictation")
        sums = []
        for level in (0.0, 0.3):
            made.hear(level)
            for _ in range(40):
                made.step()
            sums.append([int((edge.pixels >> 24).sum()) for edge in made.edges])
        assert all(loud > quiet > 0 for quiet, loud in zip(*sums))
        bottom = next(edge for edge in made.edges if edge.side == "bottom").pixels
        assert bottom[-1, 320] >> 24 > bottom[0, 320] >> 24                             # brightest at the edge
        assert all(((bottom >> at & 255) <= bottom >> 24).all() for at in (0, 8, 16))   # premultiplied
        made.stop()
        for _ in range(12):
            made.step()
        assert not made.on
    finally:
        made.close()


def test_two_shortcuts():
    told = []
    keys = Keys(lambda what, at: told.append(what), lambda: False, dictate=Shortcut("Ctrl+Alt+D"))
    press(keys, CTRL), press(keys, ALT)
    assert press(keys, 0x44) and not press(keys, SPACE) and press(keys, 0x44, down=False)
    assert told == ["dictate", "up"]
    assert keys.free() == {CTRL, ALT} and not keys.free() and not keys.modifiers()
    keys.held = lambda key: False                           # Windows was told so, but they are still down
    assert press(keys, 0x44) and press(keys, 0x44, down=False)
    press(keys, CTRL, down=False), press(keys, CTRL)
    assert not press(keys, 0x44)


def test_keys_of():
    assert keys_of("ctrl + Shift+t") == [0x11, 0x10, 0x54] and keys_of("Volume  Up") == [0xAF]
    for wrong in ("", "Ctrl+", "A+B", "Foo"):
        with pytest.raises(ValueError):
            keys_of(wrong)


# ---- the voice

def test_speech_of():
    sound = np.arange(RATE, dtype=np.float32)
    words = [{"start": 0.0, "end": 0.2}, {"start": 0.25, "end": 0.3}, {"start": 0.9, "end": 1.5}]      # the first two overlap
    assert len(speech_of(sound, words)) == pytest.approx((0.38 + 0.18) * RATE, abs=2)
    assert not len(speech_of(sound, []))


def test_profile_file(tmp_path):
    with pytest.raises(NoProfile):
        Profile.load(tmp_path)
    voices = np.eye(8, 512, dtype=np.float32)
    Profile(voices, "Mic").save(tmp_path)
    assert Profile.load(tmp_path).mic == "Mic" and np.allclose(Profile.load(tmp_path).voices, voices)
    for damaged in ("", "{}", "[]", '{"mic": "", "voices": []}', '{"mic": "", "voices": [[NaN], [1], [1]]}'):
        (tmp_path / PROFILE).write_text(damaged)
        with pytest.raises(RuntimeError) as told:
            Profile.load(tmp_path)
        assert not isinstance(told.value, NoProfile)        # that would let every voice through


def test_alike():
    assert alike(SENTENCES[0], "open chrome and look for tomorrows weather in my city") == 1
    assert max(alike(a, b) for a in SENTENCES for b in SENTENCES if a != b) < 0.5


class FakeSpeaker:
    """The voice is written in the first sample."""
    def voice(self, speech):
        return np.eye(1, 4, int(speech[0]), dtype=np.float32)[0]


def reader(*said):
    """Reads the sentences in order; `said` replaces what is heard first: (text, voice, seconds)."""
    said, told = list(said), []

    def tell(what, **facts):
        told.append(SAYS[what].format(**facts))

    def listen():
        sentence = next(line for line in reversed(told) if "Read aloud" in line).split("\n   ")[1]
        text, voice, seconds = said.pop(0) if said else (sentence, 0, 2)
        return sentence if text is None else text, np.full(int(seconds * RATE), voice, np.float32)
    return listen, tell, told


def test_enroll_asks_again():
    listen, tell, told = reader(("", 0, 0), ("something else entirely", 0, 2), (None, 0, 0.5))
    assert len(enroll(FakeSpeaker(), listen, tell, "Mic").voices) == 8
    assert sum("Once more" in line for line in told) == 3


def test_enroll_reads_the_odd_one_again():
    listen, tell, told = reader((None, 3, 2))
    assert not enroll(FakeSpeaker(), listen, tell, "Mic").voices[:, 3].any()
    assert sum("1 of 8" in line for line in told) == 2


def test_enroll_gives_up():
    with pytest.raises(NotEnrolled):
        enroll(FakeSpeaker(), *reader(*[("", 0, 0)] * 4)[:2], "Mic")
    with pytest.raises(NotEnrolled):
        enroll(FakeSpeaker(), *reader(*[(None, i % 4, 2) for i in range(8)])[:2], "Mic")


def test_join():
    assert join([{"text": "a"}, {"text": "b"}, {"text": "c", "join": True}]) == "a bc"


def test_the_microphone_has_com_on_any_thread(monkeypatch):
    """Without it WASAPI does not start, except on the thread that imported PortAudio."""
    sd = pytest.importorskip("sounddevice")
    import ctypes

    from autocua_voice import mic as module

    kinds = []

    class Stream:
        def __init__(self, **given): pass
        def close(self): pass
        def start(self):
            kinds.append(ctypes.windll.ole32.CoGetApartmentType(ctypes.byref(ctypes.c_int()), ctypes.byref(ctypes.c_int())))
    monkeypatch.setattr(module, "choose", lambda name: (0, "M"))
    monkeypatch.setattr(sd, "InputStream", Stream)
    one = threading.Thread(target=lambda: module.Mic().open(lambda sound: None))
    one.start(), one.join()
    assert kinds == [0]


def test_a_microphone_that_does_not_open_is_told_plainly(monkeypatch):
    sd = pytest.importorskip("sounddevice")
    from autocua_voice import mic as module

    def fails(**given):
        raise sd.PortAudioError("Error starting stream", -9999, (3, 0, "WdmSyncIoctl"))
    monkeypatch.setattr(module, "choose", lambda name: (0, "Camo"))
    monkeypatch.setattr(sd, "InputStream", fails)
    with pytest.raises(RuntimeError, match="Camo could not be opened"):
        module.Mic().open(lambda sound: None)


# ---- with TinyASR

needs_model = pytest.mark.skipif(not (data_folder() / "tinyasr.dll").is_file(), reason="python -m autocua_voice setup")
SENTENCE = "Open Chrome and search for the weather tomorrow."


@pytest.fixture(scope="module")
def recognizer():
    made = Languages(data_folder(), "en")
    yield made
    made.close()


def say(path, *texts, voice=0):
    """One of Windows' own voices says them."""
    files = [path / f"{voice}_{i}.wav" for i in range(len(texts))]
    speak = "\n".join(f"""$s.SetOutputToWaveFile('{file}', $f); $s.Speak("{text}")""" for file, text in zip(files, texts))
    subprocess.run(["powershell", "-NoProfile", "-Command", f"""Add-Type -AssemblyName System.Speech
        $s = New-Object System.Speech.Synthesis.SpeechSynthesizer
        $f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, 'Sixteen', 'Mono')
        $s.SelectVoice($s.GetInstalledVoices()[{voice}].VoiceInfo.Name)
        {speak}
        $s.Dispose()"""], check=True, timeout=60)
    sounds = []
    for one in files:
        with wave.open(str(one)) as file:
            sounds.append(np.frombuffer(file.readframes(file.getnframes()), np.int16).astype(np.float32) / 32768)
    return sounds


@pytest.fixture(scope="module")
def speech(tmp_path_factory):
    return say(tmp_path_factory.mktemp("speech"), SENTENCE)[0]


@needs_model
def test_real_speech_tapped(make, recognizer, speech):
    one = make(recognizer, FakeMic(speech))
    key(one, "down"), key(one, "up")
    until(lambda: one.texts, 12)
    assert one.texts == [SENTENCE]
    assert any(s.state == "listening" and (s.final or s.open) for s in one.shown)       # it was seen while spoken


@needs_model
@pytest.mark.parametrize("said", [True, False])
def test_real_start_sound_in_the_microphone(recognizer, speech, said):
    """The microphone hears the start sound from the speakers: it is no word, and hides none."""
    from autocua_voice.sounds import Sounds

    with wave.open(io.BytesIO(Sounds()._on)) as file:
        cue = np.frombuffer(file.readframes(file.getnframes()), np.int16).astype(np.float32) / 32768
        cue = np.interp(np.arange(0, len(cue), file.getframerate() / RATE), np.arange(len(cue)), cue).astype(np.float32)
    sound = np.concatenate([speech if said else speech[:0], np.zeros(2 * RATE, np.float32)])
    sound[1600:1600 + len(cue)] += cue
    session = recognizer.session()
    session.push(sound)
    assert session.finish() == (SENTENCE if said else "")
    session.close()


@pytest.fixture(scope="module")
def woken(tmp_path_factory):
    quiet = np.zeros(int(1.5 * RATE), np.float32)
    said = say(tmp_path_factory.mktemp("woken"), "The computer is slow today.", "Hey computer, open Chrome.")
    return np.concatenate([quiet, said[0], quiet, said[1]])


@needs_model
def test_real_wake_word(make, recognizer, woken):
    one = make(recognizer, FakeMic(woken), wake="hey computer")
    until(lambda: one.texts, 20)
    assert [text.strip(".!") for text in one.texts] == ["open Chrome"] and one.hows == ["unchecked"]


@needs_model
@pytest.mark.parametrize("live", [False, True])
def test_real_dictation(make, recognizer, speech, live):
    board, seen = FakeKeyboard(), []
    kept, board.type = board.type, lambda text: (kept(text), seen.append(board.text))
    one = make(recognizer, FakeMic(speech), dictation=Dictation(board, live=live))
    key(one, "dictate"), time.sleep(len(speech) / RATE + 0.3), key(one, "up")
    until(lambda: one.shown[-1].state == "done", 12)
    assert board.text == SENTENCE + " " and (len(seen) > 1) == live


@needs_model
def test_real_silence(recognizer):
    session = recognizer.session()
    session.push(np.zeros(3 * RATE, np.float32))
    assert session.finish() == "" and session.finish() == ""


@needs_model
def test_language_it_does_not_have():
    recognizer = Recognizer(data_folder())
    recognizer.language = "bn"
    try:
        with pytest.raises(RecognizerError):
            recognizer.session()
    finally:
        recognizer.close()


needs_all = pytest.mark.skipif(not all((data_folder() / name).is_file() for name in ("tinyasr.dll", "asr-bn.tzf", "lid.bin")),
                               reason="python -m autocua_voice setup --models")


@needs_all
def test_real_english_is_told_from_bengali(make, speech, woken):
    both = Languages(data_folder())
    try:
        both.last = "bn"
        one = make(both, FakeMic(speech))
        tap(one), until(lambda: one.texts, 12)
        first = one
        assert one.texts == [SENTENCE] and both.last == "en"
        one = make(both, FakeMic(woken), wake="hey computer")
        until(lambda: one.texts, 20)
        first.stop(), one.stop()
        assert [text.strip(".!") for text in one.texts] == ["open Chrome"]
    finally:
        both.close()


@needs_all
def test_real_words(make, tmp_path):
    """Said with pauses, through all of it."""
    quiet = np.zeros(int(1.6 * RATE), np.float32)
    said = say(tmp_path, "Hello, how are you today?", "Undo.", "I will be there at five.", "Send.", "Stop listening.")
    both, board = Languages(data_folder()), FakeKeyboard()
    try:
        one = make(both, FakeMic(np.concatenate([part for sound in said for part in (sound, quiet)])), dictation=Dictation(board, live=True, words=DICTATION))
        tap_dictation(one)
        until(lambda: one.shown and one.shown[-1].state == "done", 30)
        one.stop()
        assert board.text.startswith("I will be there") and board.text.count(".") == 1 and board.did.count([0x0D]) == 1
    finally:
        both.close()


def test_without_the_dll(tmp_path):
    with pytest.raises(RecognizerError, match="setup"):
        Recognizer(tmp_path)


@pytest.mark.skipif(not (data_folder() / MODEL).is_file(), reason="python -m autocua_voice setup")
def test_real_voices(tmp_path):
    pytest.importorskip("sherpa_onnx")
    try:
        first, second = say(tmp_path, *SENTENCES, SENTENCE), say(tmp_path, SENTENCE, voice=1)
    except subprocess.CalledProcessError:
        pytest.skip("Windows has one voice only")
    speaker = Speaker(data_folder())
    profile = Profile(np.array([speaker.voice(sound) for sound in first[:-1]]))
    assert profile.odd() == []
    mine, theirs = first[-1], second[0]
    assert profile.check(speaker, mine).you and not profile.check(speaker, theirs).you
    assert not profile.check(speaker, np.concatenate([mine, theirs])).you       # someone else goes on
    assert not profile.check(speaker, mine[:0]).you


def test_a_download_that_fails_is_told():
    from autocua_voice import setup

    for url in ("https://127.0.0.1:9/model.onnx", "http://127.0.0.1:9/model.onnx"):         # nobody there; not https
        with pytest.raises(RuntimeError, match="model.onnx could not be fetched"):
            setup._fetch(url)


def test_a_wrong_model_is_not_kept(tmp_path, monkeypatch):
    from autocua_voice import setup

    monkeypatch.setattr(setup, "_fetch", lambda url: b"something else")
    with pytest.raises(RuntimeError, match="not the file"):
        setup._speaker(tmp_path)
    assert not list(tmp_path.iterdir())


def test_a_command_starts_dictation():
    own = checked([{"say": "take a note", "do": "dictate", "what": "ignored"}])
    assert own == [{"say": "take a note", "do": "dictate", "what": "", "ask": False}]
    shown, started = [], []
    made = Commands(FakeServer(), APPS, shown.append, own=own, dictate=lambda: started.append(True))
    made.start()
    made.take("Take a note.", "you")
    until(lambda: started)
    made.close()
    assert shown == []          # the dictation shows itself


def test_dictation_that_a_command_starts_stays_open(make):
    board = FakeKeyboard()
    one = make(Saying("One.", "Stop listening."), dictation=Dictation(board, words=DICTATION))
    one.start_dictation()
    until(lambda: one.shown and one.shown[-1].state == "done", 12)
    assert board.text == "One. " and one.mic.opened == one.mic.closed == 1
