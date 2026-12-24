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
