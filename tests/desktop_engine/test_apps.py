"""What desktop_launch asks the user's rules before it starts something, and an agent's question. Nothing is started or shown."""
import os
import sys
import time

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
WINDOWS = os.environ.get("SystemRoot", r"C:\Windows")


@pytest.fixture
def apps(tmp_path, monkeypatch):
    os.environ.setdefault("AutoCua_DATA_DIR", str(tmp_path / "server"))
    from autocua_mcp import apps
    from AutoCua.windows.safety import approval, state
    monkeypatch.setenv("AutoCua_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(state, "_seen", (0.0, None, False))
    monkeypatch.setattr(approval, "ask", lambda what: pytest.fail("the user was asked"))
    return apps


def write(**told):
    from AutoCua.windows.safety import rules, state
    state.write_json(rules.path(), told)


def blocked(apps, target, args=""):
    from AutoCua.windows.safety import Refused
    try:
        apps._ask_rules(str(target), args)
    except Refused:
        return True
    return False


def shortcut(path, to, args=""):
    import pythoncom
    from win32com.shell import shell
    pythoncom.CoInitialize()
    link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink)
    link.SetPath(to)
    link.SetArguments(args)
    link.QueryInterface(pythoncom.IID_IPersistFile).Save(str(path), 0)
    return path


def test_what_runs_commands_counts_as_the_shell(apps, tmp_path):
    write(tools={"shell": "block"})
    cmd, pad = (os.path.join(WINDOWS, "System32", name) for name in ("cmd.exe", "notepad.exe"))
    script = tmp_path / "a b.vbs"
    script.write_text("")
    batch = tmp_path / "a b.bat"
    batch.write_text("")
    for target in (cmd, script, batch, shortcut(tmp_path / "c.lnk", cmd, "/c dir"), shortcut(tmp_path / "b.lnk", str(batch))):
        assert blocked(apps, target), target
    for target in (pad, tmp_path, shortcut(tmp_path / "p.lnk", pad), shortcut(tmp_path / "f.lnk", str(tmp_path))):
        assert not blocked(apps, target), target


def test_a_blocked_program_opens_no_file_either(apps, tmp_path):
    text = tmp_path / "x.ini"
    text.write_text("")
    program = apps._opens(".ini")
    assert program
    write(apps={os.path.basename(program): "block", "explorer.exe": "block"})
    assert blocked(apps, text) and blocked(apps, shortcut(tmp_path / "t.lnk", str(text))) and blocked(apps, tmp_path)


def test_names_are_found_as_windows_does(apps):
    assert apps._registered("notepad").lower().endswith("notepad.exe")
    assert apps._registered("no-such-program-here") is None


@pytest.mark.parametrize("code, answer, why", [(20, "A", None), (21, "B", None), (22, None, "not now"), (0, None, "no answer"),
                                               (1, None, "failed"), (10, None, "failed"), (99, None, "failed")])
def test_an_answer_of_the_user(apps, monkeypatch, code, answer, why):
    from AutoCua.windows.safety import approval
    popen = approval.subprocess.Popen
    monkeypatch.setattr(approval.subprocess, "Popen", lambda *_, **__: popen([sys.executable, "-c", f"raise SystemExit({code})"]))
    one = approval.Question("Claude", "?", ["A", "B"], 5)
    assert one.ended.wait(10) and (one.answer, one.why) == (answer, why)


def test_a_stop_takes_the_question_away(apps, monkeypatch):
    from AutoCua.windows.safety import approval, state
    popen = approval.subprocess.Popen
    monkeypatch.setattr(approval.subprocess, "Popen", lambda *_, **__: popen([sys.executable, "-c", "import time; time.sleep(30)"]))
    one = approval.Question("Claude", "?", ["A"], 5)
    time.sleep(0.3)
    state.stop("a test")
    assert one.ended.wait(5) and one.why == "stopped" and one.answer is None
