"""Autonomous agent runs, each in a process of its own."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import anyio
from mcp.types import CallToolResult

from .core import AgentJob, BASE_DIR, DATA_DIR, ENV_FILE, JOBS_DIR, STATE, _tool_err, _tool_ok, mcp


def begin(kwargs: dict[str, Any], api_key: str | None = None) -> dict[str, Any]:
    """Start run_agent(**kwargs) in a process of its own. Gives the job's snapshot. Also for /control (control.py)."""
    import AutoCua
    from AutoCua.windows import safety

    job_id = uuid.uuid4().hex[:12]
    job_dir = JOBS_DIR / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    config_path = job_dir / "config.json"
    result_path = job_dir / "result.json"
    log_path = job_dir / "run.log"

    config_path.write_text(
        json.dumps({"base_dir": str(BASE_DIR), "kwargs": kwargs}, indent=2),
        encoding="utf-8",
    )

    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["AutoCua_DATA_DIR"] = str(DATA_DIR)
    env["AutoCua_ENV_FILE"] = str(ENV_FILE)
    # The same AutoCua as this server's, first: the folder this package is in may hold the source of another.
    homes = (Path(AutoCua.__file__).resolve().parents[1], Path(__file__).resolve().parents[1], env.get("PYTHONPATH"))
    env["PYTHONPATH"] = os.pathsep.join(str(p) for p in homes if p)
    if api_key:     # not in config.json, which stays on the disk
        env["AUTOCUA_JOB_API_KEY"] = api_key

    log_handle = open(log_path, "w", encoding="utf-8", errors="replace")
    cmd = [
        sys.executable,
        "-m",
        "autocua_mcp.agent_worker",
        "--config",
        str(config_path),
        "--result",
        str(result_path),
    ]
    proc = subprocess.Popen(
        cmd,
        cwd=str(BASE_DIR),
        env=env,
        stdout=log_handle,
        stderr=subprocess.STDOUT,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0,
    )
    safety.state.register(proc.pid, "job")     # a stop ends it
    if safety.stopped():                    # it came while this one was started
        proc.kill()
    job = AgentJob(
        job_id=job_id,
        mode=kwargs["mode"],
        provider=kwargs["provider"],
        model=kwargs["model"],
        task=kwargs["task"],
        pid=proc.pid,
        proc=proc,
        log_path=log_path,
        result_path=result_path,
        config_path=config_path,
        started_at=time.time(),
        log_handle=log_handle,
    )
    with STATE.jobs_lock:
        STATE.jobs[job_id] = job
        return STATE.job_snapshot(job)


@mcp.tool()
async def agent_run_start(
    mode: str,
    task: str,
    provider: str = "anthropic",
    model: str = "claude-sonnet-5",
    speed: str | None = None,
    thinking: str | None = None,
    headless: bool = True,
    browser_port: int | None = None,
    browser_profile: str | None = None,
    fullscreen: bool = False,
    device: str | None = None,
    android_version: str | None = None,
    sim_device: str | None = None,
    app_build: str | None = None,
    extra_tasks: list[str] | None = None,
    save_conversation: bool = False,
    api_key: str | None = None,
) -> CallToolResult:
    """Start an autonomous AutoCua agent run in a background subprocess.
    Modes: 'computer use', 'computer use, daisy chain', 'coder', 'browser', 'mobile use, android', 'mobile use, ios' (macOS only).
    Poll with `agent_run_status(job_id)` and stop with `agent_run_stop(job_id)`.
    """
    try:
        if "ios" in mode.lower() and sys.platform != "darwin":
            return _tool_err("`mobile use, ios` requires macOS (Xcode/WebDriverAgent).")
        kwargs: dict[str, Any] = {
            "mode": mode,
            "provider": provider,
            "model": model,
            "task": task,
            "save_conversation": save_conversation,
            "ui": False,
        }
        if speed:
            kwargs["speed"] = speed
        if thinking:
            kwargs["thinking"] = thinking
        if mode.strip().lower() == "browser":
            kwargs["headless"] = headless
            kwargs["fullscreen"] = fullscreen
            if browser_port is not None:
                kwargs["browser_port"] = browser_port
            if browser_profile:
                kwargs["browser_profile"] = browser_profile
        if device:
            kwargs["device"] = device
        if android_version:
            kwargs["android_version"] = android_version
        if sim_device:
            kwargs["sim_device"] = sim_device
        if app_build:
            kwargs["app_build"] = app_build
        if extra_tasks:
            kwargs["extra_tasks"] = extra_tasks
        return _tool_ok({"ok": True, **begin(kwargs, api_key)})
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")


@mcp.tool()
async def agent_run_status(job_id: str, tail_lines: int = 80) -> CallToolResult:
    """Get status, elapsed time, result (if finished), and recent log lines for an agent job."""
    with STATE.jobs_lock:
        job = STATE.jobs.get(job_id)
        if job is None:
            return _tool_err(f"Unknown job_id: {job_id}")
        return _tool_ok({"ok": True, **STATE.job_snapshot(job, tail_lines=max(0, min(500, tail_lines)))})


@mcp.tool()
async def agent_run_list() -> CallToolResult:
    """List all autonomous agent jobs started during this server session."""
    with STATE.jobs_lock:
        jobs = [STATE.job_snapshot(j) for j in STATE.jobs.values()]
    return _tool_ok({"ok": True, "count": len(jobs), "jobs": jobs})


@mcp.tool()
async def agent_run_stop(job_id: str) -> CallToolResult:
    """Stop a running autonomous agent job subprocess."""

    def _stop():
        with STATE.jobs_lock:
            job = STATE.jobs.get(job_id)
            if job is None:
                return None
            job.stopped_requested = True
            proc = job.proc
        if proc.poll() is None:
            try:
                if sys.platform == "win32":
                    proc.send_signal(signal.CTRL_BREAK_EVENT)
                else:
                    proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                try:
                    proc.terminate()
                    proc.wait(timeout=3)
                except Exception:
                    try:
                        proc.kill()
                        proc.wait(timeout=3)
                    except Exception:
                        pass
        with STATE.jobs_lock:
            return STATE.job_snapshot(job, tail_lines=30)

    snap = await anyio.to_thread.run_sync(_stop)
    if snap is None:
        return _tool_err(f"Unknown job_id: {job_id}")
    return _tool_ok({"ok": True, **snap})
