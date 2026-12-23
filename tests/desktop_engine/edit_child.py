"""Read a real EDIT control back through UI Automation. It is its own window, shown off every screen."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import conftest  # noqa: E402,F401

import threading  # noqa: E402

import win32con  # noqa: E402
import win32gui  # noqa: E402

from AutoCua.windows.engine.verify import element_text, wait_for_text  # noqa: E402

ready, box = threading.Event(), []


def window():
    edit = win32gui.CreateWindowEx(win32con.WS_EX_NOACTIVATE, "EDIT", None,
                                   win32con.WS_POPUP | win32con.WS_VISIBLE, -20000, -20000, 200, 40,
                                   0, 0, 0, None)
    win32gui.SetWindowText(edit, "typed value")
    box.append(edit)
    ready.set()
    win32gui.PumpMessages()


threading.Thread(target=window, daemon=True).start()
ready.wait(10)
from pywinauto.controls.uiawrapper import UIAWrapper  # noqa: E402
from pywinauto.uia_element_info import UIAElementInfo  # noqa: E402

element = UIAWrapper(UIAElementInfo(box[0]))
print(wait_for_text(lambda: element_text(element), "typed value").status)
print(wait_for_text(lambda: element_text(element), "other", timeout=0.2).status)
