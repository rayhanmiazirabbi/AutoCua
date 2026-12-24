"""What is said, compared with commands: the built-in ones, the user's own and the wake word. Standard library only."""

from __future__ import annotations

import difflib
import re
import unicodedata
import urllib.parse
from dataclasses import dataclass
from typing import Any, Callable

from .keyboard import keys_of

_WHOM = r"(?: (?:it|that|all|everything|autocua|(?:all |the |all the )?agents?))?"
# \w has no vowel signs, without which Bengali and its neighbours fall apart. The two left out are full stops.
LETTERS = r"\w\u0900-\u0963\u0966-\u0dff\u200c\u200d"
_KINDS = (
    ("stop", rf"(?:stop|halt|abort){_WHOM}(?: right)?(?: now)?|emergency stop"
             r"|থাম|থামো|থামুন|থামাও|স্টপ|(?:সব|সবকিছু|সব কিছু|এজেন্ট) (?:থামাও|থামান|বন্ধ করো|বন্ধ কর|বন্ধ করুন)"),
    ("resume", rf"(?:resume|unstop){_WHOM}|let (?:the )?agents act(?: again)?"),
    ("cancel", r"(?:cancel|end)(?: (?:it|that|(?:the |this )?(?:run|task|agent)))?|বাতিল(?: করো| কর| করুন)?|ক্যানসেল"),
    ("status", r"status|(?:what is|what's|whats) (?:the |your )?status(?: of (?:the )?(?:server|agents?|autocua))?|(?:what is|what's|whats) running"
               r"|what are you doing|is the server running|স্ট্যাটাস|অবস্থা কী|কী চলছে"),
)
_POLITE = re.compile(r"^(?:(?:please|hey|ok|okay|autocua|can you|could you|would you)\s+)+|(?:\s+please)+$")
DOES = {"open": "a program, file, folder or web address", "keys": "keys, like Ctrl+Shift+T", "type": "a text to type where the cursor is",
        "run": "a command line", "agent": "a task for an agent", "dictate": "nothing more: it starts dictating"}
MOST = 200                      # commands


def normal(text: str) -> str:
    """One spelling for letters that can be written in two ways."""
    return unicodedata.normalize("NFC", text)


def plain(text: str) -> str:
    text = re.sub(rf"[^{LETTERS}' ]+", " ", normal(text).lower().replace("’", "'").replace("auto cua", "autocua"))
    text = re.sub(r"\s+", " ", text).strip()
    text = _POLITE.sub("", text)
    return re.sub(rf"^([{LETTERS}]+)(?: \1)+$", r"\1", text)      # "stop, stop, stop"


def kind_of(text: str) -> str:
    """stop, resume, cancel, status, or task for anything else."""
    text = plain(text)
    return next((kind for kind, said in _KINDS if re.fullmatch(said, text)), "task")


def is_stop(text: str) -> bool:
    return kind_of(text) == "stop"


# ---- the user's own commands

def checked(given: Any) -> list[dict[str, Any]]:
    """The commands as they are kept: {"say", "do", "what", "ask"}. ValueError says what is wrong."""
    if not isinstance(given, list) or len(given) > MOST:
        raise ValueError(f"commands is a list of at most {MOST}.")
    made, seen = [], set()
    for one in given:
        if not isinstance(one, dict) or not all(isinstance(one.get(key), str) for key in ("say", "do", "what")):
            raise ValueError("A command has say, do and what.")
        say, does, what = " ".join(one["say"].split()), one["do"], one["what"].strip()
        phrases = [part.strip() for part in say.split(",") if plain(part.replace("*", " x "))]
        if not phrases or len(say) > 300:
            raise ValueError("Say which words start the command.")
        if does not in DOES:
            raise ValueError(f"do is one of {', '.join(DOES)}.")
        if does == "dictate":
            what = ""
        elif not what or len(what) > 2000 or (does != "type" and any(ord(c) < 32 for c in what)):
            raise ValueError(f"This needs {DOES[does]}.")
        if does == "keys":
            keys_of(what)
        for phrase in phrases:
            if is_stop(phrase):
                raise ValueError(f"\"{phrase}\" always stops the agents. Take other words.")
            if phrase.count("*") > 1 or phrase.strip(" *") == "":
                raise ValueError("One * can stand for any words, next to words of your own.")
            if plain(phrase.replace("*", " x ")) in seen:
                raise ValueError(f"\"{phrase}\" is there twice.")
            seen.add(plain(phrase.replace("*", " x ")))
        # What is heard must not become a part of a command line, or of a path.
        if "*" in what and not (does in ("type", "agent") or (does == "open" and re.match(r"https?://[^/*]+/", what))):
            raise ValueError("What was said for * can go into a text, a task or a web address after its site, not in here.")
        if "*" in what and not all("*" in phrase for phrase in phrases):
            raise ValueError("There is a * in what it does, so each phrase needs one, too.")
        made.append({"say": ", ".join(phrases), "do": does, "what": what, "ask": one.get("ask") is True})
    return made


@dataclass
class Match:
    phrase: str
    do: str
    what: str
    ask: bool
    sure: bool = True           # False: only something like it was said
    filled: bool = False        # words of the user are in it


def find(commands: list[dict[str, Any]], text: str, like: float = 1.0) -> Match | None:
    """The command that is meant: by its words, else by its words with a *, else by the most similar one that reaches `like`."""
    said, best, second = plain(text), None, 0.0
    if not said:
        return None
    each = [(phrase.strip(), one) for one in commands for phrase in one["say"].split(",")]
    for phrase, one in each:
        if "*" not in phrase and plain(phrase) == said:
            return Match(phrase, one["do"], one["what"], one["ask"])
    for phrase, one in sorted(each, key=lambda pair: -len(pair[0])):        # the most exact first
        if "*" in phrase:
            before, after = (re.sub(rf"[^{LETTERS}' ]+", " ", normal(part).lower()).split() for part in phrase.split("*"))
            words = normal(text).split()
            bare = [re.sub(rf"[^{LETTERS}']+", "", word.lower().replace("’", "'")) for word in words]
            start = next((i for i in range(min(3, len(words))) if bare[i:i + len(before)] == before), None) if before else 0
            end = len(words) - len(after)
            if start is None or start + len(before) >= end or bare[end:] != after:
                continue
            if before and bare[:start] and plain(" ".join(bare[:start]) + " x") != "x":     # only polite words before it
                continue
            rest = " ".join(words[start + len(before):end]).strip(" ,.!?:;।")
            if not rest:
                continue
            put = urllib.parse.quote_plus(rest) if one["do"] == "open" else rest
            return Match(phrase, one["do"], one["what"].replace("*", put), one["ask"], filled="*" in one["what"])
    for phrase, one in each:
        if "*" not in phrase:
            alike = difflib.SequenceMatcher(None, plain(phrase), said, autojunk=False).ratio()
            if best is None or alike > best[0]:
                best, second = (alike, phrase, one), best[0] if best else 0.0
            else:
                second = max(second, alike)
    if best and best[0] >= like and best[0] > second:
        return Match(best[1], best[2]["do"], best[2]["what"], best[2]["ask"], sure=False)
    return None


# ---- words that do something while dictating

WORDS = {"send": "press Enter", "undo": "take the last phrase back", "clear": "take back all that was dictated", "line": "begin a new line",
         "paragraph": "leave a line free", "copy": "copy all that was dictated", "close": "stop listening", "keys": DOES["keys"],
         "type": "a text to type", "rewrite": "what a model shall do with the text"}
# What a model is told, by a short name. `what` of a rewrite is one of these, or the user's own words.
REWRITES = {
    "fix": "Correct spelling, grammar and punctuation, and words that were clearly misheard. Leave out filler words and false starts. Change nothing else.",
    "formal": "Make it formal and polite. Keep all it says.", "friendly": "Make it warm and friendly. Keep all it says.",
    "shorter": "Make it shorter. Keep what matters.", "english": "Translate it to natural English. If it is English, correct it.",
    "bengali": "Translate it to natural Bengali, in Bengali letters. If it is Bengali, correct it."}
DICTATION = [{"say": say, "do": do, "what": what} for say, do, *(what,) in ((*one, "")[:3] for one in (
    ("send, send it, send message, পাঠাও, সেন্ড", "send"),
    ("undo, undo that, scratch that, আনডু", "undo"),
    ("clear, clear all, clear that, ক্লিয়ার, সব মুছে দাও", "clear"),
    ("new line, next line, নতুন লাইন", "line"),
    ("new paragraph, next paragraph, নতুন প্যারা", "paragraph"),
    ("copy that, copy all, কপি করো", "copy"),
    ("stop, stop listening, stop dictation, close dictation, থামো, শোনা বন্ধ করো", "close"),
    ("fix that, fix the grammar, fix grammar, ঠিক করে দাও", "rewrite", "fix"),
    ("make it formal, make that formal", "rewrite", "formal"),
    ("make it friendly, make that friendly", "rewrite", "friendly"),
    ("make it shorter, make that shorter", "rewrite", "shorter"),
    ("translate to English, translate that to English, ইংরেজি করো, ইংরেজিতে অনুবাদ করো", "rewrite", "english"),
    ("translate to Bengali, translate that to Bengali, বাংলা করো, বাংলায় অনুবাদ করো", "rewrite", "bengali")))]
# What is different in some programs: the keys that send and that begin a line, when it types, and what a model does before sending.
PROGRAMS = [{"app": app, "send": send, "line": line, "when": "", "polish": ""} for app, send, line in (
    ("winword, wordpad, notepad, notepad++", "Enter", "Enter"), ("outlook, olk, thunderbird", "Ctrl+Enter", "Enter"), ("excel", "Enter", "Alt+Enter"))]


def words_checked(given: Any) -> list[dict[str, str]]:
    if not isinstance(given, list) or len(given) > MOST:
        raise ValueError(f"The words are a list of at most {MOST}.")
    made, seen = [], set()
    for one in given:
        if not isinstance(one, dict) or not all(isinstance(one.get(key), str) for key in ("say", "do", "what")):
            raise ValueError("A word has say, do and what.")
        say, does, what = " ".join(normal(one["say"]).split()), one["do"], one["what"]
        phrases = [part.strip() for part in say.split(",") if plain(part)]
        if not phrases or len(say) > 300 or "*" in say:
            raise ValueError("Say which words do it. There is no * here.")
        if does not in WORDS:
            raise ValueError(f"do is one of {', '.join(WORDS)}.")
        if does in ("keys", "type", "rewrite") and (not what.strip() or len(what) > 2000):
            raise ValueError(f"This needs {WORDS[does]}.")
        if does == "keys":
            keys_of(what)
        for phrase in phrases:
            if plain(phrase) in seen:
                raise ValueError(f"\"{phrase}\" is there twice.")
            seen.add(plain(phrase))
        made.append({"say": ", ".join(phrases), "do": does, "what": what if does in ("keys", "type", "rewrite") else ""})
    return made


def programs_checked(given: Any) -> list[dict[str, str]]:
    if not isinstance(given, list) or len(given) > MOST:
        raise ValueError(f"The programs are a list of at most {MOST}.")
    made, seen = [], set()
    for one in given:
        if not isinstance(one, dict) or not isinstance(one.get("app"), str) or not all(isinstance(value, str) for value in one.values()):
            raise ValueError("A program has app, send, line, when and polish.")
        names = [name for name in (part.strip().lower().removesuffix(".exe") for part in one["app"].split(",")) if name]
        if not names or any(re.search(r'[\\/:*?"<>|]', name) for name in names) or len(one["app"]) > 300:
            raise ValueError("Name the program by its file, like winword.exe.")
        for name in names:
            if name in seen:
                raise ValueError(f"{name} is there twice.")
            seen.add(name)
        found = {"app": ", ".join(names), **{key: one.get(key, "").strip() for key in ("send", "line", "when", "polish")}}
        for key in ("send", "line"):
            if found[key]:
                keys_of(found[key])
        if found["when"] not in ("", "release", "live") or found["polish"] not in ("", "off", *REWRITES):
            raise ValueError(f"when is release or live, polish is off, {', '.join(REWRITES)}.")
        made.append(found)
    return made


class Words:
    """Finds them. One counts when it is said alone, or is a sentence of its own: "send" within a sentence is only a word."""

    def __init__(self, given: list[dict[str, str]]):
        self._of = {plain(phrase): one for one in given for phrase in one["say"].split(",")}

    def find(self, text: str) -> dict[str, str] | None:
        return self._of.get(plain(text)) if self._of else None

    def split(self, text: str, also: Callable[[str, list[Any]], dict[str, str] | None] = lambda sentence, before: None) -> list[str | dict[str, str]]:
        """The text in parts: what is to be typed, and the words, in their order. `also` finds other sentences that do something."""
        if one := self.find(text):
            return [one]
        parts: list[str | dict[str, str]] = []
        for sentence in re.split(r"(?<=[.?!।…])\s+", text.strip()):
            if one := self.find(sentence) or also(sentence, parts):
                parts.append(one)
            elif sentence and parts and isinstance(parts[-1], str):
                parts[-1] += " " + sentence
            elif sentence:
                parts.append(sentence)
        return parts

    def begun(self, text: str) -> str:
        """The text without a last sentence that may become one of the words."""
        parts = re.split(r"(?<=[.?!।…])\s+", text)
        last = plain(parts[-1])
        return " ".join(parts[:-1]) if last and any(phrase.startswith(last) for phrase in self._of) else text


# ---- the wake word

def _bare(word: str) -> str:
    return re.sub(rf"[^{LETTERS}]+", "", normal(word).lower())


def wake_end(words: list[dict[str, Any]], wake: str) -> float:
    """The second at which the wake word ends, in words with their times."""
    for count in range(1, len(words) + 1):
        if after_wake(" ".join(word["text"] for word in words[:count]), wake) is not None:
            return words[count - 1]["end"]
    return words[-1]["end"] if words else 0.0


def after_wake(text: str, wake: str) -> str | None:
    """What was said after the wake word, "" when nothing was yet, None without it. It has to be near the start, with at most two words
    before it, and may be misheard a little."""
    want = [_bare(word) for word in wake.split()]
    words = [(word, _bare(word)) for word in text.split()]

    def alike(a: str, b: str) -> float:
        return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()
    for start in range(min(3, len(words))):
        for size in (len(want), len(want) + 1, len(want) - 1):      # "auto cua" and "autocua"
            part = [bare for _, bare in words[start:start + size]]
            if size < 1 or len(part) < size or not part[0]:
                continue
            if size == len(want) and all(alike(a, b) >= (0.75 if len(want) > 1 else 0.9) for a, b in zip(part, want)) \
                    or "".join(part) == "".join(want) \
                    or size != len(want) and part[0] == want[0] and alike("".join(part), "".join(want)) >= 0.88:
                return " ".join(word for word, _ in words[start + size:]).strip().lstrip(",.!?:;। ")
    return None


def wake_checked(wake: str) -> str:
    words = [_bare(word) for word in wake.split()]
    if not 1 <= len(words) <= 5 or not all(words) or sum(map(len, words)) < 6:
        raise ValueError("The wake word is one to five words with six letters or more, like hey computer.")
    if kind_of(wake) != "task":
        raise ValueError("The wake word cannot be a command.")
    return " ".join(wake.split())
