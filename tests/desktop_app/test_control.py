"""The desktop app's parts and the server's tokens, without a window, a server or a tunnel. Each test has a folder of its own."""
import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

pytest.importorskip("psutil")
if sys.platform != "win32":
    pytest.skip("Windows only", allow_module_level=True)

from autocua_desktop import autostart, connect
from autocua_desktop.api import Api
from autocua_desktop.home import Home
from autocua_desktop.server import Server, Trouble
from autocua_desktop.tunnel import Tunnel, _points_to
from autocua_desktop.watch import Keeper, Watch
from autocua_mcp import tokens


@pytest.fixture
def home(tmp_path, monkeypatch):
    for name in ("AUTOCUA_MCP_HOME", "AutoCua_DATA_DIR", "AutoCua_ENV_FILE"):
        monkeypatch.setenv(name, "x")       # so that what Home sets is undone after the test
        monkeypatch.delenv(name)
    return Home(tmp_path)


@pytest.fixture
def api(home):
    server = Server(home)
    tunnel = Tunnel(home, server)
    return Api(home, server, tunnel, Watch(home, server, tunnel, lambda *_: None))


# ---- tokens

def gate(home, main="m" * 43):
    home.set_env({tokens.MAIN_NAME: main})
    return tokens.Gatekeeper(home.data, main, home.env_file)


def test_a_named_token_counts_until_it_is_revoked(home):
    keeper = gate(home)
    token, row = tokens.create(home.data, " Claude  laptop ")
    assert row["name"] == "Claude laptop" and keeper.whose(token) == row["id"]
    assert keeper.whose("m" * 43) == "main" and keeper.whose("wrong") is None and keeper.whose("") is None
    assert keeper.refused == 2
    assert tokens.revoke(home.data, row["id"]) and not tokens.revoke(home.data, row["id"])
    assert keeper.whose(token) is None


def test_tokens_are_not_kept(home):
    token, _ = tokens.create(home.data, "a")
    kept = (tokens.folder(home.data) / "tokens.json").read_text()
    assert token not in kept and token[5:] not in kept
    assert "hash" not in json.dumps(tokens.listed(home.data))


def test_an_expired_token_does_not_count(home, monkeypatch):
    keeper = gate(home)
    token, row = tokens.create(home.data, "short", 1)
    assert keeper.whose(token) == row["id"]
    later = time.time() + 86401
    monkeypatch.setattr(tokens.time, "time", lambda: later)
    assert keeper.whose(token) is None
    assert [t["expired"] for t in tokens.listed(home.data)] == [False, True]


def test_names_and_days_are_checked(home):
    tokens.create(home.data, "a")
    for name, days in (("A", None), ("  ", None), ("b", 0), ("b", -1), ("b", 99999)):
        with pytest.raises(ValueError):
            tokens.create(home.data, name, days)


def test_a_broken_file_lets_no_named_token_in(home):
    keeper = gate(home)
    token, _ = tokens.create(home.data, "a")
    assert keeper.whose(token)
    (tokens.folder(home.data) / "tokens.json").write_text("{broken")
    assert keeper.whose(token) is None and keeper.whose("m" * 43) == "main"


def test_a_new_main_token_counts_at_once(home):
    keeper = gate(home)
    home.set_env({tokens.MAIN_NAME: "n" * 43})
    assert keeper.whose("n" * 43) == "main" and keeper.whose("m" * 43) is None
    home.env_file.write_text("")            # emptied: not open to all, and not locked out
    assert keeper.whose("") is None and keeper.whose("n" * 43) == "main"


def test_a_main_token_from_elsewhere_does_not_follow_the_file(home):
    home.set_env({tokens.MAIN_NAME: "m" * 43})
    keeper = tokens.Gatekeeper(home.data, "s" * 43, home.env_file)
    home.set_env({tokens.MAIN_NAME: "n" * 43})
    assert keeper.whose("s" * 43) == "main" and keeper.whose("n" * 43) is None


def test_when_a_token_was_used_is_told(home):
    keeper = gate(home)
    token, _ = tokens.create(home.data, "a")
    keeper.whose(token), keeper.whose(token)
    keeper.save()
    assert tokens.listed(home.data)[1]["calls"] == 2


def test_control_key_is_made_once(home):
    assert len(tokens.control_key(home.data)) > 30 and tokens.control_key(home.data) == tokens.control_key(home.data)


# ---- settings

def test_settings_are_checked_and_kept(home):
    home.set("domain", "https://My-Name.ngrok-free.app/")
    assert Home(home.folder).settings["domain"] == "my-name.ngrok-free.app"
    for name, value in (("domain", "a b"), ("domain", "--flag"), ("tunnel", "evil.exe"), ("theme", "x"), ("keep_server", "yes"), ("nothing", True)):
        with pytest.raises(ValueError):
            home.set(name, value)
    (home.own / "settings.json").write_text('{"theme": "blue", "keep_server": false}')
    assert Home(home.folder).settings["theme"] == "system" and Home(home.folder).settings["keep_server"] is False


def test_env_keeps_its_other_lines(home):
    home.env_file.write_text("# mine\nOPENAI_API_KEY=abc\nOTHER=1\n")
    home.set_key("OPENAI_API_KEY", "new")
    home.set_server("AUTOCUA_MCP_PORT", "9000")
    text = home.env_file.read_text()
    assert "# mine" in text and "OTHER=1" in text and home.env()["OPENAI_API_KEY"] == "new" and home.server_settings()["AUTOCUA_MCP_PORT"] == "9000"
    for name, value in (("PATH", "x"), ("OPENAI_API_KEY", "a\nAUTOCUA_MCP_TOKEN=x")):
        with pytest.raises(ValueError):
            home.set_key(name, value)
    for name, value in (("AUTOCUA_MCP_PORT", "80"), ("AUTOCUA_MCP_PORT", "x"), ("AUTOCUA_MCP_HOST", "evil"), ("AUTOCUA_MCP_ALLOW_UNAUTH", "1")):
        with pytest.raises(ValueError):
            home.set_server(name, value)


def test_the_servers_environment_follows_the_file(home, monkeypatch):
    monkeypatch.setenv("AUTOCUA_MCP_PORT", "1")
    monkeypatch.setenv("OPENAI_API_KEY", "old")
    monkeypatch.setenv("GROQ_API_KEY", "from the shell")
    home.env_file.write_text("OPENAI_API_KEY=new\nGROQ_API_KEY=\n")
    env = home.child_env()
    assert "OPENAI_API_KEY" not in env and "AUTOCUA_MCP_PORT" not in env and env["GROQ_API_KEY"] == "from the shell"


def test_a_changed_setting_asks_for_a_restart_but_not_a_token():
    before = tokens.settings_print({"A": "1", tokens.MAIN_NAME: "x", "B": ""})
    assert before == tokens.settings_print({"A": "1", tokens.MAIN_NAME: "y"}) != tokens.settings_print({"A": "2"})


# ---- the tunnel, the watch

def test_which_tunnel_is_the_servers():
    assert _points_to(["ngrok", "http", "8765", "--url=https://a.b"], 8765) and _points_to(["ngrok", "http", "127.0.0.1:8765"], 8765)
    assert _points_to(["cloudflared", "tunnel", "--url", "http://127.0.0.1:8765"], 8765) and _points_to(["ngrok", "http", "localhost:8765"], 8765)
    assert not _points_to(["ngrok", "http", "18765"], 8765) and not _points_to(["ngrok", "http", "10.0.0.2:8765"], 8765)


def test_no_public_address_without_a_token(api, monkeypatch):
    monkeypatch.setattr(api._server, "health", lambda *_: {"server": "autocua-mcp", "auth_required": False})
    monkeypatch.setattr(api._tunnel, "_find", lambda: None)
    monkeypatch.setattr("autocua_desktop.tunnel.spawn", lambda *_, **__: pytest.fail("started"))
    with pytest.raises(Trouble, match="no token"):
        api._tunnel.start()


def test_only_what_was_wanted_is_started_again_and_ever_more_slowly():
    keeper = Keeper()
    assert not keeper.due(False, 0)         # nobody started it here
    keeper.wanted = True
    assert not keeper.due(True, 10) and not keeper.due(False, 12) and keeper.due(False, 14.1)
    assert not keeper.due(False, 15) and keeper.due(False, 19.2)            # 5 s later
    assert not keeper.due(False, 30) and keeper.due(False, 34.3)            # 15 s
    keeper.wanted = False
    assert not keeper.due(False, 9999)


# ---- what the page asks for

def test_a_rule_is_written_and_a_broken_file_left_alone(api, home):
    assert api.rules()["rules"]["default"] == "allow"
    assert api.rule_set("tools", "shell", "ask")["rules"]["tools"]["shell"] == "ask"
    assert api.rule_set("apps", "Notepad.exe", "block")["rules"]["apps"] == {"notepad.exe": "block"}
    assert api.rule_set("apps", "NOTEPAD.EXE", "allow")["rules"]["apps"] == {"notepad.exe": "allow"}
    assert api.rule_set("apps", "notepad.exe", None)["rules"]["apps"] == {}
    for given in (("tools", "x", "ask"), ("tools", "shell", "maybe"), ("uac", "", "ask"), ("apps", "", "ask"), ("apps", "folder", "ask"), ("other", "", "allow")):
        assert not api.rule_set(*given)["ok"]
    path = home.data / "safety" / "rules.json"
    path.write_text("{broken")
    assert "bad" in api.rules() and not api.rule_set("default", "", "block")["ok"] and path.read_text() == "{broken"


def test_answers_say_what_went_wrong(api):
    assert not api.run_log("../../secret")["ok"] and not api.open("C:\\Windows")["ok"] and not api.token_revoke("x")["ok"]
    assert api.token_create("a")["ok"] and api.token_create("a") == {"ok": False, "error": "There is a token named a already."}


def test_keys_are_told_only_by_their_end(api, home):
    home.set_key("OPENAI_API_KEY", "sk-1234567890abcdWXYZ")
    assert "1234567890" not in json.dumps(api.keys()) and "WXYZ" in json.dumps(api.keys())


def test_hours_without_and_with_a_log(api, home):
    assert sum(x["calls"] for x in api.hours()["hours"]) == 0
    from AutoCua.windows.safety import log

    log.enable()
    log.write("desktop_scan", "success", source="mcp", caller="Claude")
    log.write("shell_run", "refused", source="mcp", caller="Claude")
    told = api.hours()
    assert told["hours"][-1]["calls"] == 2 and told["hours"][-1]["refused"] == 1 and told["callers"][0]["name"] == "Claude"


def test_the_page_reaches_only_public_methods(api):
    assert {n for n in vars(type(api)) if not n.startswith("_")} == {n for n in dir(api) if not n.startswith("_")}
    page = (ROOT / "autocua_desktop" / "ui" / "app.js").read_text(encoding="utf-8")
    import re

    asked = set(re.findall(r'ask\("(\w+)"', page)) | {"server_restart", "server_stop"}
    assert asked <= {n for n in dir(api) if not n.startswith("_")}
    assert "innerHTML" not in page


def test_snippets():
    found = connect.snippets("https://a.b/mcp", "tok")
    assert all("https://a.b/mcp" in s["text"] and "tok" in s["text"] for s in found.values())
    assert json.loads(found["cursor"]["text"])["mcpServers"]["autocua"]["headers"] == {"Authorization": "Bearer tok"}


def test_autostart_names_files_that_exist():
    program, script = autostart._program()
    assert os.path.isfile(program) and os.path.isfile(script) and autostart.ICON.is_file()
    assert autostart.command().endswith("--hidden")


def test_no_agent_acts_in_the_apps_window():
    import tkinter

    from AutoCua.windows.safety import guard

    root = tkinter.Tk()
    root.withdraw()
    hwnd = guard._user32.GetAncestor(root.winfo_id(), 2)
    import ctypes

    prop = ctypes.WinDLL("user32")
    prop.SetPropW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_void_p]
    assert guard.exe_of(hwnd)
    prop.SetPropW(hwnd, guard.CONTROL, 1)
    try:
        with pytest.raises(guard.Refused):
            guard.exe_of(hwnd)
    finally:
        root.destroy()


def test_the_window_and_the_guard_agree_on_the_name():
    from AutoCua.windows.safety import guard
    from autocua_desktop.app import CONTROL

    assert CONTROL == guard.CONTROL


# ---- voice

@pytest.fixture
def voice(api):
    return api._watch.voice


def fake(voice, monkeypatch, code):
    """Voice is installed, and what it runs is this code."""
    from autocua_desktop import voice as module

    for name in module._NEEDS:
        voice.folder.mkdir(parents=True, exist_ok=True)
        (voice.folder / name).touch()
    monkeypatch.setattr(type(voice), "python", property(lambda self: Path(sys.executable)))
    quit_event = f"Local\\AutoCuaVoice-quit-test-{os.getpid()}"         # the real one would end the user's own voice
    monkeypatch.setattr(module.config, "QUIT", quit_event)
    code = code.replace("config.QUIT", repr(quit_event))
    monkeypatch.setattr(voice, "_command", lambda *given, python=None: {
        "args": [sys.executable, "-c", code, *given], "env": {**os.environ, "PYTHONPATH": str(ROOT)}, "cwd": str(voice.folder)})


RUNS = """
import os, sys, ctypes, psutil
from pathlib import Path
from autocua_voice import config
k = ctypes.WinDLL("kernel32"); k.CreateEventW.restype = ctypes.c_void_p
event = k.CreateEventW(None, False, False, config.QUIT)
config.write(Path(config.RUNNING), {"pid": os.getpid(), "created": psutil.Process().create_time(), "mic": "M", "shortcut": config.load(Path("."))["shortcut"], "taken": False})
k.WaitForSingleObject(ctypes.c_void_p(event), 20000)
"""


def until(check, most=10):
    end = time.monotonic() + most
    while not check():
        assert time.monotonic() < end, "it did not happen in time"
        time.sleep(0.05)


def test_voice_settings_are_checked_and_kept(api, voice):
    assert api.voice_set("mic", " Camo ")["ok"] and api.voice_set("shortcut", "alt+ctrl+f9")["ok"] and api.voice_set("strictness", "strict")["ok"]
    now = api.state()["voice"]["settings"]
    assert (now["mic"], now["shortcut"], now["strictness"], now["provider"]) == ("Camo", "Ctrl+Alt+F9", "strict", "anthropic")
    for name, value in (("shortcut", "A"), ("strictness", "none"), ("mode", "x"), ("accept_programs", "yes"), ("model", "a\nb"), ("wake_word", "hey"), ("dictate_shortcut", "Ctrl+Alt+F9"), ("commands", [{"say": "stop", "do": "keys", "what": "F5"}]), ("mic", 3), ("other", "x")):
        assert not api.voice_set(name, value)["ok"], name
    assert api.voice_model("openai", "gpt-x")["ok"] and voice.look()["settings"]["model"] == "gpt-x" and not api.voice_model("x", "y")["ok"]
    (voice.folder / "settings.json").write_text('{"model": 5, "mode": "browser", "x": 1}')
    now = voice.look()["settings"]
    assert now["model"] == "" and now["commands"] == [] and now["mode"] == "browser" and "x" not in now


def test_voice_that_is_not_installed(api, voice):
    assert voice.look()["state"] == "off" and not voice.look()["installed"]
    for call in (api.voice_start, api.voice_enroll, api.voice_mics, api.voice_level):
        assert call()["error"] == "Install Voice first."
    assert api.voice_stop()["ok"] and api.voice_forget()["ok"] and api.voice_cancel()["ok"]


def test_voice_runs_restarts_with_a_change_and_ends(api, voice, monkeypatch):
    fake(voice, monkeypatch, RUNS)
    try:
        assert api.voice_start()["ok"] and api.state()["voice"]["state"] == "on"
        first = voice._running()["pid"]
        assert api.voice_start()["ok"] and voice._running()["pid"] == first
        api.voice_set("mic", ""), api.voice_set("mode", "computer use")         # as it was
        assert voice._running()["pid"] == first
        assert api.voice_set("shortcut", "Ctrl+Alt+F9")["ok"]
        assert voice._running()["pid"] != first and api.state()["voice"]["running"]["shortcut"] == "Ctrl+Alt+F9"
    finally:
        began = time.monotonic()
        assert api.voice_stop()["ok"]
    assert voice.look()["state"] == "off" and time.monotonic() - began < 4        # told, not killed


def test_why_voice_did_not_start_is_told(api, voice, monkeypatch):
    fake(voice, monkeypatch, "import sys; sys.exit('No microphone')")
    assert api.voice_start()["error"] == "No microphone"


def test_a_running_file_of_a_dead_process_does_not_count(voice):
    voice.folder.mkdir(parents=True)
    for told in ('{"pid": 4, "created": 1}', "{", "{}", json.dumps({"pid": os.getpid(), "created": 1})):
        (voice.folder / "running.json").write_text(told)
        assert voice.look()["state"] == "off"


def test_enrolling_is_followed(api, voice, monkeypatch):
    fake(voice, monkeypatch, """
import json, sys, time
for told in ({"what": "read", "number": 1, "of": 8, "sentence": "A b."}, {"what": "other", "heard": "C."}): print(json.dumps(told), flush=True)
time.sleep(1); sys.exit("No sound from X" if "enroll" not in sys.argv else 0)""")
    assert api.voice_enroll()["ok"]
    until(lambda: voice.work.get("last"))
    assert api.voice_work()["work"] == {"kind": "enroll", "state": "going", "number": 1, "of": 8, "sentence": "A b.", "last": "other", "heard": "C."}
    for call in (api.voice_enroll, api.voice_start, lambda: api.voice_set("mic", "x"), api.voice_forget):
        assert "Wait until" in call()["error"]
    until(lambda: voice.work["state"] != "going")
    assert voice.work["state"] == "done"


def test_enrolling_that_fails_or_is_cancelled(api, voice, monkeypatch):
    fake(voice, monkeypatch, "import sys; sys.exit('No sound from X')")
    api.voice_enroll(), until(lambda: voice.work["state"] != "going")
    assert voice.work["state"] == "failed" and voice.work["error"] == "No sound from X"
    fake(voice, monkeypatch, "import time; time.sleep(30)")
    api.voice_enroll(), api.voice_cancel()
    assert voice.work["state"] == "cancelled"
    until(lambda: voice._child.poll() is not None)
    assert "error" not in voice.work


def test_voice_comes_back_after_enrolling(api, voice, monkeypatch):
    fake(voice, monkeypatch, "import sys\nif 'enroll' in sys.argv: sys.exit()\n" + RUNS)
    api.voice_start()
    first = voice._running()["pid"]
    try:
        assert api.voice_enroll()["ok"]
        until(lambda: (now := voice._running()) and now["pid"] != first)
    finally:
        until(lambda: voice._running()), api.voice_stop()


def test_voice_knows_who_is_enrolled(api, voice):
    voice.folder.mkdir(parents=True)
    path = voice.folder / "my_voice.json"
    path.write_text('{"mic": "M", "made": "2026-12-24", "voices": [[1]]}')
    assert voice.look()["enrolled"] == {"mic": "M", "made": "2026-12-24"}
    assert api.voice_forget()["ok"] and voice.look()["enrolled"] is None and not path.exists()
    path.write_text("{")
    assert voice.look()["enrolled"]["bad"]


def test_voice_texts_and_new_settings(api, voice):
    from autocua_voice import config, history

    history.History(voice.folder, "day").put("Hello there.", "chat")
    assert api.voice_texts()["texts"][0]["text"] == "Hello there."
    assert api.voice_set("dictate_names", [{"say": "auto cua", "write": "AutoCua"}])["ok"] and not api.voice_set("dictate_signs", [{"say": "", "write": ","}])["ok"]
    assert api.voice_set("dictate_programs", [])["ok"] and voice.look()["usual"]["dictate_programs"] == config.DEFAULTS["dictate_programs"]
    assert api.voice_forget_texts()["ok"] and api.voice_texts()["texts"] == []
    history.History(voice.folder, "day").put("Hello there.", "chat")
    assert api.voice_set("history", "off")["ok"] and not (voice.folder / history.FILE).exists()


def test_a_model_rewrites_a_text(monkeypatch):
    """With a provider that is a stub: a checkout would build AutoCua's Rust for the real one."""
    import types

    from autocua_mcp import control

    asked, answers = [], ["<text>\nHello, Tom.\n</text>", [{"type": "text", "text": "In parts."}], None]

    class Provider:
        def send_request(self, messages, model):
            asked.append((messages, model))
            return {"choices": [{"message": {"content": answers.pop(0)}}]}
    manager = types.SimpleNamespace(resolve_model_info=lambda provider, model: {"api_name": "real-" + model},
                                    build_provider=lambda provider, model, info, tools, max_tokens: tools is None and Provider())
    monkeypatch.setitem(sys.modules, "AutoCua.llm_provider", types.SimpleNamespace(llm_manager=manager))
    monkeypatch.setattr(control, "ENV_FILE", Path("none"))
    given = {"text": "hello tom", "instructions": "Correct it.", "provider": "ollama", "model": "m"}
    assert control._rewrite(given) == {"text": "Hello, Tom."} and control._rewrite(given) == {"text": "In parts."}
    (system, user), model = asked[0]
    assert model == "real-m" and "Correct it." in system["content"] and "hello tom" in user["content"]
    with pytest.raises(RuntimeError, match="no text"):
        control._rewrite(given)
    for wrong in ({"text": " "}, {"instructions": ""}, {"provider": "x"}):
        with pytest.raises(ValueError):
            control._rewrite({**given, **wrong})
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="OPENAI_API_KEY"):
        control._rewrite({**given, "provider": "openai"})
