"""The disposable window of action_app.cs, and what tests and benchmarks need around it. Use only AutoCua's own
interpreter (AUTOCUA_PYTHON) for what imports this."""
import ctypes
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
if os.environ.get("AUTOCUA_NATIVE_PYD"):
    import conftest  # noqa: F401  this source tree with that built module; without it, the AutoCua that is installed
CSC = Path(os.environ["WINDIR"], r"Microsoft.NET\Framework64\v4.0.30319\csc.exe")


def build(folder=None):
    """action_app.exe, compiled once for each version of its source."""
    source = HERE / "action_app.cs"
    out = Path(folder or tempfile.gettempdir(), f"autocua_action_app_{int(source.stat().st_mtime)}.exe")
    if not out.is_file():
        wpf = CSC.parent / "WPF"
        made = subprocess.run([str(CSC), "/nologo", "/target:winexe", f"/out:{out}", f"/lib:{wpf}",
                               "/r:PresentationFramework.dll,PresentationCore.dll,WindowsBase.dll,System.Xaml.dll,"
                               "UIAutomationTypes.dll,UIAutomationProvider.dll", str(source)], capture_output=True, text=True)
        if made.returncode:
            raise RuntimeError(made.stdout + made.stderr)
    return out


def idle_seconds():
    class Info(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint), ("time", ctypes.c_uint)]

    info = Info(ctypes.sizeof(Info))
    ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info))
    return ((ctypes.windll.kernel32.GetTickCount() - info.time) & 0xFFFFFFFF) / 1000


class Busy(SystemExit):
    """Somebody is using the machine, or another window came in front: the test ends before it types into it."""


def wait_for_quiet(seconds=5, patience=45):
    """Until nobody has touched mouse or keyboard for some seconds. Busy when that does not come."""
    end = time.monotonic() + patience
    while idle_seconds() < seconds:
        if time.monotonic() > end:
            print("BUSY somebody is using the machine", flush=True)
            raise Busy(3)
        time.sleep(0.2)


def keys_only_for(*names):
    """From now on every key goes out only while a window of one of these programs is in front."""
    import keyboard
    import psutil
    import win32gui
    import win32process
    from AutoCua.windows.engine import input as native_input

    def guarded(real):
        def send(*args, **kwargs):
            front = win32gui.GetForegroundWindow()
            name = psutil.Process(win32process.GetWindowThreadProcessId(front)[1]).name() if front else ""
            if not name.startswith(tuple(names)):
                print(f"BUSY '{name}' came in front", flush=True)
                os._exit(3)
            return real(*args, **kwargs)
        return send
    keyboard.send, native_input._send = guarded(keyboard.send), guarded(native_input._send)


class App:
    """`with App() as app`: the window, up and in front."""

    def __init__(self, *options):
        self.options = options
        folder = Path(tempfile.mkdtemp(prefix="autocua-actions-"))
        self.log, self.commands = folder / "log.jsonl", folder / "commands.txt"
        self.log.touch()
        self.commands.touch()

    def __enter__(self):
        wait_for_quiet()
        self.process = subprocess.Popen([str(build()), str(self.log), str(self.commands), *self.options])
        self.hwnd = int(self.wait("ready", timeout=20)["name"])
        return self

    def __exit__(self, *_):
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait(10)

    def events(self):
        out = []
        for line in self.log.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                pass                    # being written
        return out

    def wait(self, event, name=None, after=0, timeout=5.0):
        end = time.monotonic() + timeout
        while True:
            found = next((e for e in self.events() if e["event"] == event and e["ns"] > after
                          and (name is None or e["name"] == name)), None)
            if found or time.monotonic() > end:
                if not found:
                    raise TimeoutError(f"{event} {name}: {self.events()[-5:]}")
                return found
            time.sleep(0.005)

    def count(self, event, name):
        return sum(e["event"] == event and e["name"] == name for e in self.events())

    def tell(self, command):
        """One of the commands of action_app.cs, done when this returns."""
        before = time.perf_counter_ns()
        with open(self.commands, "a", encoding="utf-8") as f:
            f.write(command + "\n")
        self.wait("did", command, before)
        time.sleep(0.05)


def scanned(scanner, name, kind=None):
    """(index, entry) of an element of the last scan, by its name."""
    for index, info in scanner.elements_mapping.items():
        if info.get("name") == name and (kind is None or info.get("type") == kind):
            return index, info
    raise LookupError(f"{name}: {sorted({str(i.get('name'))[:30] for i in scanner.elements_mapping.values()})[:60]}")


def clipboard_is_plain():
    """Can what the user has copied be put back after a paste to the last byte? Without that, tests do not paste."""
    import win32clipboard

    try:
        win32clipboard.OpenClipboard()
    except Exception:
        return False
    try:
        kind, kinds = win32clipboard.EnumClipboardFormats(0), []
        while kind:
            kinds.append(kind)
            kind = win32clipboard.EnumClipboardFormats(kind)
    finally:
        win32clipboard.CloseClipboard()
    return not {2, 3, 9, 14, 0x80, 0x82, 0x83, 0x8E} & set(kinds)


class Hands:
    """AutoCua's own scanner and controller on the user's screen, as the agent has them."""

    def __init__(self, stop_event=None):
        from AutoCua.windows.controller.view import ControllerView
        from AutoCua.windows.tree.element import ELEMENT_CONFIG, UIElementScanner

        self.scanner, self.view = UIElementScanner(ELEMENT_CONFIG), ControllerView(stop_event=stop_event)
        self.service, self.keys = self.view.controller_service, self.view.hotkey_service

    def look(self):
        self.scanner.scan_elements()
        self.view.set_elements(self.scanner.get_elements_mapping(), self.scanner.application_name)
        return self

    def find(self, name, kind=None):
        return scanned(self.scanner, name, kind)[0]

    @property
    def outcome(self):
        """What the observer last said, or None."""
        outcomes = self.service.observer.outcomes
        return outcomes[-1] if outcomes else None


def end_profile(folder):
    """End the browser that runs on a profile folder of a test: it leaves its first process behind."""
    import psutil

    for process in psutil.process_iter(["name", "cmdline"]):
        if process.info["name"] in ("msedge.exe", "chrome.exe") and any(
                part.startswith("--user-data-dir=") and str(folder) in part for part in process.info["cmdline"] or ()):
            try:
                process.kill()
            except psutil.NoSuchProcess:
                pass
