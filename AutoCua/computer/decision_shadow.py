"""Shadow mode of a decision model: what it would have done in place of the main model, written to a log. It never acts.

    AUTOCUA_DECISION_MODEL=google/gemini-decision-2
        On each step where the main model said before what comes next ("If <change> -> Next: <action>", in
        fast mode "Then: <action>. Expect: <change>"), the decision
        model is asked, beside the main model and not before it: is the change there, what kind of action is next, and
        on which element? Its answer is logged next to what the main model then did.
    AUTOCUA_DECISION_LOG=file
        Where to. Default: AutoCua_data/decision_shadow.jsonl.

    python AutoCua/computer/decision_shadow.py [LOG]      what the log says

It asks OpenRouter (OPENROUTER_API_KEY), whichever provider the run itself uses: the screenshot and the names and values of
the elements on it go there. The log holds the notes and the names of the elements, never a picture.
"""
import json
import logging
import os
import re
import sys
import threading
import time
import uuid

import requests

logger = logging.getLogger(__name__)

URL = "https://openrouter.ai/api/v1/decisions"
MOST = 254                      # a choice takes 255 options, and one of them is "none"
SURE = (0.5, 0.8, 0.9, 0.95, 0.99)

_NEXT = re.compile(r"\bIf\s+(?P<guard>.+?)\s*(?:→|->|=>|,)?\s*\bNext:\s*(?P<next>.+)", re.S)
_THEN = re.compile(r"\bThen:\s*(?P<next>.+?)\s*\bExpect:\s*(?P<guard>.+)", re.S)                  # fast mode's
_OLD_ID = re.compile(r"\bid[ =]\d+\b", re.I)       # an id in a note is of an earlier scan: another element has it now
_THINK = re.compile(r"^\W*think\b", re.I)
_END = re.compile(r"^\W*(?:call )?(done|finish|(the )?task (is )?(complete|done)|complete[d]?\b)", re.I)
_QUOTED = re.compile(r"'([^']+)'|\"([^\"]+)\"|`([^`]+)`|“([^”]+)”")
# Never without the main model: what may not be undone (the list of windows/controller/view.py, and more).
_FINAL = re.compile(r"\b(send|submit|pay|buy|purchase|order|checkout|donate|transfer|delete|remove|erase|discard|format|reset|"
                    r"uninstall|publish|post|share|confirm|sign|unsubscribe|replace|overwrite|empty)\b", re.I)
_KINDS = {"click": "One left click on one element",
          "double_click": "A double click on one element",
          "type": "Text is typed into one field",
          "other": "Anything else: keys, scrolling, waiting, another program, ending, or a decision still to be made"}


def attach(agent):
    """Listen to this agent's model calls, when the variable is set. Never raises."""
    model = os.environ.get("AUTOCUA_DECISION_MODEL", "").strip()
    if not model:
        return
    try:
        key = os.environ.get("OPENROUTER_API_KEY", "").strip()
        if not key:
            logger.warning("AUTOCUA_DECISION_MODEL needs OPENROUTER_API_KEY: no shadow decisions")
            return
        _Shadow(agent, model, key, _log_path())
    except Exception:
        logger.warning("shadow decisions could not start", exc_info=True)


def _log_path():
    path = os.environ.get("AUTOCUA_DECISION_LOG", "").strip()
    if path:
        return path
    from AutoCua import data_root
    return str(data_root() / "decision_shadow.jsonl")


# ---------------------------------------------------------------------------
# What is asked
# ---------------------------------------------------------------------------

def read_next(note):
    """(guard, next) of a `next_goal` note, or None."""
    note = str(note or "")
    found = _NEXT.search(note) or _THEN.search(note)
    return tuple(_OLD_ID.sub("(an element)", found[part]).strip() for part in ("guard", "next")) if found else None


def why_not(note):
    """Why the step after this note is the main model's in any case, or None."""
    if not note:
        return "no note"
    expected = read_next(note)
    if not expected:
        return "note not understood"
    if _THINK.match(expected[1]):
        return "think"
    if _END.match(expected[1]):
        return "end"
    return None


def _words(text):
    return set(re.findall(r"\w+", str(text or "").casefold()))


def candidates(elements, said):
    """{id: {"name", "kind", "value", "box"}}: the elements to choose from. Past the limit, those whose name shares
    words with what was said go first."""
    out = {}
    for index, info in elements.items():
        name = " ".join(str(info.get("name") or "").split())
        kind = " ".join(str(info.get(k)) for k in ("type", "aria_role") if info.get(k))
        rect = info.get("visible_rect") or info.get("rect")
        value = " ".join(str(info.get("value") or "").split())
        if rect is None or not (name or value or kind):
            continue
        out[str(index)] = {"name": name[:120], "kind": kind, "value": value[:80],
                           "box": [int(getattr(rect, side)) for side in ("left", "top", "right", "bottom")]}
    if len(out) > MOST:
        wanted = _words(said)
        best = sorted(out, key=lambda i: -len(wanted & _words(out[i]["name"])))[:MOST]
        out = {i: out[i] for i in out if i in set(best)}
    return out


def request_body(model, guard, following, options, picture):
    criteria = {i: f"{o['kind']} '{o['name']}'" + (f", holds '{o['value']}'" if o["value"] else "")
                for i, o in options.items()}
    criteria["none"] = "None of these, more than one fits equally, or the next step is not on one element"
    return {
        "model": model,
        # The faster of the two that serve Gemini: 0.62 against 1.05 s in the median, 0.85 against 3.96 at worst (23 calls each).
        "provider": {"order": ["google-ai-studio"], "allow_fallbacks": True},
        "state": [
            f"A program operates this computer. The screenshot shows the screen now; its labels are the ids of the elements.\n"
            f"Expected change: {guard}\nNext step, if it happened: {following}",
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{picture}"}},
        ],
        "questions": {
            "happened": {"type": "noul",
                         "instructions": "Does the screenshot show that the expected change has happened?",
                         "criteria": {"true": "It is plainly visible", "false": "It is not visible, only partly, or unclear"}},
            "kind": {"type": "choice", "instructions": "What kind of action is the next step?", "criteria": _KINDS},
            "target": {"type": "choice", "instructions": "On which element is the next step done?", "criteria": criteria},
        },
    }


def read_answer(body):
    """{"happened", "kind", "kind_sure", "target", "target_sure"} of a reply. Raises when an answer is missing."""
    answers = body["answers"]

    def picked(name):
        answer = answers[name]
        sure = answer.get("confidence")
        if sure is None:
            sure = (answer.get("probabilities") or {}).get(answer["choice"], 0.0)
        return str(answer["choice"]), round(float(sure), 4)

    (kind, kind_sure), (target, target_sure) = picked("kind"), picked("target")
    return {"happened": round(float(answers["happened"]["noul"]), 4), "kind": kind, "kind_sure": kind_sure,
            "target": target, "target_sure": target_sure}


# ---------------------------------------------------------------------------
# What the main model did
# ---------------------------------------------------------------------------

def _calls(reply):
    out = []
    for call in (reply.get("tool_calls") or []) if isinstance(reply, dict) else []:
        arguments = call.get("arguments")
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except ValueError:
                arguments = {}
        out.append((str(call.get("name") or ""), arguments if isinstance(arguments, dict) else {}))
    return out


_NOTES = {"reasoning", "memory", "agent_memory"}
_LISTS = {"todo_list", "update_todo", "scratchpad"}


def first_action(calls):
    """{"kind", "tool", "target", "text", "calls"} of a turn: its first call that is not a note, and how many there are."""
    acts = [(name, arguments) for name, arguments in calls if name not in _NOTES | _LISTS]
    if not acts:
        return {"kind": "other", "tool": None, "target": None, "text": None, "calls": 0}
    name, arguments = acts[0]
    kind = "other"
    if name == "left_click":
        kind = {"1": "click", "2": "double_click"}.get(str(arguments.get("clicks", 1)), "other")
    elif name == "input":
        kind = "type"
    target = arguments.get("id")
    return {"kind": kind, "tool": name, "target": None if target is None else str(target),
            "text": arguments.get("text") if kind == "type" else None, "calls": len(acts)}


def same_place(one, other):
    """The middle of each box is in the other: a button and the text on it are one target."""
    def holds(box, inner):
        x, y = (inner[0] + inner[2]) / 2, (inner[1] + inner[3]) / 2
        return box[0] <= x <= box[2] and box[1] <= y <= box[3]
    return bool(one and other) and holds(one, other) and holds(other, one)


def compare(answer, act, options, following):
    """What the log says of a step: was the decision model's action the main model's first one?"""
    chosen, taken = options.get(answer["target"]), options.get(act["target"])
    same_target = answer["target"] == act["target"] or same_place(chosen and chosen["box"], taken and taken["box"])
    quoted = [next(filter(None, q)) for q in _QUOTED.findall(following)]
    # Only text the note gives word for word can be typed without the main model; the name of the field is quoted too.
    texts = [q for q in quoted if not chosen or q.casefold() != chosen["name"].casefold()]
    text = texts[0] if len(texts) == 1 else None
    can = answer["kind"] in ("click", "double_click") or answer["kind"] == "type" and text is not None
    final = bool(_FINAL.search(f"{following} {chosen['name'] if chosen else ''}"))
    return {"possible": bool(can and chosen and not final), "final": final,
            "same_kind": answer["kind"] == act["kind"], "same_target": bool(same_target),
            "same_text": answer["kind"] != "type" or text == act["text"],
            "target_name": chosen and chosen["name"], "main_target_name": taken and taken["name"]}


# ---------------------------------------------------------------------------
# Beside the run
# ---------------------------------------------------------------------------

class _Shadow:
    def __init__(self, agent, model, key, path):
        self.agent, self.model, self.path = agent, model, path
        self.session = requests.Session()
        self.session.headers["Authorization"] = f"Bearer {key}"
        self.lock = threading.Lock()
        self.run, self.step, self.note = uuid.uuid4().hex[:8], 0, None
        self.ask_main, self.process = agent.llm_manager.send_request, agent.process_request
        agent.llm_manager.send_request = self.send_request
        agent.process_request = self.process_request
        threading.Thread(target=self.connect, name="decision-shadow", daemon=True).start()
        logger.info("shadow decisions of %s go to %s", model, path)

    def connect(self):
        """Open the connection ahead, so that the first decision is not timed with it."""
        try:
            self.session.get("https://openrouter.ai/api/v1/key", timeout=10)
        except Exception:
            logger.debug("no connection ahead of the first decision", exc_info=True)

    def process_request(self, task):
        self.run, self.step, self.note = uuid.uuid4().hex[:8], 0, None      # a note of the last task is stale
        return self.process(task)

    def send_request(self, messages, picture=None):
        row = None
        try:
            row = self.begin(picture) if picture else None
        except Exception:
            logger.warning("no shadow decision for this step", exc_info=True)
        began = time.perf_counter()
        reply = self.ask_main(messages, picture)
        seconds = time.perf_counter() - began
        try:
            calls = _calls(reply)
            notes = [a["next_goal"] for name, a in calls if name in _NOTES and a.get("next_goal")]
            if calls:
                self.note = notes[-1] if notes else None
            if row:
                row["main_s"], row["act"] = round(seconds, 3), first_action(calls)
                self.half_done(row)
        except Exception:
            logger.warning("shadow decision not logged", exc_info=True)
        return reply

    def begin(self, picture):
        self.step += 1
        row = {"at": round(time.time(), 1), "run": self.run, "step": self.step, "decision_model": self.model,
               "main_model": getattr(self.agent.llm_manager, "model_short_name", None), "halves": 1}
        skipped = why_not(self.note)
        if skipped:
            row["skipped"] = skipped
            if self.note:
                row["note"] = str(self.note)[-300:]
            return row
        guard, following = read_next(self.note)
        # Taken now: the scanner fills its map anew at the next scan.
        options = candidates(dict(self.agent.scanner.get_elements_mapping()), following)
        row.update(guard=guard, next=following, options=options, halves=2)
        threading.Thread(target=self.decide, args=(row, picture), name="decision-shadow", daemon=True).start()
        return row

    def decide(self, row, picture):
        try:
            body = request_body(self.model, row["guard"], row["next"], row["options"], picture)
            began = time.perf_counter()
            response = self.session.post(URL, json=body, timeout=(5, 20))
            row["decision_s"] = round(time.perf_counter() - began, 3)
            if response.status_code >= 400:
                row["error"] = f"HTTP {response.status_code}: {response.text[:300]}"
            else:
                said = response.json()
                row["answer"], row["usage"] = read_answer(said), said.get("usage")
                row["served_by"] = said.get("provider")
        except Exception as e:
            row["error"] = f"{type(e).__name__}: {e}"[:300]
        try:
            self.half_done(row)
        except Exception:
            logger.warning("shadow decision not logged", exc_info=True)

    def half_done(self, row):
        """The main model and the decision model each come here once; the later of them writes the line."""
        with self.lock:
            row["halves"] -= 1
            if row["halves"]:
                return
            options, act = row.pop("options", {}), row["act"]
            if row.get("answer"):
                row.update(compare(row["answer"], act, options, row["next"]))
                row["elements"] = len(options)
            act.pop("text")                          # what is typed may be a secret
            del row["halves"]
            with open(self.path, "a", encoding="utf-8") as log:
                log.write(json.dumps(row, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------------------
# The report
# ---------------------------------------------------------------------------

def would_act(row, sure):
    answer = row.get("answer")
    return bool(answer and row["possible"] and
                min(answer["happened"], answer["kind_sure"], answer["target_sure"]) >= sure)


def agrees(row):
    return row["same_kind"] and row["same_target"] and row["same_text"]


def summary(rows):
    """The numbers of the report. `net_s` is what acting on the decisions would have saved: a main call is saved only where
    its turn was that one action, and not twice in a row (after a saved call there is no new note to go by); each step that
    was asked about and not saved costs the decision model's time."""
    rows = sorted(rows, key=lambda r: (r["run"], r["step"]))
    asked = [r for r in rows if "skipped" not in r]
    answered = [r for r in asked if r.get("answer")]
    times = sorted(r["decision_s"] for r in answered)
    skipped = {}
    for r in rows:
        if "skipped" in r:
            skipped[r["skipped"]] = skipped.get(r["skipped"], 0) + 1
    out = {"runs": len({r["run"] for r in rows}), "steps": len(rows), "main_s": round(sum(r["main_s"] for r in rows), 1),
           "asked": len(asked), "failed": len(asked) - len(answered), "not_asked": skipped,
           "decision_median_s": times[len(times) // 2] if times else None, "decision_slowest_s": times[-1] if times else None,
           "cost": round(sum(float((r.get("usage") or {}).get("cost") or 0) for r in answered), 6), "levels": []}
    for sure in SURE:
        acts = [r for r in answered if would_act(r, sure)]
        saved, net, last = 0, 0.0, None
        for r in asked:
            good = r in acts and agrees(r) and r["act"]["calls"] == 1 and last != (r["run"], r["step"] - 1)
            net += (r["main_s"] if good else 0.0) - r.get("decision_s", 0.0)
            if good:
                saved, last = saved + 1, (r["run"], r["step"])
        out["levels"].append({"sure": sure, "acts": len(acts), "same": sum(map(agrees, acts)),
                              "different": sum(not agrees(r) for r in acts), "calls_saved": saved, "net_s": round(net, 1)})
    return out


def report(path):
    with open(path, encoding="utf-8") as log:
        rows = [json.loads(line) for line in log if line.strip()]
    if not rows:
        print("The log is empty.")
        return
    s = summary(rows)
    print(f"{s['runs']} runs, {s['steps']} steps, main model {s['main_s']} s in all")
    print(f"asked: {s['asked']}, failed: {s['failed']}, not asked: {s['not_asked'] or 0}")
    print(f"decision model: median {s['decision_median_s']} s, slowest {s['decision_slowest_s']} s, cost ${s['cost']}")
    print("\nsure   would act   same   different   calls saved   net seconds saved")
    for row in s["levels"]:
        print(f"{row['sure']:<6} {row['acts']:>9} {row['same']:>6} {row['different']:>11} {row['calls_saved']:>13} {row['net_s']:>19}")
    different = [r for r in rows if would_act(r, SURE[0]) and not agrees(r)]
    if different:
        print("\nWhere it would have done something else (the main model is not always the one that is right):")
    for r in different[-20:]:
        a = r["answer"]
        print(f"  {r['run']}/{r['step']} sure {min(a['happened'], a['kind_sure'], a['target_sure'])}: {a['kind']} '{r['target_name']}'"
              f", main: {r['act']['tool']} '{r['main_target_name']}'  | next: {r['next'][:110]}")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) > 1:
        report(sys.argv[1])
    else:
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
        report(_log_path())
