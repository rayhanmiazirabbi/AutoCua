"""Shell commands that take long: started, looked at, read from and stopped, without a call that waits for them."""

from __future__ import annotations

import codecs
import os
import secrets
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anyio
from mcp.types import CallToolResult

from .core import DATA_DIR, logger, mcp
from .files import _answer, _path

OUTPUT_DIR = DATA_DIR / "shell_jobs"
KEEP_DAYS = 7
MOST_RUNNING = 20
_jobs: dict[str, "Job"] = {}
_lock = threading.Lock()


@dataclass
class Job:
    job_id: str
    name: str
    command: str                # without what looks like a password
    cwd: str
    proc: subprocess.Popen[Any]
    group: Any                  # Windows' job object: all that the command starts is in it, also when its parent has ended
    output: Path
    limit: float | None
    began: float = field(default_factory=time.time)
    ended: float | None = None
    why: str | None = None      # why it was ended: "stopped", "timeout" or "stopped by the user"
    left: list[int] = field(default_factory=list)       # programs with a window, left open
    over: threading.Event = field(default_factory=threading.Event)

    def pids(self) -> list[int]:
        import win32job

        try:
            return list(win32job.QueryInformationJobObject(self.group, win32job.JobObjectBasicProcessIdList))
        except win32job.error:
            return []

    def status(self) -> str:
        if not self.over.is_set():
            return "running"
        return self.why or ("success" if self.proc.returncode == 0 else "error")

    def told(self) -> dict[str, Any]:
        done = self.over.is_set()
        size = self.output.stat().st_size if self.output.exists() else 0
        return {"job_id": self.job_id, **({"name": self.name} if self.name else {}), "command": self.command[:300], "cwd": self.cwd,
                "status": self.status(), "pid": self.proc.pid, **({"exit_code": self.proc.returncode} if done else {}),
                "seconds": round((self.ended or time.time()) - self.began, 1), "output_bytes": size, "output_file": str(self.output),
                **({"still_open": self.left} if self.left else {})}

    def end(self, why: str) -> None:
        """End the command and what it started. A program with a window stays: there may be unsaved work in it."""
        if self.over.is_set():
            return
        self.why = self.why or why
        for _ in range(20):
            open_ones = _with_windows()
            left = [pid for pid in self.pids() if pid != self.proc.pid and pid in open_ones]
            rest = [pid for pid in self.pids() if pid not in left]
            if not rest:
                break
            for pid in rest:
                _kill(pid)
            time.sleep(0.05)
        self.left = left
        if self.proc.poll() is None:
            self.proc.kill()
        self.over.wait(5)

    def _watch(self) -> None:
        from AutoCua.windows import safety

        while True:
            try:
                self.proc.wait(0.25)
                break
            except subprocess.TimeoutExpired:
                pass
            why = "stopped by the user" if safety.stopped() else \
                "timeout" if self.limit and time.time() - self.began > self.limit else None
            if why and self.why is None:
                threading.Thread(target=self.end, args=(why,), daemon=True).start()
                self.why = why
        self.ended = time.time()
        self.over.set()


def _kill(pid: int) -> None:
    import psutil

    try:
        psutil.Process(pid).kill()
    except psutil.Error:
        pass


def _with_windows() -> set[int]:
    """The processes with a window the user can see."""
    import win32gui
    import win32process

    found: set[int] = set()

    def each(hwnd, _):
        if win32gui.IsWindowVisible(hwnd) and win32gui.GetWindowText(hwnd):
            found.add(win32process.GetWindowThreadProcessId(hwnd)[1])
        return True

    win32gui.EnumWindows(each, None)
    return found


def owns(pid: int) -> bool:
    """Whether a process is of a job."""
    with _lock:
        known = list(_jobs.values())
    return any(pid in job.pids() for job in known)


def _job(job_id: str) -> Job:
    with _lock:
        job = _jobs.get(job_id)
    if job is None:
        raise ValueError(f"No job {job_id!r} since the server started. Its output may still be in {OUTPUT_DIR}")
    return job


def _script(command: str) -> str:
    """As shell_run runs it, with its output in UTF-8 and the exit code of the program it ran last."""
    return ("[Console]::OutputEncoding = $OutputEncoding = New-Object Text.UTF8Encoding $false\n"
            f"{command}\n"
            "if ($?) { exit 0 } elseif ($LASTEXITCODE) { exit $LASTEXITCODE } else { exit 1 }")


def _read(job: Job, after: int, most: int) -> tuple[str, int]:
    """Text from a byte of the output on, and where the next begins. A character that is not whole yet waits."""
    with open(job.output, "rb") as file:
        file.seek(after)
        raw = file.read(most)
        more = bool(file.read(1))
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    text = decoder.decode(raw, final=job.over.is_set() and not more)
    return text.replace("\r\n", "\n"), after + len(raw) - len(decoder.getstate()[0])


def _tail(job: Job, lines: int, most: int = 20_000) -> str:
    size = job.output.stat().st_size
    text, _ = _read(job, max(0, size - most), most)
    return "\n".join(text.rstrip("\n").split("\n")[-lines:]) if lines > 0 else ""


def _forget_old() -> None:
    for file in OUTPUT_DIR.glob("*.log"):
        try:
            if time.time() - file.stat().st_mtime > KEEP_DAYS * 86400:
                file.unlink()
        except OSError:
            pass                # still being written


@mcp.tool()
async def shell_job_start(
    command: str, cwd: str | None = None, timeout_seconds: float | None = None, name: str | None = None,
) -> CallToolResult:
    """Start a PowerShell command that takes long (a render, an export, an install) and come back at once with a `job_id`. Read it with
    `shell_job_output`. `cwd`: the folder it runs in, by itself the user's home. `timeout_seconds` ends it after that time; without it, it
    runs until it is done. `name`: a few words for the list. It gets no input: a command that asks something ends or hangs, so
    use its "yes to all" option. For what is done in seconds use `shell_run`."""

    def _run():
        import win32api
        import win32con
        import win32job

        from AutoCua.windows import safety

        if not command.strip():
            raise ValueError("Give a command")
        if timeout_seconds is not None and timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be more than 0")
        folder = _path(cwd) if cwd else os.path.expanduser("~")
        if not os.path.isdir(folder):
            raise ValueError(f"{folder} is not a folder")
        with _lock:
            if sum(not job.over.is_set() for job in _jobs.values()) >= MOST_RUNNING:
                raise RuntimeError(f"{MOST_RUNNING} jobs are running already: stop one")
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        _forget_old()
        job_id = secrets.token_hex(4)
        output = OUTPUT_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}-{job_id}.log"
        group = win32job.CreateJobObject(None, "")
        with open(output, "wb") as out:
            proc = subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-Command", _script(command)], cwd=folder,
                                    stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, creationflags=0x08000000)
        try:            # before PowerShell has read the command: nothing it starts gets away
            handle = win32api.OpenProcess(win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, proc.pid)
            win32job.AssignProcessToJobObject(group, handle)
        except Exception as exc:
            proc.kill()
            raise RuntimeError(f"The command could not be put under control, so it was ended: {exc}") from exc
        job = Job(job_id, (name or "")[:80], safety.log.without_secrets(command), folder, proc, group, output, timeout_seconds)
        with _lock:
            _jobs[job_id] = job
        threading.Thread(target=job._watch, name=f"shell-job-{job_id}", daemon=True).start()
        logger.info("Shell job %s started", job_id)
        job.over.wait(0.5)          # one that fails at once says so at once
        return {**job.told(), **({"output": _tail(job, 40)} if job.over.is_set() else {})}

    return await _answer(_run)


@mcp.tool()
async def shell_job_status(job_id: str | None = None) -> CallToolResult:
    """How a job of `shell_job_start` is: running, success, error, timeout, stopped or stopped by the user, with its `exit_code`, how long
    it has run and its last lines. Without `job_id`, all jobs since the server started, the newest first."""

    def _run():
        if job_id is not None:
            job = _job(job_id)
            return {**job.told(), "last_lines": _tail(job, 10)}
        with _lock:
            known = list(_jobs.values())
        return {"count": len(known), "jobs": [job.told() for job in reversed(known)]}

    return await _answer(_run)


@mcp.tool()
async def shell_job_output(
    job_id: str, after: int = 0, tail_lines: int | None = None, wait_seconds: float = 0.0, max_bytes: int = 20000,
) -> CallToolResult:
    """What a job wrote, errors included. `after`: from that byte on; `next` in the answer is where the new output will begin, so pass it the
    next time. `tail_lines` gives only the last lines instead. `wait_seconds` (50 at most) waits for something new, or for its end."""

    def _run():
        from AutoCua.windows import safety

        job, most = _job(job_id), max(100, min(max_bytes, 200_000))
        if after < 0:
            raise ValueError("after starts at 0")
        size = lambda: job.output.stat().st_size
        end, start = time.monotonic() + max(0.0, min(wait_seconds, 50.0)), size() if tail_lines is not None else after
        while size() <= start and time.monotonic() < end and not job.over.wait(0.2):
            if safety.stopped():
                break
        told = {"job_id": job_id, "status": job.status(), **({"exit_code": job.proc.returncode} if job.over.is_set() else {})}
        if tail_lines is not None:
            return {**told, "next": size(), "output": _tail(job, max(1, min(tail_lines, 2000)), most)}
        text, following = _read(job, after, most)
        return {**told, "next": following, **({"more": True} if following < size() and text else {}), "output": text}

    return await _answer(_run)


@mcp.tool()
async def shell_job_stop(job_id: str) -> CallToolResult:
    """End a job and everything it started. Programs it opened that have a window stay open (`still_open` has their numbers), as there may be
    unsaved work in them: close those with `desktop_window` or `process_stop`."""

    def _run():
        job = _job(job_id)
        job.end("stopped")
        return {**job.told(), "last_lines": _tail(job, 10)}

    return await _answer(_run)
