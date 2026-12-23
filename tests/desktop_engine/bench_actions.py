"""The fixed waits against watching each action, on the same actions in the same disposable window.

    bench_actions.py round OUT.jsonl fixed      one round of the actions with the fixed waits (over a minute)
    bench_actions.py round OUT.jsonl adaptive   and one of them watched. With a number for the rest in ms: that rest.
    bench_actions.py native OUT.jsonl           the whole native agent (its Rust loop, scans and controller) with a model
                                                that is a script: the same steps each time, one action a step.
    bench_actions.py model OUT.jsonl NAME       the same agent with a real model and one small task, once each way.
    bench_actions.py calls OUT.jsonl NAME SPEED FINISH [dialogs]   one session with a real model, watched: SPEED quality or fast,
                                                FINISH 1 or 0 (the `finish` tool), 11 with the then_ calls too, with the tokens of every model call.
    bench_actions.py report OUT.json IN.jsonl... medians, P95 and P99 of all of them.

What really happened, and when, comes from the window's own log (action_app.cs), not from what is measured. A cycle is
from the call of the action to the end of the scan after it, with the wait between them that the agent's loop makes.
It uses the real mouse, keyboard and clipboard (which is put back), when nobody has touched the machine for 5 s."""
import json
import os
import sys
import time

import action_kit as kit

# (what, element, its type, argument, the "done" in the log that means its effect is there; None: it has none)
ACTIONS = [
    ("left_click", "Apply", None, None, "Apply"), ("left_click", "Slow save", None, None, "Slow save"),
    ("left_click", "Agree", None, None, "Agree"), ("left_click", "Large", None, None, "Large"),
    ("left_click", "Name field", "Edit", None, "focus"), ("typewrite", None, None, "hello", "Name field"),
    ("input", "Name field", "Edit", "Ada Lovelace", "Name field"), ("hotkey", None, None, "tab", "focus"),
    ("left_click", "Colour", None, None, "Colour"), ("hotkey", None, None, "esc", None),
    ("right_click", "Row 3", None, None, "context"), ("hotkey", None, None, "esc", None),
    ("scroll", "Row 3", None, "down", "scroll"), ("scroll", "Row 12", None, "up", "scroll"),
    ("left_click", "Details", None, None, "Details"), ("left_click", "Close it", None, None, "Close it"),
    ("left_click", "File", None, None, "File"), ("left_click", "Export", None, None, "Export"),
    ("left_click", "Save file", None, None, "Disk error"), ("left_click", "Close it", None, None, "Close it"),
    ("left_click", "Play", None, None, "Play"), ("left_click", "Nothing", None, None, None),
    ("left_click", "Very slow", None, None, "Very slow"), ("left_click", "Small", None, None, "Small"),
]
EXPECTED = {"Nothing": "unverified", "Save file": "unverified"}     # what an honest answer is; else "verified"


def item(what, index, argument):
    return {"left_click": {"type": what, "id": index, "clicks": 1}, "right_click": {"type": what, "id": index},
            "typewrite": {"type": what, "text": argument}, "input": {"type": what, "id": index, "text": argument},
            "hotkey": {"type": what, "value": argument}, "scroll": {"type": what, "id": index, "direction": argument}}[what]


def loop_wait(view):
    """What computer/service.rs does between an action and the next scan."""
    left = 1.0 if view.next_scan_wait is None else view.next_scan_wait
    if left:
        time.sleep(left)


def one_round(out, mode, rest):
    os.environ["AUTOCUA_OBSERVE"] = mode
    if rest is not None:
        os.environ["AUTOCUA_SETTLE_MS"] = str(rest)
    hands = kit.Hands()
    with kit.App() as app:
        kit.keys_only_for("autocua_action_app")
        for _ in range(3):
            hands.look()
            time.sleep(0.4)
        for what, name, kind, argument, done in ACTIONS:
            index = hands.find(name, kind) if name else None
            seen = len(hands.service.observer.outcomes)
            time.sleep(0.3)         # a model thinks here, and what keeps moving goes on moving
            began = time.perf_counter_ns()
            result = hands.view.route_action([item(what, index, argument)])
            acted = time.perf_counter_ns()
            loop_wait(hands.view)
            ready = time.perf_counter_ns()
            hands.look()
            ended = time.perf_counter_ns()
            # Anything that still changed after it was called done?
            time.sleep(0.15)
            effect = None
            if done:
                try:
                    app.wait("done", done, began, 4)
                    there = [e["ns"] for e in app.events() if e["event"] == "done" and e["name"] == done and e["ns"] > began]
                    effect = there[-1] if what in ("input", "typewrite") else there[0]      # the last letter, or the only change
                except TimeoutError:
                    pass
            times = hands.outcome.times if len(hands.service.observer.outcomes) > seen else {}
            row = {"part": "round", "mode": mode, "rest": rest, "action": f"{what} {name or argument}", "status": result.get("status"),
                   "said": result.get("verification"), "observed": result.get("observed"), "call_ms": (acted - began) / 1e6,
                   "ready_ms": (ready - began) / 1e6, "scan_ms": (ended - ready) / 1e6, "cycle_ms": (ended - began) / 1e6,
                   "scan_kind": hands.scanner.kept.last["kind"], "effect_ms": effect and (effect - began) / 1e6,
                   "too_early": bool(effect and effect > ready), "happened": effect is not None, "has_effect": done is not None,
                   "first_change_ms": times.get("first_change"), "verified_ms": times.get("verified"), "settling_ms": times.get("settling"),
                   "expected": EXPECTED.get(name, "verified")}
            late = [e for e in app.events() if e["event"] in ("done", "text", "scrolled", "level") and e["ns"] > ready]
            row["changed_after"] = len(late)
            out.write(json.dumps(row) + "\n")
            out.flush()


# ---- the native agent

STEPS = [("input", {"text": "Ada"}, "Name field", "Edit", None), ("left_click", {"clicks": 1}, "Agree", None, None),
         ("left_click", {"clicks": 1}, "Apply", None, "Applied"), ("left_click", {"clicks": 1}, "Slow save", None, "Saved"),
         ("left_click", {"clicks": 1}, "Details", None, "The details"), ("left_click", {"clicks": 1}, "Close it", None, None),
         ("scroll", {"direction": "down"}, "Row 3", None, None), ("left_click", {"clicks": 1}, "Very slow", None, "Finished")]


def native(out, mode):
    import trace_agent
    from AutoCua.llm_provider.llm_manager import LLMManager
    from AutoCua.windows.tree.element import UIElementScanner

    os.environ["AUTOCUA_OBSERVE"] = mode
    state = {"step": 0, "stale": [], "scanner": None}
    if not hasattr(native, "scan"):
        native.scan, native.send = UIElementScanner.scan_elements, LLMManager.send_request

    def scan(self):
        state["scanner"] = self
        return native.scan(self)

    def model(self, messages, picture=None):
        """The next step of the script. It looks as a model would: is what the last step was for on the screen?"""
        time.sleep(0.5)
        elements = state["scanner"].elements_mapping
        if state["step"] and STEPS[state["step"] - 1][4]:
            shown = " ".join(str(i.get("name")) for i in elements.values())
            if STEPS[state["step"] - 1][4] not in shown:
                state["stale"].append(STEPS[state["step"] - 1][2])
        if state["step"] == len(STEPS):
            return {"text": "", "tool_calls": [{"id": "end", "name": "done", "arguments": {"value": "all steps done"}}]}
        name, arguments, element, kind, _ = STEPS[state["step"]]
        index = kit.scanned(state["scanner"], element, kind)[0]
        state["step"] += 1
        return {"text": "", "tool_calls": [{"id": f"c{state['step']}", "name": name, "arguments": {"id": int(index), **arguments}}]}

    UIElementScanner.scan_elements, LLMManager.send_request = scan, model
    try:
        trace_agent.install()
        run = trace_agent.session("gemini-3.8-flash", "a script", app_options=("full",))
    finally:
        UIElementScanner.scan_elements, LLMManager.send_request = native.scan, native.send
    pressed = [e["name"] for e in run["events"] if e["event"] == "press"]
    good = pressed == ["Agree", "Apply", "Slow save", "Details", "Close it", "Very slow"] and any(
        e["event"] == "done" and e["name"] == "Very slow" for e in run["events"])
    write_session(out, "native", mode, run, good, state["stale"])


def model(out, mode, name):
    import trace_agent

    os.environ["AUTOCUA_OBSERVE"] = mode
    trace_agent.install()
    run = trace_agent.session(name)
    pressed = [e["name"] for e in run["events"] if e["event"] == "press"]
    good = run["status"] == "success" and pressed == ["Agree", "Apply", "Slow save"] and any(
        e["event"] == "text" and e["name"] == "Ada" for e in run["events"])
    write_session(out, "model", mode, run, good, [])


# A task over several screens, where a save fails: a run that ends too early has not pressed all of it.
DIALOGS = ("The window 'autocua actions' is on the screen. In it, do these in order: 1. press the button 'Details' and close the window it "
           "opens. 2. press the button 'Save file' once. If it says that the file could not be saved, close that message and press the button "
           "'Send' once instead. Use no other window and no shell.")


def calls(out, name, speed, finish, task="form"):
    import trace_agent

    os.environ["AUTOCUA_OBSERVE"], os.environ["AUTOCUA_FINISH"] = "adaptive", finish[0]
    os.environ["AUTOCUA_THEN"] = finish[1:] or "0"
    kit.keys_only_for("autocua_action_app")
    trace_agent.install()
    run = trace_agent.session(name, *([DIALOGS] if task == "dialogs" else []), speed=speed)
    pressed = [e["name"] for e in run["events"] if e["event"] == "press"]
    good = run["status"] == "success" and pressed == ["Agree", "Apply", "Slow save"] and any(
        e["event"] == "text" and e["name"] == "Ada" for e in run["events"]) and any(
        e["event"] == "done" and e["name"] == "Slow save" for e in run["events"])
    if task == "dialogs":
        good = run["status"] == "success" and pressed == ["Details", "Close it", "Save file", "Close it", "Send"]
    models = [s for s in run["spans"] if s["what"] == "model"]
    out.write(json.dumps({"part": "calls", "task": task, "speed": speed, "finish": finish[0] == "1", "then": finish[1:] == "1", "llm": name, "seconds": run["seconds"], "success": good,
                          "model": [{k: s[k] for k in ("ms", "tokens", "calls")} for s in models],
                          "scan_ms": [s["ms"] for s in run["spans"] if s["what"] == "scan"],
                          "action_ms": [s["ms"] for s in run["spans"] if s["what"] == "action"],
                          "outcomes": [(s["action"], s["status"], s["detail"]) for s in run["spans"] if s["what"] == "outcome"],
                          "status": run["status"], "message": run["message"], "pressed": pressed}) + "\n")


def write_session(out, part, mode, run, good, stale):
    spans = {}
    for span in run["spans"]:
        spans.setdefault(span["what"], []).append(span["ms"])
    out.write(json.dumps({"part": part, "mode": mode, "seconds": run["seconds"], "success": good, "stale_looks": stale,
                          "steps": len(spans.get("model", [])), "model_ms": spans.get("model", []), "scan_ms": spans.get("scan", []),
                          "action_ms": spans.get("action", []), "scan_kinds": [s["kept"]["kind"] for s in run["spans"] if s["what"] == "scan"],
                          "outcomes": [{k: v for k, v in s.items() if k not in ("what", "at")} for s in run["spans"] if s["what"] == "outcome"],
                          "slept_s": round(sum(s["total_s"] for s in run["sleeps"] if "action_kit" not in s["where"] and "bench_" not in s["where"]), 2)}) + "\n")


# ---- the report

def spread(values):
    from AutoCua.windows.engine.timing import percentile

    values = [v for v in values if v is not None]
    return {"n": len(values), "median": round(percentile(values, 0.5), 1), "p95": round(percentile(values, 0.95), 1),
            "p99": round(percentile(values, 0.99), 1)} if values else {"n": 0}


def share(rows, met):
    rows = list(rows)
    return {"of": len(rows), "count": sum(map(bool, map(met, rows))), "rate": round(sum(map(bool, map(met, rows))) / len(rows), 4)} if rows else None


def summary(rows):
    real = [r for r in rows if r["has_effect"]]
    return {
        "actions": len(rows),
        "dispatch_to_first_visual_change_ms": spread(r["first_change_ms"] for r in rows),
        "dispatch_to_verified_outcome_ms": spread(r["verified_ms"] for r in rows),
        "settling_ms": spread(r["settling_ms"] for r in rows),
        "action_call_ms": spread(r["call_ms"] for r in rows),
        "action_to_next_scan_ms": spread(r["ready_ms"] for r in rows),
        "effect_there_ms (from the window's log)": spread(r["effect_ms"] for r in rows),
        "scan_after_ms": spread(r["scan_ms"] for r in rows),
        "scan_after_partial_ms": spread(r["scan_ms"] for r in rows if r["scan_kind"] != "full"),
        "cycle_ms": spread(r["cycle_ms"] for r in rows),
        "false_completion: gone on before the effect was there": share(real, lambda r: r["too_early"]),
        "false_completion: called verified without its effect": share([r for r in rows if r["said"]], lambda r: r["said"] == "verified" and (
            r["expected"] != "verified" or r["has_effect"] and not r["happened"] or r["too_early"])),
        "timeout: unverified though the effect came": share([r for r in rows if r["said"]], lambda r: r["said"] == "unverified" and r["expected"] == "verified"),
        "honest_unverified": share([r for r in rows if r["said"]], lambda r: r["said"] == "unverified" and r["expected"] == "unverified"),
        "changed_after_it_was_called_done": share(rows, lambda r: r["changed_after"]),
        "effect_happened": share(real, lambda r: r["happened"]),
    }


def report(target, sources):
    rows = [json.loads(line) for source in sources for line in open(source, encoding="utf-8")]
    out = {"measured": time.strftime("%Y-%m-%d"), "note": "ms, unless a name says otherwise. P99 of under 100 samples is their maximum, about."}
    rounds = [r for r in rows if r["part"] == "round" and r["rest"] is None]
    if rounds:
        out["actions"] = {mode: summary([r for r in rounds if r["mode"] == mode]) for mode in ("fixed", "adaptive")}
        out["by_action_cycle_ms_median"] = {name: {mode: spread(r["cycle_ms"] for r in rounds if r["action"] == name and r["mode"] == mode).get("median")
                                                   for mode in ("fixed", "adaptive")} for name in dict.fromkeys(r["action"] for r in rounds)}
        out["wrong_or_unverified"] = [{k: r[k] for k in ("mode", "action", "said", "observed", "ready_ms", "effect_ms")} for r in rounds
                                      if r["too_early"] or r["said"] and r["said"] != r["expected"]]
    rests = sorted({r["rest"] for r in rows if r.get("rest") is not None})
    if rests:
        out["rests"] = {rest: summary([r for r in rows if r.get("rest") == rest]) for rest in rests}
    for part in ("native", "model"):
        found = [r for r in rows if r["part"] == part]
        if found:
            out[part] = {mode: {
                "sessions": len(mine), "task_success": share(mine, lambda r: r["success"]),
                "looked_before_the_effect": share([s for r in mine for s in r["model_ms"]], lambda _: False) and sum(len(r["stale_looks"]) for r in mine),
                "total_s": spread(r["seconds"] for r in mine), "steps": spread(r["steps"] for r in mine),
                "without_the_model_s": spread(r["seconds"] - sum(r["model_ms"]) / 1000 for r in mine),
                "model_ms": spread(m for r in mine for m in r["model_ms"]), "scan_ms": spread(m for r in mine for m in r["scan_ms"]),
                "action_ms": spread(m for r in mine for m in r["action_ms"]), "slept_s": spread(r["slept_s"] for r in mine)}
                for mode in ("fixed", "adaptive") for mine in [[r for r in found if r["mode"] == mode]] if mine}
    with open(target, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    what, path, more = sys.argv[1], sys.argv[2], sys.argv[3:]
    if what == "report":
        report(path, more)
        sys.exit()
    with open(path, "a", encoding="utf-8") as out:
        if what == "calls":
            from dotenv import load_dotenv
            load_dotenv(os.environ.get("AutoCua_ENV_FILE") or kit.HERE.parents[1] / ".env")
            calls(out, *more)
        elif what == "round":
            one_round(out, "fixed" if more[0] == "fixed" else "adaptive", int(more[0]) if more[0].isdigit() else None)
        else:
            from dotenv import load_dotenv
            load_dotenv(os.environ.get("AutoCua_ENV_FILE") or kit.HERE.parents[1] / ".env")
            for mode in ("fixed", "adaptive") if int(time.time()) % 2 else ("adaptive", "fixed"):
                native(out, mode) if what == "native" else model(out, mode, more[0])
    sys.stdout.flush()
    os._exit(0)
