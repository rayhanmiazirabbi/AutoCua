"""rules.json: what is allowed, asked about or blocked. Everything is allowed that it does not name, except answering
Windows' own "Do you want to allow this app to make changes" for the user."""
import ntpath
import os

from . import state

ANSWERS = ("allow", "ask", "block")
TOOLS = ("shell", "adb", "browser", "agent_run", "files", "clipboard", "print")
DEFAULT = {
    "_help": [
        "Each rule is allow, ask or block. ask shows a question on your screen; no answer means no.",
        "default: programs that apps does not name.",
        "apps: by file name ('notepad.exe', any program of that name) or full path (that one only; it wins).",
        "tools: shell (commands), adb (Android), browser (Chrome tools), agent_run (starting an agent),",
        "files (writing, moving and deleting them with the file tools; reading is always allowed),",
        "clipboard (reading it and putting something on it), print (sending something to a printer).",
        "uac: allow or block. block leaves Windows' administrator prompts to you.",
        "Changes count at once. If this file has a mistake in it, everything is blocked until it is mended.",
    ],
    "default": "allow",
    "apps": {},
    "tools": {name: "allow" for name in TOOLS},
    "uac": "block",
}


class BadRules(ValueError):
    """rules.json cannot be used."""


def path():
    return state.folder() / "rules.json"


def write_default():
    if not path().exists():
        state.write_json(path(), DEFAULT)


def load():
    """The rules, with the defaults for what the file does not say. Raises BadRules, never guesses."""
    try:
        told = state.read_json(path())
    except (OSError, ValueError) as e:
        raise BadRules(f"{path()} cannot be read: {e}") from e
    apps, tools = told.get("apps", {}), told.get("tools", {})
    if not isinstance(apps, dict) or not isinstance(tools, dict):
        raise BadRules(f"{path()}: apps and tools must be objects")
    found = {"default": told.get("default", DEFAULT["default"]), "uac": told.get("uac", DEFAULT["uac"]),
             "tools": {**DEFAULT["tools"], **tools}, "apps": {_key(name): answer for name, answer in apps.items()}}
    unknown = set(found["tools"]) - set(TOOLS)
    if unknown:
        raise BadRules(f"{path()}: unknown tools: {', '.join(sorted(unknown))}")
    for name, answer in (("default", found["default"]), *found["tools"].items(), *found["apps"].items()):
        if answer not in ANSWERS:
            raise BadRules(f"{path()}: {name} is {answer!r}, not one of {', '.join(ANSWERS)}")
    if found["uac"] not in ("allow", "block"):
        raise BadRules(f"{path()}: uac is {found['uac']!r}, not allow or block")
    return found


def _key(name):
    name = os.path.expandvars(str(name)).strip()
    return ntpath.normcase(ntpath.normpath(name)) if name else name


def for_app(rules, exe):
    """The answer for a program by its path ("" when Windows would not say which it is)."""
    if not exe:         # it may be one that a rule names
        return "ask" if rules["apps"] and rules["default"] == "allow" else rules["default"]
    full = _key(exe)
    return rules["apps"].get(full) or rules["apps"].get(ntpath.basename(full)) or rules["default"]


def always(kind, name):
    """The user said "Always allow" to a question. kind: "apps" (name: its path) or "tools"."""
    load()              # never write over a file with a mistake in it
    told = state.read_json(path()) or dict(DEFAULT)
    told[kind] = {**told.get(kind, {}), name: "allow"}
    state.write_json(path(), told)
