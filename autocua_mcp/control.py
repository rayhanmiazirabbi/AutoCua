"""/control: what the desktop app (autocua_desktop) asks of the server that runs, and has it do.

Only for a program on this computer that can read <data folder>/control/control.key. A request that came through a tunnel
or proxy is refused even with the key: ngrok, cloudflared and others name the sender in a header. The rules and the stop do
not hold here, for it is the user who acts; no tool is reached this way."""

from __future__ import annotations

import hmac
import io
import os
import time
from typing import Any

import anyio
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from . import __version__ as MCP_WRAPPER_VERSION
from . import jobs, tokens
from .core import BASE_DIR, DATA_DIR, ENV_FILE, STATE, logger, mcp

HEADER = "x-autocua-control"
_PROXIED = ("x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "forwarded", "x-real-ip", "cf-connecting-ip", "via",
            "ngrok-skip-browser-warning")
_started = time.time()
_server: Any = None             # uvicorn's, to end it
_facts: dict[str, Any] = {}     # how it was started
_gatekeeper: tokens.Gatekeeper | None = None


def begin(server: Any, gatekeeper: tokens.Gatekeeper, **facts: Any) -> None:
    global _server, _gatekeeper
    from dotenv import dotenv_values

    _server, _gatekeeper = server, gatekeeper
    values = {k: v or "" for k, v in dotenv_values(ENV_FILE, encoding="utf-8-sig").items()} if ENV_FILE.is_file() else {}
    _facts.update(facts, settings=tokens.settings_print(values))
    tokens.control_key(DATA_DIR)


def refusal(request: Request) -> Response | None:
    """None when this request may use /control."""
    if any(name in request.headers for name in _PROXIED) or (request.client and request.client.host not in ("127.0.0.1", "::1")):
        return JSONResponse({"error": "not found"}, status_code=404)
    given = request.headers.get(HEADER) or ""
    try:
        right = tokens.control_key(DATA_DIR)
    except OSError:
        right = ""
    if not right or not hmac.compare_digest(given.encode("utf-8"), right.encode("utf-8")):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return None


def _screen() -> dict[str, Any]:
    from AutoCua.agent_screen.windows import turns, viewer
    from AutoCua.agent_screen.windows.service import running

    screen = running()
    if screen is None:
        return {"running": False}
    who, purpose, doing, quiet = turns.told()
    return {"running": True, "size": [screen.screen["width"], screen.screen["height"]], "turn": turns.state(), "who": who,
            "purpose": purpose, "doing": doing, "quiet_seconds": round(quiet), "opened": screen.opened(), "viewer": viewer.status()["open"]}


def _state() -> dict[str, Any]:
    try:
        screen = _screen()
    except Exception as exc:
        screen = {"running": False, "error": f"{type(exc).__name__}: {exc}"}
    with STATE.jobs_lock:
        runs = [STATE.job_snapshot(job) for job in STATE.jobs.values()]
    for run in runs:
        run["task"] = run["task"][:300]
        run.pop("result", None)
    with jobs._lock:
        shell = list(jobs._jobs.values())
    return {"version": MCP_WRAPPER_VERSION, "pid": os.getpid(), "started": _started, "home": str(BASE_DIR), "data_dir": str(DATA_DIR), **_facts,
            "refused": _gatekeeper.refused if _gatekeeper else 0, "refused_at": _gatekeeper.refused_at if _gatekeeper else None,
            "agent_screen": screen, "runs": runs, "shell_jobs": [job.told() for job in shell]}


def _route(path: str, method: str = "GET"):
    """A route whose work, on a thread, gives what is answered."""

    def wrap(work):
        @mcp.custom_route(path, methods=[method])
        async def answer(request: Request) -> Response:
            try:
                given = await request.json() if method == "POST" and await request.body() else dict(request.query_params)
                told = await anyio.to_thread.run_sync(work, given if isinstance(given, dict) else {})
                return told if isinstance(told, Response) else JSONResponse({"ok": True, **told})
            except (ValueError, RuntimeError) as exc:
                return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
            except Exception as exc:
                logger.exception("control: %s", path)
                return JSONResponse({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status_code=500)
        return work
    return wrap


@_route("/control/state")
def _get_state(_given: dict[str, Any]) -> dict[str, Any]:
    return _state()


@_route("/control/agent_screen/picture")
def _picture(given: dict[str, Any]) -> Response:
    """What is on the Agent Screen now. It does not count as an agent's turn, and presses nothing there."""
    from AutoCua.agent_screen.windows.service import running

    screen = running()
    if screen is None:
        return Response(status_code=204)
    picture = screen.shot(artwork=False)
    edge = max(200, min(2560, int(given.get("width") or 1280)))
    picture.thumbnail((edge, edge))
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=80)
    return Response(out.getvalue(), media_type="image/jpeg")


@_route("/control/agent_screen", "POST")
def _screen_do(given: dict[str, Any]) -> dict[str, Any]:
    from AutoCua.agent_screen.windows import turns, viewer
    from AutoCua.agent_screen.windows import service

    act = given.get("action")
    if act in ("start", "show"):
        with STATE.agent_screen_lock:
            service.agent_screen()
            STATE.ensure_agent_screen_view()
            if act == "show" and not viewer.show(front=True):
                raise RuntimeError("The viewer could not be opened.")
    elif act == "stop":
        if turns.user_there():
            raise RuntimeError("You have the Agent Screen now. Hand it back with the white button first.")
        with STATE.agent_screen_lock:
            left = service.stop() or []
            STATE.agent_screen_view = None
            STATE.agent_screen_scan_id = ""
        return {"left_running": left}
    else:
        raise ValueError("action is start, show or stop")
    return {}


def _stop_run(job_id: str) -> None:
    with STATE.jobs_lock:
        job = STATE.jobs.get(job_id)
        if job is None:
            raise ValueError("That run is not one of this server's.")
        job.stopped_requested = True
    if job.proc.poll() is None:
        from AutoCua.windows.safety.guardian import end_work

        import psutil

        end_work([(psutil.Process(job.pid), "job")])
        job.proc.wait(timeout=5)


@_route("/control/stop_work", "POST")
def _stop_work(given: dict[str, Any]) -> dict[str, Any]:
    job_id = str(given.get("job_id") or "")
    if given.get("kind") == "shell":
        jobs._job(job_id).end("stopped")
    else:
        _stop_run(job_id)
    return {}


@_route("/control/shutdown", "POST")
def _shutdown(_given: dict[str, Any]) -> dict[str, Any]:
    """End the server in order: its agents' runs and the Agent Screen go with it, commands go on."""
    if _server is None:
        raise RuntimeError("This server cannot be ended this way.")
    with STATE.jobs_lock:
        going = [job.job_id for job in STATE.jobs.values() if job.proc.poll() is None]
    for job_id in going:
        try:
            _stop_run(job_id)
        except Exception as exc:
            logger.warning("run %s was not ended: %r", job_id, exc)
    if _gatekeeper:
        _gatekeeper.save()
    _server.should_exit = True
    return {"runs_ended": len(going)}
