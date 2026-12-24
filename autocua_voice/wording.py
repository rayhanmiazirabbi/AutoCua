"""What becomes of a dictated text: names as the user writes them, spoken signs, and edits like "replace Tom with Jim". Text in, text
out; standard library only."""

from __future__ import annotations

import re
from typing import Any

from .mapping import LETTERS, normal, plain

MOST = 300
SIGNS = [{"say": say, "write": write} for say, write in (
    ("comma, কমা", ","), ("full stop", "."), ("দাঁড়ি", "।"), ("question mark, প্রশ্নবোধক চিহ্ন", "?"),
    ("exclamation mark, exclamation point, বিস্ময় চিহ্ন", "!"), ("colon", ":"), ("semicolon", ";"), ("open bracket, open parenthesis", "("),
    ("close bracket, close parenthesis", ")"), ("open quote", "“"), ("close quote", "”"), ("hyphen", "-"), ("at sign", "@"), ("hashtag", "#"),
    ("percent sign", "%"), ("smiley emoji, smile emoji", "😊"), ("laughing emoji", "😂"), ("heart emoji", "❤"), ("thumbs up emoji", "👍"),
    ("sad emoji", "😢"), ("fire emoji", "🔥"), ("party emoji", "🎉"), ("folded hands emoji, thank you emoji", "🙏"), ("thinking emoji", "🤔"),
    ("wink emoji", "😉"))]
_CLOSES, _OPENS, _JOINS, _STOPS = ",.?!:;)]}।…”%", "([{“#", "-/@_", ".?!।"
_COUNT = {word: count for count, words in enumerate(("one a এক একটা একটি", "two দুই দুইটা দুটি দুটো", "three তিন তিনটা তিনটি", "four চার চারটা চারটি",
                                                    "five পাঁচ পাঁচটা পাঁচটি", "six", "seven", "eight", "nine", "ten"), 1) for word in words.split()}


def pairs_checked(given: Any, names: bool = False) -> list[dict[str, str]]:
    """{"say", "write"} each: spoken signs, or `names`, whose `say` (what is heard instead) can be empty."""
    if not isinstance(given, list) or len(given) > MOST:
        raise ValueError(f"This is a list of at most {MOST}.")
    made, seen = [], set()
    for one in given:
        if not isinstance(one, dict) or not all(isinstance(one.get(key), str) for key in ("say", "write")):
            raise ValueError("Each has say and write.")
        write = one["write"].strip()
        phrases = [part for part in (" ".join(normal(part).split()) for part in one["say"].split(",")) if plain(part)]
        if not write or len(write) > 100 or len(one["say"]) > 300 or any(ord(c) < 32 for c in write):
            raise ValueError("What is written is one short line of text.")
        if not phrases and not names:
            raise ValueError(f"Say which words stand for {write}.")
        for phrase in phrases:
            if plain(phrase) in seen:
                raise ValueError(f"\"{phrase}\" is there twice.")
            seen.add(plain(phrase))
        made.append({"say": ", ".join(phrases), "write": write})
    return made


def _said(phrase: str) -> str:
    """A pattern for these words, whatever signs are between them."""
    return rf"(?<![{LETTERS}])" + rf"[^{LETTERS}\n]+".join(re.escape(word) for word in re.findall(rf"[{LETTERS}'’]+", normal(phrase))) + rf"(?![{LETTERS}])"


class Wording:
    def __init__(self, names: list[dict[str, str]] | None = None, signs: list[dict[str, str]] | None = None):
        self._names = [(re.compile(_said(phrase), re.I), one["write"]) for one in names or []
                       for phrase in sorted([one["write"], *one["say"].split(",")], key=len, reverse=True) if plain(phrase)]
        self._signs = {plain(phrase): one["write"] for one in signs or [] for phrase in one["say"].split(",") if plain(phrase)}
        every = "|".join(_said(phrase) for phrase in sorted(self._signs, key=len, reverse=True))
        self._sign = re.compile(rf"(?P<word>\bthe word )?(?P<sign>{every})", re.I) if every else None

    def names(self, text: str) -> str:
        text = normal(text)
        for pattern, write in self._names:
            text = pattern.sub(lambda _found, write=write: write, text)
        return text

    def written(self, text: str) -> str:
        """The text with its names and signs. "The word comma" stays a word."""
        text = self.names(text)
        if not self._sign:
            return text
        made, at = "", 0
        for found in self._sign.finditer(text):
            before, sign = text[at:found.start()], self._signs[plain(found["sign"])]
            if found["word"]:
                made += before + found["sign"]
                at = found.end()
                continue
            made = _joined(made, before)
            after = re.match(r"[,.?!:;।…]+", text[found.end():])       # the recognizer's own signs around the spoken one
            at = found.end() + (after.end() if after else 0)
            if sign[0] in _CLOSES:
                made = re.sub(r"[\s,.?!:;।…]+$", "", made) + sign
            elif sign[0] in _JOINS:
                made = re.sub(r"[\s,.]+$", "", made) + sign
            else:
                made = re.sub(r",\s*$", " ", made).rstrip(" ") + (" " if made.strip() and made.rstrip()[-1] not in _OPENS else "") + sign
        return _joined(made, text[at:]).strip(" ")


def _joined(made: str, more: str) -> str:
    """The next words after a sign: with the space, and the capital letter, that belong there."""
    if not made or not more.strip():
        return made + (more if not made else "")
    words = more.lstrip(" ")
    if made[-1] in _OPENS or made[-1] in _JOINS:
        return made + words
    if made[-1] in _STOPS:
        words = words[0].upper() + words[1:]
    return made + " " + words


def attached(before: str, text: str) -> str:
    """`text` typed after `before`: a sign goes to the word before it."""
    if text[:1] in tuple(",.?!:;।"):        # it takes the place of the one that is there
        return re.sub(r"[ ,.।]+$", "", before) + text
    if text[:1] in tuple(_CLOSES):
        return before.rstrip(" ") + text
    return before + (" " if before and not before[-1].isspace() and before[-1] not in _OPENS else "") + text


# ---- edits

_REPLACE = (re.compile(r"(?:please )?(?:replace|correct) (?P<both>.+)", re.I), (" with ", " by ")), (re.compile(r"(?:please )?change (?P<both>.+)", re.I), (" to ", " into "))
_REPLACE_BN = re.compile(r"(?P<old>.+?)(?:[- ]?এর|র)? (?:বদলে|জায়গায়|জায়গায়) (?P<new>.+?) (?:লেখো|লিখো|লেখ|দাও|বসাও)")
_LAST = re.compile(r"(?:please )?(?:delete|remove|erase) (?:the )?last (?:(?P<count>\w+) )?(?P<what>word|sentence)s?", re.I)
_LAST_BN = re.compile(rf"শেষ (?:(?P<count>[{LETTERS}]+) )?(?P<what>শব্দ|বাক্য)(?:টা|টি|গুলো)? (?:মুছে দাও|মুছে ফেলো|মোছো|মুছো|ডিলিট করো)")
_CAPITAL = re.compile(r"(?:please )?capitali[sz]e (?P<what>.+)", re.I)


def edited(sentence: str, text: str) -> str | None:
    """`text` after what the sentence says. None when it is no edit, or is about words that are not there: then it is only a sentence."""
    said, text_now = normal(sentence).strip().rstrip(".!।? "), text.rstrip()
    end = text[len(text_now):]
    if not text_now:
        return None
    for pattern, between in _REPLACE:
        if whole := pattern.fullmatch(said):
            both = whole["both"]
            for middle in between:
                for at in (found.start() for found in re.finditer(middle, both, re.I)):
                    if (made := _replaced(text, both[:at], both[at + len(middle):])) is not None:
                        return made
    if (found := _REPLACE_BN.fullmatch(said)) and (made := _replaced(text, found["old"], found["new"])) is not None:
        return made
    if found := _LAST.fullmatch(said) or _LAST_BN.fullmatch(said):
        given = (found["count"] or "one").lower()
        count = int(given) if given.isdigit() else _COUNT.get(given, 0)
        if not count:
            return None
        cut = (r"\s*\S+" if found["what"] in ("word", "শব্দ") else r"\s*[^.?!।]+[.?!।]*") + "$"
        for _ in range(min(count, 100)):
            text_now = re.sub(cut, "", text_now).rstrip()
        return text_now + (end or " ") if text_now else ""
    if found := _CAPITAL.fullmatch(said):
        what = found["what"]
        if plain(what) in ("that", "last word", "the last word"):
            what = re.sub(rf"[^{LETTERS}]+$", "", text_now).split()[-1:]
            what = what[0] if what else ""
        if places := _places(text, what):
            start, stop = places[-1]
            return text[:start] + re.sub(rf"(?<![{LETTERS}'’])\w", lambda letter: letter[0].upper(), text[start:stop]) + text[stop:]
    return None


def _places(text: str, words: str) -> list[tuple[int, int]]:
    return [found.span() for found in re.finditer(_said(words), text, re.I)] if plain(words) else []


def _replaced(text: str, old: str, new: str) -> str | None:
    """The last place counts: that is what was just said."""
    old, new, places = old.strip(" ,\"“”"), new.strip(" ,\"“”"), _places(text, old)
    if not places or not new:
        return None
    start, stop = places[-1]
    return text[:start] + new + text[stop:]


# ---- texts with blanks

_BLANK = re.compile(r"\{([^{}\n]{1,40})\}")


def blanks(text: str) -> list[str]:
    """In turn: text, the name of a blank, text, ..."""
    return _BLANK.split(text)
