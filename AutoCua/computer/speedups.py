"""Optional ways to make a computer-use run faster. Each is off unless its environment variable is set.

    AUTOCUA_SMALL_MODEL=google/gemini-3.6-flash
        A step that follows a clean step goes to this model. The first step, and every step after a result with an
        error, an unverified or a skipped action, goes to the run's own model. AUTOCUA_SMALL_EFFORT: its thinking
        (default "minimal").
    AUTOCUA_INSTANT=1
        A task that is exactly one of a few short commands ("open notepad", "new tab") is done without a model.
    AUTOCUA_STREAM=1
        The reply is streamed, and each input call is run as soon as it is complete, before the reply ends.

    AUTOCUA_DECISION_MODEL=google/gemini-decision-2
        Changes nothing in the run: a decision model is asked beside it, and its answers are logged (decision_shadow.py).

The model routing and the streaming work on OpenRouter only. AgentService calls attach() once, when it is made.
"""
import json
import logging
import os
import re

import requests

from . import decision_shadow

logger = logging.getLogger(__name__)

# Tools that may run before the reply is complete: input on the screen, and notes of the run's own.
_EARLY = {"left_click", "right_click", "input", "typewrite", "hotkey", "scroll", "todo_list", "update_todo"}
# Those of them that act on the screen.
_SCREEN = {"left_click", "right_click", "input", "typewrite", "hotkey", "scroll"}
_TROUBLE = re.compile(r'"status": ?"(error|skipped|stopped)"|"verification": ?"unverified"|^error:|unknown tool')


def attach(agent):
    """Wrap the parts of this agent that the set variables ask for."""
    decision_shadow.attach(agent)
    small = os.environ.get("AUTOCUA_SMALL_MODEL", "").strip()
    stream = os.environ.get("AUTOCUA_STREAM", "").strip() == "1"
    if os.environ.get("AUTOCUA_INSTANT", "").strip() == "1" and agent.control == "full":
        _instant_first(agent)
    if not (small or stream):
        return
    if agent.llm_manager.provider != "openrouter":
        logger.warning("AUTOCUA_SMALL_MODEL and AUTOCUA_STREAM work on OpenRouter only")
        return
    early = _Early(agent) if stream and agent.control == "full" else None
    client = agent.llm_manager.provider_instance
    client.session = _Session(client.session, small, early)


# ---------------------------------------------------------------------------
# The HTTP session: model routing and streaming
# ---------------------------------------------------------------------------

def _text(content):
    if isinstance(content, list):
        return "\n".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
    return str(content or "")


def clean_step(messages):
    """True when there is an earlier step and every result of the last one went well."""
    for index in range(len(messages) - 1, -1, -1):
        if messages[index].get("role") == "assistant":
            results = [m for m in messages[index + 1:] if m.get("role") == "tool"]
            return bool(results) and not any(_TROUBLE.search(_text(m.get("content"))) for m in results)
    return False


class _Session:
    def __init__(self, real, small, early):
        self.real, self.small, self.early = real, small, early
        self.routed = {"small": 0, "main": 0}

    def __getattr__(self, name):
        return getattr(self.real, name)

    def post(self, url, *args, **kwargs):
        body = kwargs.get("json")
        if not isinstance(body, dict) or not body.get("tools"):
            return self.real.post(url, *args, **kwargs)
        if self.small and clean_step(body.get("messages") or []):
            routed = dict(body, model=self.small,
                          reasoning={"effort": os.environ.get("AUTOCUA_SMALL_EFFORT", "minimal")})
            response = self._send(url, args, dict(kwargs, json=routed))
            if response.status_code < 400:
                self.routed["small"] += 1
                logger.info("routed to %s", self.small)
                return response
            logger.warning("%s refused the step (%s); asking %s", self.small, response.status_code, body.get("model"))
        self.routed["main"] += 1
        return self._send(url, args, kwargs)

    def _send(self, url, args, kwargs):
        if not self.early:
            return self.real.post(url, *args, **kwargs)
        self.early.begin()
        body = dict(kwargs["json"], stream=True)
        response = self.real.post(url, *args, **dict(kwargs, json=body, stream=True))
        if response.status_code >= 400:
            return response
        with response:
            return _Reply(assemble(response.iter_lines(), self.early.call))


class _Reply:
    """What the provider reads of a response: the body an unstreamed request would have given."""
    status_code = 200

    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self.body


def _merge_detail(details, part):
    """One streamed piece of `reasoning_details` into the list: pieces of one block share index and type."""
    for block in details:
        if block.get("index") == part.get("index") and block.get("type") == part.get("type"):
            for key, value in part.items():
                if key in ("text", "summary", "data") and isinstance(value, str):
                    block[key] = (block.get(key) or "") + value
                elif value is not None:
                    block[key] = value
            return
    details.append(dict(part))


def assemble(lines, on_call=None):
    """A streamed chat completion as one response body. `on_call(call)` hears each tool call, in order, once
    its arguments are complete."""
    content, details, calls, usage, told = [], [], {}, {}, 0
    for line in lines:
        if not line.startswith(b"data:"):
            continue
        data = line[5:].strip()
        if data == b"[DONE]":
            break
        chunk = json.loads(data)
        if chunk.get("error"):
            raise requests.exceptions.RequestException(f"error in the stream: {chunk['error']}")
        usage = chunk.get("usage") or usage
        delta = (chunk.get("choices") or [{}])[0].get("delta") or {}
        content.append(delta.get("content") or "")
        for part in delta.get("reasoning_details") or []:
            _merge_detail(details, part)
        for piece in delta.get("tool_calls") or []:
            call = calls.setdefault(piece.get("index", 0),
                                    {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
            call["id"] = piece.get("id") or call["id"]
            function = piece.get("function") or {}
            call["function"]["name"] = function.get("name") or call["function"]["name"]
            call["function"]["arguments"] += function.get("arguments") or ""
        while on_call and told in calls and _complete(calls[told]):
            on_call(calls[told])
            told += 1
    message = {"role": "assistant", "content": "".join(content),
               "tool_calls": [calls[i] for i in sorted(calls)]}
    if details:
        message["reasoning_details"] = details
    return {"choices": [{"message": message}], "usage": usage}


def _complete(call):
    try:
        return bool(call["function"]["name"]) and isinstance(json.loads(call["function"]["arguments"]), dict)
    except ValueError:
        return False


class _Early:
    """Runs the first input calls of a reply while the rest of it is still coming. route_action, asked for the
    whole turn afterwards, gets their results back instead of running them again."""

    def __init__(self, agent):
        self.agent, self.done, self.held, self.open = agent, [], [], False
        self.controller = agent.controller
        self.route = self.controller.route_action
        self.controller.route_action = self.route_action

    def begin(self):
        self.done, self.held, self.open, self.seen_notes = [], [], True, False

    def call(self, raw):
        if not self.open:
            return
        from AutoCua.computer import service
        agent = self.agent
        arguments = json.loads(raw["function"]["arguments"])
        steps = service.tool_calls_to_steps(
            [{"id": raw["id"], "name": raw["function"]["name"], "arguments": arguments}],
            allowed=agent._allowed_tools, defaults_map=agent._action_defaults, track_params=agent._track_params)
        actions, rejects = steps[0], steps[2]
        if rejects or not actions:
            self.open = False
            return
        action = actions[0]
        if action.get("type") == agent._notes_tool:
            self.seen_notes = True              # the step's notes come first; nothing runs before them
            return
        if not self.seen_notes or action.get("type") not in _EARLY:
            self.open = False
            return
        # A call runs only once a later screen call is here: the last one of a turn is left for route_action,
        # where `finish` takes its proof from it.
        if action.get("type") in _SCREEN:
            held, self.held = self.held, []
            for earlier in held:
                if self.open:
                    self._run(earlier)
        self.held.append(action)

    def _run(self, action):
        agent = self.agent
        if agent.stop_event is not None and agent.stop_event.is_set():
            self.open = False
            return
        if not self.done:
            self.controller.set_elements(agent.scanner.get_elements_mapping(), agent.scanner.application_name)
        result = self.route([action])
        self.done.append((action, result, self.controller.next_scan_wait))
        if result.get("status") != "success" or result.get("dialog"):
            self.open = False
        logger.info("ran %s before the reply was complete", action.get("type"))

    def route_action(self, actions):
        done, self.done, self.held, self.open = self.done, [], [], False
        if not done:
            return self.route(actions)
        results = [result for _, result, _ in done]
        rest = list(actions)[len(done):]
        last = results[-1]
        waits = [wait for _, _, wait in done]
        if rest and (last.get("status") != "success" or last.get("dialog")):
            why = (f"Not run: the dialog '{last['dialog']}' opened before it." if last.get("dialog")
                   else "Not run: the call before it failed.")
            results += [{"status": "skipped", "action": a.get("type"), "message": why} for a in rest]
        elif rest:
            unseen = [r for r in results if r.get("action") in _SCREEN and r.get("verification") != "verified"]
            refused = [a for a in rest if unseen and a.get("type") == "finish"]
            rest = [a for a in rest if a not in refused]
            answer = self.route(rest) if rest else {"status": "success", "action": "multiple", "results": []}
            if answer.get("status") == "stopped":
                return answer
            if answer.get("action") == "done":          # `finish` ended the run: it stays one
                self.controller.next_scan_wait = 0.0
                return {**answer, "results": results + answer.get("results", [])}
            results += answer["results"] if "results" in answer else [answer]
            waits.append(self.controller.next_scan_wait)
            results += [{"status": "skipped", "action": "finish",
                         "message": "Not run: a call before it was not verified."} for _ in refused]
        self.controller.next_scan_wait = 0.0 if all(wait == 0.0 for wait in waits) else None
        if len(results) == 1:
            return results[0]
        return {"status": "success", "action": "multiple", "results": results}


# ---------------------------------------------------------------------------
# Instant commands
# ---------------------------------------------------------------------------

_KEYS = {"new tab": "ctrl+t", "next tab": "ctrl+tab", "previous tab": "ctrl+shift+tab", "scroll down": "pagedown",
         "scroll up": "pageup", "zoom in": "ctrl+=", "zoom out": "ctrl+-", "undo": "ctrl+z"}
_OPEN = re.compile(r"^open (?:the )?([\w .+-]{2,40}?)(?: app)?$")


def match_instant(task):
    """("keys", combo), ("open", name) or None. Only a task that is the command and nothing more."""
    said = " ".join(str(task or "").lower().split()).rstrip(".!")
    if said in _KEYS:
        return "keys", _KEYS[said]
    found = _OPEN.match(said)
    if found and not re.search(r"\b(and|then|in|on|to|with|for)\b", found.group(1)):
        return "open", found.group(1)
    return None


def open_app(name):
    """Start the app of the Start menu that has exactly this name. False when there is none."""
    import comtypes.client

    folder = comtypes.client.CreateObject("Shell.Application", dynamic=True).NameSpace("shell:AppsFolder")
    items = folder.Items()
    for index in range(items.Count):
        item = items.Item(index)
        if item.Name.lower() == name:
            os.startfile("shell:AppsFolder\\" + item.Path)
            return True
    return False


def _instant_first(agent):
    ask_the_model = agent.process_request

    def process_request(task):
        command = match_instant(task)
        if command:
            kind, value = command
            try:
                if kind == "keys":
                    done = agent.controller.route_action([{"type": "hotkey", "value": value}])["status"] == "success"
                else:
                    done = open_app(value)
            except Exception:
                logger.warning("instant command failed; asking the model", exc_info=True)
                done = False
            if done:
                message = f"Done without a model: {kind} {value}"
                print(message)
                return {"status": "success", "message": message}
        return ask_the_model(task)

    agent.process_request = process_request
