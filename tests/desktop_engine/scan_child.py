"""Scan a small window of its own, with every search of the whole desktop made to fail and its title out of date.
UI Automation takes half a second to list the desktop's windows: the scan asks for each window by handle."""
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import conftest  # noqa: E402,F401

import win32con  # noqa: E402
import win32gui  # noqa: E402

from pywinauto.uia_defines import IUIA  # noqa: E402

from AutoCua.windows.tree import element as tree  # noqa: E402

ready, box = threading.Event(), []


class NoDesktopSearch:
    def __init__(self, uia):
        self._uia = uia

    def __getattr__(self, name):
        if name.startswith("GetRootElement"):
            raise AssertionError("searched the whole desktop")
        return getattr(self._uia, name)


def window():
    style = win32con.WS_CHILD | win32con.WS_VISIBLE
    owner = win32gui.CreateWindowEx(win32con.WS_EX_NOACTIVATE | win32con.WS_EX_TOOLWINDOW, "STATIC", "new title",
                                    win32con.WS_POPUP | win32con.WS_VISIBLE, 40, 40, 300, 150, 0, 0, 0, None)
    win32gui.CreateWindow("BUTTON", "Select", style, 20, 20, 120, 40, owner, 0, 0, None)
    box.append(owner)
    ready.set()
    win32gui.PumpMessages()


threading.Thread(target=window, daemon=True).start()
ready.wait(10)
hwnd = box[0]
print("listed", hasattr(tree, "_shown_top_level_windows") and hwnd in tree._shown_top_level_windows())
tree._uia = NoDesktopSearch(tree._uia)
IUIA().root = None                      # what pywinauto's Desktop() and a title search start from
tree.get_topmost_app = lambda: (hwnd, "old title", "STATIC")
tree.detect_popup = tree.detect_system_tray_overflow = lambda: None
scanner = tree.UIElementScanner(tree.ELEMENT_CONFIG)
scanner.scan_elements()
print("button", any(e["name"] == "Select" and e["type"] == "Button" for e in scanner.elements_mapping.values()))
print("win32", any(e["name"] == "Select" for e in scanner.win32_elements))
print("taskbar", bool(scanner.taskbar_tree) or not scanner.taskbar_visible)
