"""The user's rules, the stop, the action log and the question's answer. No window, mouse or key is used."""
import json
import os
import subprocess
import sys
import threading
import time

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
if sys.platform == "win32":
    from AutoCua.windows import safety
    from AutoCua.windows.safety import approval, guard, guardian, log, rules, state

PAD = r"C:\Windows\System32\notepad.exe"


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    monkeypatch.setenv("AutoCua_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(log, "_enabled", True)
    monkeypatch.setattr(log, "_pruned", False)
    monkeypatch.setattr(state, "_seen", (0.0, None, False))
    log._record.set(None)
    monkeypatch.setattr(approval, "ask", lambda what: pytest.fail("the user was asked"))
    return tmp_path / "safety"


def write(**told):
    state.write_json(rules.path(), told)


def refused(work):
    with pytest.raises(safety.Refused) as e:
        work()
    return e.value.why


def test_all_is_allowed_by_default_but_the_administrator_prompt():
    rules.write_default()
    guard.check_app(PAD, "Click")
    for tool in rules.TOOLS:
        guard.check(tool, "x")
    guard.check_app("", "Click")
    assert not guard.uac_allowed()
    assert refused(lambda: guard.check_app(r"C:\Windows\System32\consent.exe", "Click")) == "uac"


def test_a_full_path_wins_over_a_name():
    write(apps={"NOTEPAD.exe": "block", PAD.upper(): "allow"})
    guard.check_app(PAD, "Click")
    assert refused(lambda: guard.check_app(r"D:\other\notepad.exe", "Click")) == "blocked"


def test_a_program_without_a_name_is_asked_about_once_there_are_rules(monkeypatch):
    write(apps={"notepad.exe": "block"})
    monkeypatch.setattr(approval, "ask", lambda what: "")
    assert refused(lambda: guard.check_app("", "Click")) == "denied"


@pytest.mark.parametrize("text", ["{", "[]", '{"default": "yes"}', '{"apps": {"a.exe": "maybe"}}', '{"tools": {"shel": "block"}}',
                                  '{"uac": "ask"}', '{"apps": []}'])
def test_a_mistake_in_the_rules_blocks_everything(folder, text):
    folder.mkdir()
    rules.path().write_text(text)
    assert refused(lambda: guard.check_app(PAD, "Click")) == "blocked"
    assert refused(lambda: guard.check("shell", "x")) == "blocked"


def test_a_byte_order_mark_is_no_mistake(folder):
    folder.mkdir()
    rules.path().write_bytes(b"\xef\xbb\xbf" + b'{"default": "block"}')
    assert refused(lambda: guard.check_app(PAD, "Click")) == "blocked"


def test_answers_to_a_question(monkeypatch):
    write(apps={"notepad.exe": "ask"})
    for answer, asked_again in (("once", True), ("always", False)):
        monkeypatch.setattr(approval, "ask", lambda what, answer=answer: answer)
        guard.check_app(PAD, "Click")
        monkeypatch.setattr(approval, "ask", lambda what: "")
        if asked_again:
            assert refused(lambda: guard.check_app(PAD, "Click")) == "denied"
        else:
            guard.check_app(PAD, "Click")


def test_stop_and_resume(folder):
    assert not state.stopped()
    state.stop("test")
    assert refused(lambda: guard.check_app(PAD, "Click")) == "stopped"
    assert refused(lambda: guard.check("shell", "x")) == "stopped"
    assert state.StopFlag().is_set()
    state.resume()
    assert not state.stopped() and state.details()["last_stop"]
    (folder / "state.json").write_text("{broken")
    state._seen = (0.0, None, False)
    assert state.stopped()


def test_a_stop_while_the_user_is_asked_wins(monkeypatch):
    write(tools={"shell": "ask"})
    monkeypatch.setattr(approval, "ask", lambda what: state.stop("test") or "once")
    assert refused(lambda: guard.check("shell", "x")) == "stopped"


def test_another_process_sees_the_stop():
    code = "import sys; from AutoCua.windows.safety import state; sys.exit(state.stopped())"
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    assert subprocess.run([sys.executable, "-c", code], env=env).returncode == 0
    state.stop("test")
    assert subprocess.run([sys.executable, "-c", code], env=env).returncode == 1


@pytest.mark.parametrize("command, rule", [
    ("powershell -c dir", True), ('"C:\\Windows\\System32\\cmd.exe" /c dir', True), ("cmd", True), ("x.bat", True),
    ("notepad.exe a.txt", False)])
def test_a_started_shell_counts_as_the_shell(command, rule):
    write(tools={"shell": "block"})
    if rule:
        assert refused(lambda: guard.check_command(command)) == "blocked"
    else:
        guard.check_command(command)


def test_program_of_a_command():
    assert guard.program_of(r"C:\Program Files\A b\c.exe /x") == r"C:\Program Files\A b\c.exe"
    assert guard.program_of(r'"C:\Program Files\A b\c.exe" /x') == r"C:\Program Files\A b\c.exe"
    assert guard.program_of("notepad a.exe.txt").lower().endswith("notepad.exe")


class Hand:
    agent_screen = True         # so that nothing asks about the user's screen

    def __init__(self, exes):
        self.exes, self.done = exes, []

    @guard.guarded("input", lambda self, *_: self.exes)
    def input(self, index, value):
        self.done.append(value)
        self.click(index)
        return {"status": "error", "message": f"could not type hunter22 / {value}"}

    @guard.guarded("click", lambda self, *_: self.exes)
    def click(self, index):
        return {"status": "success", "verification": "verified"}


def test_a_refused_action_is_not_done():
    write(apps={"notepad.exe": "block"})
    hand = Hand([PAD])
    result = hand.input("1", "secret words")
    assert result["status"] == "error" and result["refused"] == "blocked" and not hand.done
    state.stop("test")
    assert hand.input("1", "x")["status"] == "stopped" and not hand.done
    assert [row["status"] for row in log.read()] == ["refused", "refused"]


def test_an_action_made_of_others_is_one_row_without_the_text():
    Hand([PAD]).input("1", "secret words")
    (row,) = log.read()
    assert row["action"] == "input" and row["app"] == PAD and "secret words" not in json.dumps(row)


def test_arguments_are_kept_without_what_was_typed():
    kept = log.safe_arguments({"text": "my password", "action": "input", "url": "https://a.b/c?token=1", "task": "t", "x": 3,
                               "command": "login --password hunter2 -H 'Authorization: Bearer abc.def' https://u:pw@h/", "app": None})
    told = json.dumps(kept)
    assert kept["text_length"] == 11 and kept["url"] == "a.b" and kept["x"] == 3 and "login" in told
    for secret in ("my password", "hunter2", "abc.def", "pw@"):
        assert secret not in told


def test_log_filters_and_summary():
    log.write("a", "success", ms=10, app=PAD)
    log.write("a", "error", ms=30, error="no")
    log.write("b", "refused")
    assert len(log.read()) == 3 and log.read()[0]["tool"] == "b"
    assert len(log.read(app="NOTEPAD")) == 1 and len(log.read(app="%")) == 0 and len(log.read(status="error")) == 1
    first = log.summary()[0]
    assert (first["tool"], first["calls"], first["failed"], first["average_ms"]) == ("a", 2, 1, 20.0)


def test_only_a_real_hand_answers():
    down, up = 0x0201, 0x0202
    where = {(1, 1): 10, (2, 2): 12}
    press = approval.Press(lambda x, y: where.get((x, y)), since=0.0)
    assert press.event(down, (1, 1), True, 5) is None and press.event(up, (1, 1), True, 5) is None       # by a program
    assert press.event(down, (1, 1), False, 0.1) is None and press.event(up, (1, 1), False, 5) is None   # too early
    assert press.event(down, (1, 1), False, 5) is None and press.event(up, (2, 2), False, 5) is None     # let go elsewhere
    assert press.event(down, (1, 1), False, 5) is None and press.event(up, (1, 1), False, 5) == 10


def test_the_users_answer_to_the_administrator_prompt_is_waited_for():
    seen = iter([True, True, False])
    assert guard.leave_prompt_to_user(wait=5, up=lambda: next(seen))
    assert not guard.leave_prompt_to_user(wait=0.3, up=lambda: True)


def test_a_stop_ends_runs_and_leaves_other_programs():
    sleep = "import time; time.sleep(60)"
    job = subprocess.Popen([sys.executable, "-c", f"import subprocess, sys; subprocess.Popen(['ping', '-n', '60', '127.0.0.1'], "
                            f"stdout=subprocess.DEVNULL); print(1, flush=True); {sleep}"], stdout=subprocess.PIPE)
    other = subprocess.Popen([sys.executable, "-c", sleep])
    ping = None
    try:
        job.stdout.readline()
        state.register(job.pid, "job")
        process, = [p for p, kind in state.clients() if kind == "job"]
        ping = next(p for p in process.children(recursive=True) if p.name().lower() == "ping.exe")
        guardian.end_work()
        job.wait(5)
        time.sleep(0.2)
        assert other.poll() is None and ping.is_running()
        assert state.clients() == []
    finally:
        for one in (job, other, ping):
            if one is not None:
                try:
                    one.kill()
                except Exception:
                    pass


def test_the_stop_flag_is_an_event():
    own = threading.Event()
    flag = state.StopFlag(own)
    assert not flag.wait(0.05)
    own.set()
    assert flag.is_set() and flag.wait(1)
    flag.clear()
    assert not own.is_set()
    flag.set()
    assert own.is_set()
