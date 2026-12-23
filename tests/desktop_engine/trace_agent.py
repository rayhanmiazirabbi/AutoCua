"""Where the time of a native agent session goes. `trace_agent.py OUT.json MODEL [TASK]`
A real run of the computer-use agent on a disposable full screen window, with every Python sleep noted by the line that
asked for it, and every scan, model call and action timed. It uses the mouse, the screen and a paid model.
The screenshots the model gets show that window alone."""
import collections
import json
import os
import sys
import threading
import time
from pathlib import Path

import action_kit

TASK = ("The window 'autocua actions' is on the screen. In it, do these in order: 1. type Ada into the field 'Name field'. "
        "2. tick the checkbox 'Agree'. 3. press the button 'Apply' once. 4. press the button 'Slow save' once. "
        "When the text under the buttons says Saved, you are done. Use no other window and no shell.")

real_sleep, spans, sleeps = time.sleep, [], []


def note_sleep(seconds):
    """Cheap on purpose: the agent's glow sleeps 75 times a second on a thread of its own, and whatever is done here holds
    the interpreter. (A first version asked for the whole stack each time, and made every scan 0.8 s slower.)"""
    began = time.perf_counter()
    real_sleep(seconds)
    if threading.current_thread() is threading.main_thread():
        frame = sys._getframe(1)
        sleeps.append((f"{frame.f_code.co_filename}:{frame.f_lineno} {frame.f_code.co_name}", time.perf_counter() - began))


def timed(owner, name, label):
    real = getattr(owner, name)
    if getattr(real, "timed", False):
        return

    def call(*args, **kwargs):
        began, answer = time.perf_counter(), None
        try:
            answer = real(*args, **kwargs)
            return answer
        finally:
            row = {"what": label, "at": began, "ms": round((time.perf_counter() - began) * 1000, 1)}
            if label == "action":
                row["actions"] = [a.get("type") for a in args[1]]
            if label == "model":
                row["tokens"] = dict(args[0].last_usage or {})
                row["calls"] = [{"name": c.get("name"), "characters": len(json.dumps(c.get("arguments"), ensure_ascii=False))}
                                for c in (answer or {}).get("tool_calls") or []]
            if label == "scan":
                row["kept"] = dict(args[0].kept.last)
            spans.append(row)
    call.timed = True
    setattr(owner, name, call)


def session(model, task=TASK, provider="openrouter", app_options=("full",), speed=None):
    """One run: {"seconds", "status", "spans", "events", "result"}."""
    from AutoCua.agent_launcher import run_agent

    spans.clear(), sleeps.clear()
    with action_kit.App(*app_options) as app:
        began = time.perf_counter()
        result = run_agent(mode="computer use", provider=provider, model=model, task=task, **({"speed": speed} if speed else {}))
        seconds = time.perf_counter() - began
        by_line = collections.defaultdict(list)
        for where, took in sleeps:
            by_line[where].append(took)
        return {"seconds": round(seconds, 2), "status": (result or {}).get("status"), "spans": list(spans),
                "sleeps": sorted(({"where": w.replace("\\", "/").rsplit("/", 1)[-1], "times": len(t), "total_s": round(sum(t), 2)} for w, t in by_line.items()),
                                 key=lambda r: -r["total_s"]),
                "events": app.events(), "message": str((result or {}).get("message") or (result or {}).get("result"))[:300]}


def install():
    """The timers around the agent's own parts. A part put in place of another since is timed too."""
    from AutoCua.llm_provider import llm_manager
    from AutoCua.windows.controller.view import ControllerView
    from AutoCua.windows.tree.element import UIElementScanner

    time.sleep = note_sleep
    timed(ControllerView, "route_action", "action")
    timed(UIElementScanner, "scan_elements", "scan")
    timed(UIElementScanner, "get_scan_data", "scan data")
    try:
        from AutoCua.windows.engine.observe import Observer
    except ImportError:                 # from before actions were watched
        Observer = None
    if Observer and not getattr(Observer.note, "timed", False):
        real = Observer.note

        def note(self, watch, outcome):
            spans.append({"what": "outcome", "at": watch.sent, "ms": outcome.times["returned"], "action": outcome.action,
                          "status": outcome.status, "detail": outcome.detail, "times": outcome.times})
            return real(self, watch, outcome)
        note.timed = True
        Observer.note = note
    manager = llm_manager.LLMManager
    for name in ("send_request",):
        if hasattr(manager, name):
            timed(manager, name, "model")


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv(os.environ.get("AutoCua_ENV_FILE") or action_kit.HERE.parents[1] / ".env")
    install()
    out = session(sys.argv[2], *sys.argv[3:4])
    Path(sys.argv[1]).write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(out["seconds"], out["status"], out["message"])
    for row in out["sleeps"]:
        print(row)
    for span in out["spans"]:
        print(span["what"], span["ms"], span.get("actions", span.get("kept", "")))
