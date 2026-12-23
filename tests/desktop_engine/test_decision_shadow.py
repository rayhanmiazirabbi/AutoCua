"""The decision model's shadow mode (computer/decision_shadow.py), with no network and no screen."""
import importlib.util
import json
import time
from collections import namedtuple
from pathlib import Path
from types import SimpleNamespace

import pytest

# By its file: the package around it needs all of AutoCua's own requirements.
_spec = importlib.util.spec_from_file_location(
    "decision_shadow", Path(__file__).resolve().parents[2] / "AutoCua" / "computer" / "decision_shadow.py")
shadow = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(shadow)

Rect = namedtuple("Rect", "left top right bottom")
ELEMENTS = {"1": {"name": "Apply", "type": "Button", "rect": Rect(0, 0, 100, 30)},
            "2": {"name": "Apply", "type": "OCR_TEXT", "rect": Rect(30, 5, 70, 25)},
            "3": {"name": "Name field", "type": "Edit", "rect": Rect(0, 50, 100, 80)},
            "4": {"name": "Delete all", "type": "Button", "rect": Rect(0, 100, 100, 130)}}
NOTE = "Doing: tick Agree (ToDo: Form). If the box 'Agree' is ticked → Next: click the button 'Apply'."


def turn(note, *calls):
    return {"text": "", "tool_calls": [{"id": "n", "name": "memory", "arguments": {"next_goal": note}}] +
            [{"id": str(i), "name": name, "arguments": arguments} for i, (name, arguments) in enumerate(calls)]}


def answers(target="1", kind="click", happened=0.97, sure=0.96):
    return {"answers": {"happened": {"type": "noul", "noul": happened},
                        "kind": {"type": "choice", "choice": kind, "confidence": sure},
                        "target": {"type": "choice", "choice": target, "probabilities": {target: sure}}},
            "usage": {"input_tokens": 10, "cost": 0.000001}}


@pytest.fixture
def agent(tmp_path, monkeypatch):
    """An agent whose main model gives `replies` in turn, and the lines of its log."""
    monkeypatch.setenv("AUTOCUA_DECISION_MODEL", "google/gemini-decision-2")
    monkeypatch.setenv("AUTOCUA_DECISION_LOG", str(tmp_path / "log.jsonl"))
    monkeypatch.setenv("OPENROUTER_API_KEY", "test")
    made = SimpleNamespace(replies=[], bodies=[], said=lambda: (200, answers()), wait=0.0)

    def post(self, url, json=None, timeout=None):
        time.sleep(made.wait)
        made.bodies.append(json)
        status, body = made.said()
        return SimpleNamespace(status_code=status, text=str(body), json=lambda: body)

    def main(messages, picture=None):
        time.sleep(0.02)
        return made.replies.pop(0)

    def log(lines):
        end = time.monotonic() + 3
        while time.monotonic() < end:
            if (tmp_path / "log.jsonl").exists():
                rows = [json.loads(line) for line in (tmp_path / "log.jsonl").read_text(encoding="utf-8").splitlines()]
                if len(rows) >= lines:
                    return rows
            time.sleep(0.01)
        raise AssertionError("the log did not come")

    monkeypatch.setattr(shadow.requests.Session, "post", post)
    monkeypatch.setattr(shadow.requests.Session, "get", lambda self, url, timeout=None: None)
    made.log = log
    made.llm_manager = SimpleNamespace(send_request=main, model_short_name="main")
    made.scanner = SimpleNamespace(get_elements_mapping=lambda: ELEMENTS)
    made.process_request = lambda task: task
    shadow.attach(made)
    return made


def test_off_without_the_variable(monkeypatch):
    monkeypatch.delenv("AUTOCUA_DECISION_MODEL", raising=False)
    shadow.attach(object())                          # would fail on anything it touched


@pytest.mark.parametrize("wait", [0.0, 0.1])         # the decision model before the main one, and after it
def test_a_step_is_compared_and_the_reply_is_untouched(agent, wait):
    agent.wait = wait
    first, second = turn(NOTE, ("left_click", {"id": 9})), turn("", ("left_click", {"id": 2, "clicks": 1}))
    agent.replies = [first, second]
    assert agent.llm_manager.send_request([], "pic") is first
    assert agent.llm_manager.send_request([], "pic") is second
    rows = agent.log(2)
    assert rows[0]["skipped"] == "no note"
    assert shadow.would_act(rows[1], 0.95) and not shadow.would_act(rows[1], 0.97)
    assert rows[1]["same_target"] and shadow.agrees(rows[1])      # the text on the button is the button
    body = agent.bodies[0]
    assert set(body["questions"]["target"]["criteria"]) == {"1", "2", "3", "4", "none"}
    assert "pic" not in json.dumps(rows)


@pytest.mark.parametrize("said", [(500, "down"), (200, {"answers": {}}), (200, {"answers": {"happened": {"type": "refusal"}}})])
def test_a_failing_decision_model_changes_nothing(agent, said):
    agent.said = lambda: said
    second = turn("", ("done", {"value": "x"}))
    agent.replies = [turn(NOTE, ("left_click", {"id": 9})), second]
    agent.llm_manager.send_request([], "pic")
    assert agent.llm_manager.send_request([], "pic") is second
    assert agent.log(2)[1]["error"]


def test_a_failing_main_model_still_raises(agent):
    with pytest.raises(IndexError):
        agent.llm_manager.send_request([], "pic")


def test_notes_do_not_pass_to_the_next_task(agent):
    agent.replies = [turn(NOTE, ("left_click", {"id": 9})), turn("", ("left_click", {"id": 1}))]
    agent.llm_manager.send_request([], "pic")
    agent.process_request("another")
    agent.llm_manager.send_request([], "pic")
    rows = agent.log(2)
    assert "skipped" in rows[1] and rows[0]["run"] != rows[1]["run"]


@pytest.mark.parametrize("note, why", [
    ("If saved → Next: think: which file", "think"), ("If text says Saved → Next: task complete.", "end"),
    ("If confirmed -> Next: done.", "end"), ("If shown → Next: call done.", "end"),
    ("Doing: this.", "note not understood"), ("", "no note"), (NOTE, None), ("Now: a. Then: click Send. Expect: b.", None),
    ("Now: a. Then: finish. Expect: b.", "end")])
def test_which_steps_are_asked_about(note, why):
    assert shadow.why_not(note) == why


def judge(target, kind, following, act):
    options = shadow.candidates(ELEMENTS, following)
    answer = shadow.read_answer(answers(target, kind))
    return shadow.compare(answer, shadow.first_action([act]), options, following)


def test_typing_needs_the_text_in_the_note():
    typed = ("input", {"id": 3, "text": "Ada"})
    row = judge("3", "type", "type 'Ada' into 'Name field'", typed)
    assert row["possible"] and shadow.agrees(row)
    assert not judge("3", "type", "type the name into 'Name field'", typed)["possible"]
    assert not shadow.agrees(judge("3", "type", "type 'Bob' into 'Name field'", typed))


def test_what_cannot_be_undone_and_no_target_are_never_its_own():
    assert not judge("4", "click", "click the red button", ("left_click", {"id": 4}))["possible"]
    assert not judge("none", "click", "click it", ("left_click", {"id": 1}))["possible"]


def test_acting_where_the_main_model_ended_is_different():
    assert not shadow.agrees(judge("1", "click", "click 'Apply'", ("done", {"value": "x"})))


def test_options_are_limited_and_keep_the_named_one():
    many = {str(i): {"name": f"Row {i}", "type": "ListItem", "rect": Rect(0, i, 9, i + 1)} for i in range(400)}
    many["399"]["name"] = "Quarterly report"
    kept = shadow.candidates(many, "open 'Quarterly report'")
    assert len(kept) == shadow.MOST and "399" in kept


def test_saved_time_is_counted_with_care():
    def row(step, calls):
        return {"run": "r", "step": step, "main_s": 5.0, "decision_s": 0.2, "act": {"calls": calls, "tool": "left_click"},
                "answer": shadow.read_answer(answers()), "possible": True, "same_kind": True, "same_target": True, "same_text": True}
    # Two in a row count once; a turn of several calls saves none.
    level = shadow.summary([row(1, 1), row(2, 1), row(3, 1), row(4, 3)])["levels"][0]
    assert (level["acts"], level["calls_saved"], level["net_s"]) == (4, 2, 9.2)


def test_the_note_of_fast_mode_is_read_without_its_old_ids():
    note = "Send is id 10. Now: click id 5. Plan: close -> send. Then: click Send (id 10). Expect: id 5 is gone."
    assert shadow.read_next(note) == ("(an element) is gone.", "click Send ((an element)).")
