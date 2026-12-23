"""The person at the computer: whether they are there, a notice or a question for them, and their clipboard."""

from __future__ import annotations

import os
import secrets
import threading
from typing import Any

import anyio
from mcp.types import CallToolResult
from PIL import Image as PILImage

from .agent_screen import _caller
from .core import _resize_image_to_jpeg_b64, _tool_err, _tool_ok, mcp
from .files import _answer, _path

_questions: dict[str, Any] = {}
_questions_lock = threading.Lock()


@mcp.tool()
async def user_presence() -> CallToolResult:
    """Whether the user is at the computer: `idle_seconds` since the last key or mouse move, `locked`, `active` (not locked, and something
    moved in the last minute), `busy_with` (a full-screen program, game or presentation) and the window `in_front`. Look here before you open windows
    or use the mouse on their desktop. Your own mouse and keys on their desktop count as moves."""

    def _run():
        from AutoCua.windows.engine import user

        return user.presence()

    return await _answer(_run)


@mcp.tool()
async def user_notify(message: str, title: str = "AutoCua", sound: bool = False) -> CallToolResult:
    """Show the user a notice by the clock on their computer: something is done, or needs them. It interrupts nothing and cannot be
    answered: for that use `user_ask`. Up to 255 characters, 63 for the title. `shown` false: Windows held it back (quiet hours, a
    locked screen, a full-screen program)."""

    def _run():
        from AutoCua.windows.engine import user

        if not message.strip():
            raise ValueError("Give a message")
        shown = user.notify(title.strip() or "AutoCua", message.strip(), sound)
        return {"shown": shown, **({"cut": True} if len(message.strip()) > 255 else {})}

    return await _answer(_run)


@mcp.tool()
async def user_ask(
    question: str | None = None, choices: list[str] | None = None, question_id: str | None = None, wait_seconds: float = 45.0,
    stays_minutes: float = 5.0, close: bool = False,
) -> CallToolResult:
    """Ask the user something on their own screen, with a button for each of `choices` (up to 5; Yes and No by themselves) and "Not now".
    `answer` is the choice they clicked, null without one; `why` then says not now, no answer, or waiting. It is answered only with a real
    mouse, never by you or through remote control programs.
    A call waits up to `wait_seconds` (50 at most), the question stays for `stays_minutes` (60 at most): with why "waiting", call again
    with the `question_id` to go on waiting, or with `close` to take it away. One question at a time.
    No answer is not a yes. An answer changes nothing in the user's rules."""

    def _run():
        from AutoCua.windows import safety
        from AutoCua.windows.safety import approval

        if question_id is None:
            text, given = (question or "").strip(), [str(c).strip() for c in (choices if choices is not None else ["Yes", "No"])]
            if not text or len(text) > 600:
                raise ValueError("question has 1 to 600 characters")
            if not 1 <= len(given) <= 5 or not all(given) or len(set(given)) != len(given) or max(map(len, given)) > 50:
                raise ValueError("choices: 1 to 5 different ones, of up to 50 characters each")
            number = secrets.token_hex(4)
            with _questions_lock:
                if any(not one.ended.is_set() for one in _questions.values()):
                    raise RuntimeError("Another question is on the user's screen: wait for its answer, or close it")
                _questions.clear()          # the ones before have their answers
                one = _questions[number] = approval.Question(caller, text, given, max(10.0, min(stays_minutes, 60.0) * 60))
        else:
            number = question_id
            with _questions_lock:
                one = _questions.get(number)
            if one is None:
                raise ValueError(f"No question {number!r}: another was asked since, or the server started again")
        if close:
            one.close()
            one.ended.wait(3)
        ended = one.ended.wait(max(0.0, min(wait_seconds, 50.0)))
        if one.why == "stopped":
            raise safety.Refused("stopped", safety.guard.STOPPED)
        if one.why == "failed":
            raise RuntimeError("The question could not be shown")
        return {"question_id": number, "answer": one.answer, **({"why": one.why if ended else "waiting"} if one.answer is None else {})}

    caller = _caller.get()
    return await _answer(_run)


# ---- the clipboard

@mcp.tool()
async def clipboard_get(max_chars: int = 20000, max_width: int = 1600, save_image_to: str | None = None) -> CallToolResult:
    """What is on the user's clipboard: text, a picture or files. It can be something private of theirs, so read it only when the task is
    about it. What a password manager copied is not given. `save_image_to`: a new .png file for the picture in its full size."""

    def _run():
        from AutoCua.windows.engine import clipboard

        from .files import _may_change

        if save_image_to:
            target = _path(save_image_to)
            if not target.lower().endswith(".png"):
                raise ValueError("save_image_to is the whole path of a .png file")
            if os.path.lexists(target):
                raise FileExistsError(f"{target} is there already")
        found = clipboard.read()
        told, picture = {"ok": True, "kind": found["kind"]}, None
        if "text" in found:
            told["text"], told["length"] = found["text"][:max(1, max_chars)], len(found["text"])
        if "files" in found:
            told["files"] = found["files"][:500]
        if "image" in found:
            image = found["image"]
            told["image_size"] = list(image.size)
            if save_image_to:
                _may_change("Save the clipboard's picture", target)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with open(target, "xb") as out:
                    image.save(out, "PNG")
                told["saved_to"] = target
            picture, _, _ = _resize_image_to_jpeg_b64(image, max_width=max_width)
        elif save_image_to:
            raise ValueError(f"There is no picture on the clipboard, but: {found['kind']}")
        return _tool_ok(told, picture)

    try:
        return await anyio.to_thread.run_sync(_run)
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")


@mcp.tool()
async def clipboard_set(
    text: str | None = None, image_path: str | None = None, files: str | list[str] | None = None,
) -> CallToolResult:
    """Put something on the user's clipboard, for them or for a program to paste: `text`, the picture in the file `image_path`, or `files`
    as Explorer copies them. One of the three. What was on it is gone, so do not do it while the user is at work without being asked."""

    def _run():
        from AutoCua.windows.engine import clipboard

        if sum(one is not None for one in (text, image_path, files)) != 1:
            raise ValueError("Give one of text, image_path and files")
        if text is not None:
            clipboard.write_text(text)
            return {"kind": "text", "length": len(text)}
        if image_path is not None:
            with PILImage.open(_path(image_path)) as image:
                image.load()
                clipboard.write_image(image)
                return {"kind": "image", "image_size": list(image.size)}
        given = [_path(one) for one in ([files] if isinstance(files, str) else files)]
        if not 1 <= len(given) <= 500:
            raise ValueError("Give 1 to 500 files")
        for one in given:
            if not os.path.lexists(one):
                raise FileNotFoundError(f"{one} is not there. The clipboard is as it was")
        clipboard.write_files(given)
        return {"kind": "files", "count": len(given)}

    return await _answer(_run)
