"""What the tool modules share: settings, helpers, the state between calls and the server object."""

from __future__ import annotations

import base64
import contextvars
import io
import json
import logging
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

# Anchor AutoCua data & env BEFORE importing AutoCua.*
BASE_DIR = Path(os.environ.get("AUTOCUA_MCP_HOME") or Path(__file__).resolve().parents[1])    # holds .env and AutoCua_data
DATA_DIR = Path(os.environ.get("AutoCua_DATA_DIR") or (BASE_DIR / "AutoCua_data"))
ENV_FILE = Path(os.environ.get("AutoCua_ENV_FILE") or (BASE_DIR / ".env"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
os.environ.setdefault("AutoCua_DATA_DIR", str(DATA_DIR))
os.environ.setdefault("AutoCua_ENV_FILE", str(ENV_FILE))
if ENV_FILE.is_file():
    load_dotenv(ENV_FILE, override=False)
# The user learns of the Agent Screen by a silent notice and an icon by the clock (AutoCua/agent_screen/windows/viewer.py).
# AUTOCUA_AGENT_SCREEN_VIEWER=1 opens the live viewer each time, 0 shows nothing (agent_screen_viewer still opens it).

# Always log to stderr so stdio transport stays clean
logging.basicConfig(
    level=os.environ.get("AUTOCUA_MCP_LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    stream=sys.stderr,
)
logger = logging.getLogger("autocua_mcp")

from PIL import Image as PILImage

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, ImageContent, TextContent

from . import __version__ as MCP_WRAPPER_VERSION

JOBS_DIR = DATA_DIR / "mcp_jobs"
BROWSER_SCANS_DIR = DATA_DIR / "browser_scans"
JOBS_DIR.mkdir(parents=True, exist_ok=True)
BROWSER_SCANS_DIR.mkdir(parents=True, exist_ok=True)

PROVIDER_ENV_VARS = {
    "anthropic": "ANTHROPIC_API_KEY",
    "cerebras": "CEREBRAS_API_KEY",
    "google": "GOOGLE_API_KEY",
    "groq": "GROQ_API_KEY",
    "hcompany": "HCOMPANY_API_KEY",
    "openai": "OPENAI_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "perplexity": "PERPLEXITY_API_KEY",
    "requesty": "REQUESTY_API_KEY",
    "together": "TOGETHER_API_KEY",
    "aws": "AWS_API_KEY",
    "ollama": "OLLAMA_HOST",
}

OPTIONAL_ENV_VARS = [
    "AWS_BEDROCK_REGION",
    "VERTEX_PROJECT_ID",
    "VERTEX_LOCATION",
    "OLLAMA_API_KEY",
    "SPECSTREAM_API_KEY",
    "SOFYA_API_KEY",
    "TELEGRAM_BOT_TOKEN",
    "IOS_BUNDLE_ID_PREFIX",
]

SECRET_KEY_HINT = re.compile(r"(password|secret|token|pin|passcode|api_key|key|cvv)", re.I)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _json_text(obj: Any) -> TextContent:
    return TextContent(type="text", text=json.dumps(obj, indent=2, default=str))


def _tool_ok(payload: dict[str, Any], image_b64: str | None = None, mime_type: str = "image/jpeg") -> CallToolResult:
    content: list[TextContent | ImageContent] = [_json_text(payload)]
    if image_b64:
        content.append(ImageContent(type="image", data=image_b64, mime_type=mime_type))
    return CallToolResult(content=content, is_error=False)


def _tool_err(message: str, **extra: Any) -> CallToolResult:
    payload = {"ok": False, "error": message, **extra}
    return CallToolResult(content=[_json_text(payload)], is_error=True)


def _resize_image_to_jpeg_b64(img: PILImage.Image, max_width: int = 1920, quality: int = 85) -> tuple[str, int, int]:
    rgb = img.convert("RGB") if img.mode != "RGB" else img
    if max_width > 0 and rgb.width > max_width:
        scale = max_width / float(rgb.width)
        rgb = rgb.resize((max_width, max(1, int(rgb.height * scale))), PILImage.Resampling.LANCZOS)
    buf = io.BytesIO()
    rgb.save(buf, format="JPEG", quality=max(10, min(95, quality)), subsampling=0)
    return base64.b64encode(buf.getvalue()).decode("ascii"), rgb.width, rgb.height


def _reencode_b64_if_needed(b64_str: str | None, max_width: int = 1920, quality: int = 85) -> str | None:
    if not b64_str:
        return None
    raw = base64.b64decode(b64_str)
    with PILImage.open(io.BytesIO(raw)) as img:
        if max_width <= 0 or img.width <= max_width:
            if img.format == "JPEG":
                return b64_str
        out_b64, _, _ = _resize_image_to_jpeg_b64(img, max_width=max_width, quality=quality)
        return out_b64


def _truncate(text: str | None, limit: int = 30000) -> str:
    if not text:
        return ""
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [truncated {len(text) - limit} chars]"


@contextmanager
def _com_initialized():
    """Ensure COM is initialized on worker threads that touch Windows UIA."""
    if sys.platform != "win32":
        yield
        return
    import pythoncom

    need_uninit = False
    try:
        pythoncom.CoInitialize()
        need_uninit = True
    except pythoncom.com_error:
        # Already initialized with a different apartment model on this thread
        pass
    try:
        yield
    finally:
        if need_uninit:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass


def _redact_structure(val: Any) -> Any:
    if isinstance(val, dict):
        out = {}
        for k, v in val.items():
            if SECRET_KEY_HINT.search(str(k)):
                out[k] = "<redacted>" if v else None
            else:
                out[k] = _redact_structure(v)
        return out
    if isinstance(val, list):
        return [_redact_structure(x) for x in val]
    return val


def _parse_model_list() -> list[dict[str, Any]]:
    candidates = [
        BASE_DIR / "AutoCua" / "model_list.txt",
        BASE_DIR / "model_list.txt",
        DATA_DIR / "model_list.txt",
    ]
    path = next((p for p in candidates if p.is_file()), None)
    if path is None:
        return []
    models: list[dict[str, Any]] = []
    current_provider: str | None = None
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        m = re.match(r'^provider="([^"]+)"', line)
        if m:
            current_provider = m.group(1)
            continue
        if not current_provider or not line or line.startswith(("-", "=", "model name")):
            continue
        parts = line.split()
        if len(parts) >= 4:
            models.append(
                {
                    "provider": current_provider,
                    "model": parts[0],
                    "thinking": parts[1],
                    "coder_thinking": parts[2],
                    "vision": parts[3].lower() == "yes",
                    "api_key_configured": (
                        True
                        if current_provider == "ollama"
                        else bool(os.environ.get(PROVIDER_ENV_VARS.get(current_provider, "")))
                    ),
                }
            )
    return models


def _chrome_http_json(port: int, path: str, method: str = "GET", timeout: float = 5.0) -> Any:
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8", errors="replace")
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        return body


def _wait_for_cdp(port: int, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            _chrome_http_json(port, "/json/version", timeout=1.5)
            return True
        except Exception:
            time.sleep(0.25)
    return False


def _grab_primary() -> PILImage.Image:
    """The primary monitor now. An installed AutoCua from before the native capture has no engine for it."""
    try:
        from AutoCua.windows.engine.capture import grab
    except ImportError:
        from PIL.ImageGrab import grab
    return grab()


def _mouse(action: str, x: int, y: int, clicks: int = 1) -> None:
    """The user's mouse at a place of the screen, by SendInput; by PyAutoGUI with an older AutoCua."""
    button = "right" if action == "right_click" else "left"
    clicks = 2 if action == "double_click" else max(1, clicks) if action == "click" else 1
    try:
        from AutoCua.windows.engine import input as native_input
    except ImportError:
        import pyautogui

        pyautogui.moveTo(x, y) if action == "move" else pyautogui.click(x, y, clicks=clicks, button=button)
        return
    native_input.move(x, y) if action == "move" else native_input.click(x, y, button=button, clicks=clicks)


def _new_scan_id() -> str:
    return secrets.token_hex(3)


def _check_element(
    scan_tool: str, current_id: str, mapping: dict[str, Any], element_id: str,
    scan_id: str | None, expect_name: str | None,
) -> None:
    """Refuse an element_id that is not from the latest scan, or no longer names what the caller means.
    Every scan numbers the elements anew, so an old number can be another element by now."""
    if not current_id:
        raise ValueError(f"No scan yet: call {scan_tool} first")
    if scan_id is not None and scan_id != current_id:
        raise ValueError(
            f"Stale element_id: it is from scan {scan_id}, the latest is {current_id}. Nothing was done. "
            f"Call {scan_tool} and use its ids"
        )
    if element_id not in mapping:
        raise ValueError(f"Element {element_id} is not in the latest scan ({current_id}). Nothing was done")
    if expect_name is not None:
        name = str(mapping[element_id].get("name") or "")
        if expect_name.strip().lower() not in name.lower():
            raise ValueError(
                f"Element {element_id} is {name[:120]!r}, not {expect_name!r}. Nothing was done. Call {scan_tool} again"
            )


def _window_pid(hwnd: int) -> int:
    import win32process

    return win32process.GetWindowThreadProcessId(hwnd)[1]


def _foreground_title() -> str:
    import win32gui

    return win32gui.GetWindowText(win32gui.GetForegroundWindow()) or ""


def _bring_to_front(hwnd: int) -> None:
    """Bring a window of the user's desktop to the front with AutoCua's own switch_app, or raise."""
    from AutoCua.agent_native.windows.controller.tool.switch_app.service import switch_app
    from AutoCua.windows import safety
    from AutoCua.windows.tree.element import UIElementScanner

    safety.check_window(hwnd, "Change to")
    ids = UIElementScanner._switch_ids      # switch_app looks its window up here
    ids[-1] = hwnd
    try:
        res = switch_app(-1, False)
    finally:
        ids.pop(-1, None)
    if res.get("status") != "success":
        raise RuntimeError(f"Nothing was done: {res.get('message')}")


def _focus_app(app: str) -> str | None:
    """Make sure a window whose title contains `app` is in front. Gives its title if it had to be brought there."""
    import win32gui

    want = app.strip().lower()
    if not want:
        raise ValueError("app must not be empty")
    if want in _foreground_title().lower():
        return None
    found: list[int] = []

    def _cb(hwnd, _):
        if win32gui.IsWindowVisible(hwnd) and want in (win32gui.GetWindowText(hwnd) or "").lower():
            found.append(hwnd)
        return True

    win32gui.EnumWindows(_cb, None)     # the one on top first
    if not found:
        raise ValueError(f"No open window has {app!r} in its title. Nothing was done")
    _bring_to_front(found[0])
    return win32gui.GetWindowText(found[0])


def _refocus_scanned(hwnd: int | None) -> str | None:
    """An element is pressed at its place on the screen: when another app has come in front since the scan, the
    scanned window is brought back first. Gives its title if it was. A window of the same app (a dialog it
    opened) is left in front."""
    import win32gui

    from AutoCua.windows.tree.element import get_topmost_app

    if not hwnd:
        return None                     # an overlay (Start menu) was in front: not a window to bring back
    if not win32gui.IsWindow(hwnd):
        raise ValueError("The scanned window has closed. Nothing was done. Call desktop_scan again")
    front = get_topmost_app()
    if front and (front[0] == hwnd or _window_pid(front[0]) == _window_pid(hwnd)):
        return None
    _bring_to_front(hwnd)
    return win32gui.GetWindowText(hwnd)


# ---------------------------------------------------------------------------
# Stateful session holder (lazy, thread-safe)
# ---------------------------------------------------------------------------


def _stopped_since(moment: float) -> bool:
    """Whether the user has stopped everything since: a run that ended then did not fail."""
    from AutoCua.windows.safety import state

    return (state.details().get("last_stop") or 0) >= moment


@dataclass
class AgentJob:
    job_id: str
    mode: str
    provider: str
    model: str
    task: str
    pid: int
    proc: subprocess.Popen[Any]
    log_path: Path
    result_path: Path
    config_path: Path
    started_at: float
    log_handle: Any = None
    stopped_requested: bool = False


def _begin_desktop_thread() -> None:
    import pythoncom

    pythoncom.CoInitialize()        # for as long as the thread lives: the kept scanner holds COM objects


@dataclass
class ServerState:
    desktop_lock: threading.Lock = field(default_factory=threading.Lock)
    agent_screen_lock: threading.Lock = field(default_factory=threading.Lock)
    browser_lock: threading.Lock = field(default_factory=threading.Lock)
    shell_lock: threading.Lock = field(default_factory=threading.Lock)
    android_lock: threading.Lock = field(default_factory=threading.Lock)
    jobs_lock: threading.Lock = field(default_factory=threading.Lock)

    # One thread does all that touches the user's desktop by its elements. The scanner lives on it from call to call,
    # with the tree it read, so a scan reads again only what changed since (AutoCua/windows/tree/incremental.py).
    desktop_thread: ThreadPoolExecutor = field(default_factory=lambda: ThreadPoolExecutor(
        1, thread_name_prefix="mcp-desktop", initializer=_begin_desktop_thread))
    desktop_scanner: Any = None
    desktop_controller: Any = None
    desktop_hotkey: Any = None
    desktop_screenshot: Any = None
    desktop_last_scan_app: str = ""
    desktop_last_element_count: int = 0
    desktop_last_scan_at: float | None = None
    desktop_scan_id: str = ""
    desktop_scan_hwnd: int | None = None    # the app window in front at that scan

    found: dict[str, Any] = field(default_factory=dict)     # desktop_find's elements by id. Only for the desktop's thread

    desktop_watch: Any = None               # engine.runtime.Runtime while desktop_watch_start is on
    watch_lock: threading.Lock = field(default_factory=threading.Lock)

    agent_screen_view: Any = None
    agent_screen_last_scan_app: str = ""
    agent_screen_last_element_count: int = 0
    agent_screen_scan_id: str = ""

    browser_scanners: dict[int, Any] = field(default_factory=dict)
    sandbox: Any = None
    jobs: dict[str, AgentJob] = field(default_factory=dict)

    def on_desktop(self, work):
        """Run `work()` on the desktop's thread, after what is on it now."""
        return self.desktop_thread.submit(contextvars.copy_context().run, work).result()     # the action log's row goes with it

    def scan_desktop(self, full: bool = False):
        """The kept scanner after a scan. Only on the desktop's thread. `full`, or a scan that fails: a new scanner,
        which reads everything."""
        from AutoCua.windows.tree.element import ELEMENT_CONFIG, UIElementScanner

        if self.desktop_scanner is not None and not full:
            try:
                self.desktop_scanner.scan_elements()
                return self.desktop_scanner
            except Exception as exc:
                logger.warning("desktop_scan: the kept scanner failed, a new one reads everything: %r", exc)
        self.desktop_scanner = UIElementScanner(ELEMENT_CONFIG)
        self.desktop_scanner.scan_elements()
        return self.desktop_scanner

    def ensure_desktop(self):
        if self.desktop_controller is None:
            from AutoCua.windows.controller.hotkey.service import HotkeyService
            from AutoCua.windows.controller.service import ControllerService
            from AutoCua.windows.controller.tool.screenshot import ScreenshotService

            self.desktop_controller = ControllerService()
            self.desktop_hotkey = HotkeyService()
            self.desktop_hotkey.controller = self.desktop_controller
            self.desktop_screenshot = ScreenshotService(self.desktop_controller)

    def ensure_agent_screen_view(self):
        if self.agent_screen_view is None:
            from AutoCua.windows.controller.view import ControllerView

            view = ControllerView()
            view.control = "agent_screen"
            self.agent_screen_view = view

    def ensure_browser_scanner(self, port: int):
        scanner = self.browser_scanners.get(port)
        if scanner is None:
            from AutoCua.browser.agent import BrowserScanner

            out_dir = str(BROWSER_SCANS_DIR / f"port_{port}")
            Path(out_dir).mkdir(parents=True, exist_ok=True)
            scanner = BrowserScanner(port, None, out_dir, False)
            scanner.set_marks(True)
            scanner.start()
            self.browser_scanners[port] = scanner
        return scanner

    def ensure_sandbox(self):
        if self.sandbox is None:
            from AutoCua.coder import Sandbox

            self.sandbox = Sandbox()
        return self.sandbox

    def job_snapshot(self, job: AgentJob, tail_lines: int = 0) -> dict[str, Any]:
        rc = job.proc.poll()
        status = "running"
        result_data = None
        if job.result_path.is_file():
            try:
                result_data = json.loads(job.result_path.read_text(encoding="utf-8", errors="replace"))
            except Exception:
                result_data = None
        if rc is not None:
            if job.log_handle is not None:
                try:
                    job.log_handle.close()
                except Exception:
                    pass
                job.log_handle = None
            if job.stopped_requested or (result_data is None and rc != 0 and _stopped_since(job.started_at)):
                status = "stopped"
            elif isinstance(result_data, dict) and result_data.get("status"):
                status = str(result_data["status"])
            else:
                status = "success" if rc == 0 else "error"
        snap: dict[str, Any] = {
            "job_id": job.job_id,
            "mode": job.mode,
            "provider": job.provider,
            "model": job.model,
            "task": job.task,
            "pid": job.pid,
            "status": status,
            "returncode": rc,
            "elapsed_seconds": round(time.time() - job.started_at, 2),
            "log_path": str(job.log_path),
            "result_path": str(job.result_path),
        }
        if result_data is not None:
            snap["result"] = result_data
        if tail_lines > 0 and job.log_path.is_file():
            try:
                lines = job.log_path.read_text(encoding="utf-8", errors="replace").splitlines()
                snap["log_tail"] = "\n".join(lines[-tail_lines:])
            except Exception as exc:
                snap["log_tail_error"] = str(exc)
        return snap


STATE = ServerState()


# ---------------------------------------------------------------------------
# MCP Server definition
# ---------------------------------------------------------------------------

mcp = MCPServer(
    name="autocua-mcp",
    title="AutoCua MCP Server",
    version=MCP_WRAPPER_VERSION,
    description=(
        "Full-capability MCP wrapper around AutoCua 4.1.0: Windows desktop UI scanning/OCR/control, "
        "dedicated isolated Agent Screen desktop, Chrome/CDP browser scanning, Rust shell sandbox, "
        "web search, Android ADB/UI scanning, vault/conversation metadata, and async autonomous agents."
    ),
    instructions=(
        "Start by calling `autocua_status` to check available capabilities, API keys, Chrome, ADB, "
        "and driver readiness. Before clicking/typing by element_id, run `desktop_scan` or "
        "`agent_screen_scan` first to populate the element index map, and pass its `scan_id` with each element_id. "
        "Pass `app` with desktop typewrite/hotkey so the keys reach that window. Prefer `agent_screen_*` tools "
        "for isolated desktop automation that does not steal the user's cursor. For autonomous multi-step "
        "agent runs, use `agent_run_start` and poll `agent_run_status`. For files use the `file_*` tools, not the shell: "
        "`file_search` finds names on all drives at once, `file_grep` finds text, `file_download` and `file_upload` move whole files "
        "(PDF, pictures) and `file_watch` waits for a new one. Commands that take minutes go to `shell_job_start`. Look at `user_presence` "
        "before you open windows on the user's desktop; `user_ask` asks them something there, `user_notify` tells them."
    ),
)
