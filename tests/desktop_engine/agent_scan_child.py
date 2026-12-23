"""Scan and input on the Agent screen, in Character Map: a system app with a real edit control."""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import conftest  # noqa: E402,F401

from AutoCua.agent_screen.windows import service  # noqa: E402
from AutoCua.windows.controller import service as desk  # noqa: E402
from AutoCua.windows.controller.service import ControllerService  # noqa: E402
from AutoCua.windows.tree.element import AgentScreenScanner  # noqa: E402

CONTENT = "Windows.UI.Composition.DesktopWindowContentBridge"


def taskbar_has_content():
    """Windows gives the taskbar there its content some seconds after the desktop starts."""
    def look():
        return any(desk._user32.FindWindowExW(bar, None, CONTENT, None)
                   for kind in ("Shell_TrayWnd", "Shell_SecondaryTrayWnd")
                   for bar in [desk._user32.FindWindowExW(None, None, kind, None)] if bar)

    end = time.monotonic() + 20
    while time.monotonic() < end:
        if desk._on_second_desktop(look):
            return True
        time.sleep(0.5)
    return False


if service._windows_there(apps=True):
    print("BUSY")
    sys.exit()
screen = service.agent_screen()
try:
    screen.launch("charmap.exe")
    print("taskbar", "content" if taskbar_has_content() else "empty")
    scanner = AgentScreenScanner()
    scanner.scan_elements()
    x0, y0, w, h = (screen.screen[k] for k in ("x0", "y0", "width", "height"))
    found = scanner.elements_mapping
    outside = [e["name"] for e in found.values() if not (
        x0 <= e["rect"].left and y0 <= e["rect"].top and e["rect"].right <= x0 + w and e["rect"].bottom <= y0 + h)]
    print("outside", outside, "start", any(e["name"] == "Start" for e in found.values()))
    controller = ControllerService()
    controller.agent_screen = True
    controller.set_elements(found, scanner.application_name)
    edit = next(n for n, e in found.items() if e["type"] == "Edit")
    print("input", controller.input(edit, "MCP-OK").get("verification"))
    print("same", controller._read_back_on_agent_screen(edit, "MCP-OK", scanner.top_layer_info["hwnd"]).status)
    print("other", controller._read_back_on_agent_screen(edit, "something else", scanner.top_layer_info["hwnd"]).status)
    print("emptied", controller.input(edit, "").get("verification"))
    button = next(n for n, e in found.items() if e["name"] == "Copy")
    print("button", controller._read_back_on_agent_screen(button, "x", scanner.top_layer_info["hwnd"]).status)
finally:
    service.stop()
