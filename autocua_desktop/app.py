"""The window, the icon by the clock and the start of it all.

    python -m autocua_desktop [--hidden] [--home FOLDER] [--screen PROCESS]

Closing the window leaves the icon, and the server goes on. Quitting leaves the server and the tunnel running too: they are
processes of their own, and the app finds them again."""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import logging
import logging.handlers
import os
import sys
import threading
from ctypes import wintypes
from pathlib import Path
from typing import Any

TITLE = "AutoCua Control"
UI = Path(__file__).resolve().parent / "ui"
ICON = Path(__file__).resolve().parent / "app.ico"
CONTROL = "AutoCuaControl"                  # AutoCua/windows/safety/guard.py lets no agent use a window with this property
_DARK, _LIGHT = "#15171a", "#f1f0ea"
logger = logging.getLogger("autocua_desktop")

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.CreateEventW.restype = _kernel32.CreateMutexW.restype = wintypes.HANDLE
_kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
_kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
_kernel32.SetEvent.argtypes = _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]


class Only:
    """One app for each home. Another one that is started brings the first one's window up, and ends."""

    def __init__(self, folder: Path):
        name = "Local\\AutoCuaControl-" + hashlib.sha256(os.path.normcase(str(folder)).encode()).hexdigest()[:16]
        self._show = _kernel32.CreateEventW(None, False, False, name + "-show")
        self._mutex = _kernel32.CreateMutexW(None, False, name)
        self.first = ctypes.get_last_error() != 183

    def call_the_first(self) -> None:
        ctypes.windll.user32.AllowSetForegroundWindow(-1)
        _kernel32.SetEvent(self._show)

    def when_called(self, do) -> None:
        def wait():
            while _kernel32.WaitForSingleObject(self._show, 0xFFFFFFFF) == 0:
                do()
        threading.Thread(target=wait, name="only", daemon=True).start()


def page(dark: bool) -> str:
    """The page as one text: it needs no file server, and so no port."""
    import base64

    html = (UI / "index.html").read_text(encoding="utf-8")
    html = html.replace('<html lang="en">', f'<html lang="en" data-theme="{"dark" if dark else "light"}">')
    html = html.replace("logo.png", "data:image/png;base64," + base64.b64encode((UI / "logo.png").read_bytes()).decode("ascii"))
    return (html.replace("/*app.css*/", (UI / "app.css").read_text(encoding="utf-8"))
            .replace("/*app.js*/", (UI / "app.js").read_text(encoding="utf-8")))


def windows_is_dark() -> bool:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


class App:
    def __init__(self, home, hidden: bool):
        from .api import Api
        from .server import Server
        from .tunnel import Tunnel
        from .watch import Watch

        self.home, self.hidden = home, hidden
        self.server = Server(home)
        self.tunnel = Tunnel(home, self.server)
        self.watch = Watch(home, self.server, self.tunnel, self.tell)
        self.watch.visible = not hidden
        self.watch.on_change = self._icon_follows
        self.api = Api(home, self.server, self.tunnel, self.watch, self)
        self.window: Any = None
        self._icon: Any = None
        self._items: dict[str, Any] = {}
        self._quitting = self._told_of_tray = False
        self._said: Any = None

    # ---- the window

    def run(self) -> None:
        import webview

        dark = self._dark()
        self.window = webview.create_window(TITLE, html=page(dark), js_api=self.api, width=1180, height=780, min_size=(860, 560),
                                            hidden=self.hidden, background_color=_DARK if dark else _LIGHT, text_select=True)
        self.window.events.closing += self._closing
        self.window.events.shown += self._made
        webview.start(self._started, private_mode=False, storage_path=str(self.home.own / "webview"), icon=str(ICON),
                      debug=os.environ.get("AUTOCUA_DESKTOP_DEBUG") == "1")
        self._quitting = True
        self.watch.end()

    def _started(self) -> None:
        self.watch.start()
        if self.home.settings["server_with_app"]:
            told = self.api.server_start()
            if not told["ok"] or told.get("note"):
                self.tell("AutoCua", told.get("error") or told["note"])
        else:                               # one that runs already is left to whoever started it
            self.watch.look()
        if self.home.settings["voice_with_app"]:
            told = self.api.voice_start()
            if not told["ok"]:
                self.tell("AutoCua Voice", told["error"])

    def _made(self) -> None:
        try:
            self._on_window(self._dress)
        except Exception:
            logger.exception("the icon by the clock")

    def _on_window(self, do) -> None:
        """On the window's own thread, as Windows Forms wants it."""
        from System import Action

        form = self.window.native
        if form.InvokeRequired:
            form.BeginInvoke(Action(do))
        else:
            do()

    def _dress(self) -> None:
        handle = self.window.native.Handle.ToInt64()
        user32 = ctypes.windll.user32
        user32.SetPropW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.HANDLE]
        user32.SetPropW(handle, CONTROL, 1)
        self.watch.screens.window = handle
        self.paint()
        if self._icon is None:
            self._make_icon()

    def _dark(self) -> bool:
        theme = self.home.settings["theme"]
        return windows_is_dark() if theme == "system" else theme == "dark"

    def paint(self) -> None:
        """The title bar in the page's colors."""
        def do():
            value = ctypes.c_int(self._dark())
            handle = wintypes.HWND(self.window.native.Handle.ToInt64())
            ctypes.windll.dwmapi.DwmSetWindowAttribute(handle, 20, ctypes.byref(value), 4)
            color = ctypes.c_int(0x001A1715 if self._dark() else 0x00EAF0F1)         # BGR
            ctypes.windll.dwmapi.DwmSetWindowAttribute(handle, 35, ctypes.byref(color), 4)
        self._on_window(do)

    def called(self) -> None:
        """Another start of the app asks for the window, or for an Agent Screen in it (Home.ask_for)."""
        self.show()
        try:
            self.window.run_js("refresh()")
        except Exception as e:              # the page asks by itself in two seconds
            logger.info("the page was not told: %r", e)

    def show(self) -> None:
        self.watch.visible = True
        self.watch._wake.set()
        self.window.show()
        self.window.restore() if self._minimized() else None

        def front():
            self.window.native.Activate()
            ctypes.windll.user32.SetForegroundWindow(wintypes.HWND(self.window.native.Handle.ToInt64()))
        self._made()
        self._on_window(front)

    def _minimized(self) -> bool:
        return bool(ctypes.windll.user32.IsIconic(wintypes.HWND(self.window.native.Handle.ToInt64())))

    def _closing(self):
        if self._quitting or not self.home.settings["close_to_tray"] or self._icon is None:
            self._remove_icon()
            return True
        threading.Thread(target=self._hide, daemon=True).start()    # not from in here: the window waits for this answer
        return False

    def _hide(self) -> None:
        self.window.hide()
        self.watch.visible = False
        self.watch.screens.give()           # an agent must not wait for someone who has left
        if not self._told_of_tray:
            self._told_of_tray = True
            self.tell(TITLE, "It goes on here by the clock. Right-click to quit.")

    def quit(self) -> None:
        self._quitting = True
        threading.Thread(target=self.window.destroy, daemon=True).start()

    def choose_program(self) -> str | None:
        import webview

        found = self.window.create_file_dialog(webview.FileDialog.OPEN, file_types=("Programs (*.exe)",))
        return found[0] if found else None

    # ---- the icon by the clock

    def _make_icon(self) -> None:
        import clr

        clr.AddReference("System.Windows.Forms")
        clr.AddReference("System.Drawing")
        from System.Drawing import Icon
        from System.Windows.Forms import ContextMenuStrip, MouseButtons, NotifyIcon

        menu = ContextMenuStrip()

        def add(name: str, text: str, do) -> None:
            item = menu.Items.Add(text)
            item.Click += lambda *_: threading.Thread(target=do, daemon=True).start()
            self._items[name] = item

        def answered(call):
            def do():
                told = call()
                if not told["ok"]:
                    self.tell("AutoCua", told["error"])
            return do

        def server():
            answered(self.api.server_stop if self.watch.now.get("server", {}).get("state") == "on" else self.api.server_start)()

        def stop():
            answered(self.api.resume if self.watch.now.get("safety", {}).get("stopped") else self.api.stop_all)()

        add("open", "Open", self.show)
        add("stop", "Stop all agents", stop)
        add("server", "Start server", server)
        add("quit", "Quit (server goes on)", self.quit)
        icon = NotifyIcon()
        icon.Icon, icon.Text, icon.ContextMenuStrip, icon.Visible = Icon(str(ICON)), TITLE, menu, True
        icon.MouseClick += lambda _s, e: threading.Thread(target=self.show, daemon=True).start() if e.Button == MouseButtons.Left else None
        icon.BalloonTipClicked += lambda *_: threading.Thread(target=self.show, daemon=True).start()
        self._icon = icon
        if self.watch.now.get("ready"):
            self._said = None
            self._icon_follows(self.watch.now)

    def _icon_follows(self, now: dict[str, Any]) -> None:
        said = (now["server"]["state"], now["tunnel"]["state"], bool(now["safety"].get("stopped")))
        if self._icon is None or said == self._said:
            return
        self._said = said

        def do():
            if self._icon is None:
                return
            server, tunnel, stopped = said
            self._icon.Text = ("AutoCua: agents are stopped" if stopped else
                               f"AutoCua: server {'on' if server == 'on' else 'off'}, tunnel {'on' if tunnel == 'on' else 'off'}")
            self._items["server"].Text = "Stop server" if server == "on" else "Start server"
            self._items["stop"].Text = "Let agents act again" if stopped else "Stop all agents"
        self._on_window(do)

    def tell(self, title: str, text: str) -> None:
        """A notice by the clock."""
        logger.info("notice: %s: %s", title, text)
        if self._icon is not None:
            self._on_window(lambda: self._icon and self._icon.ShowBalloonTip(5000, title, text[:250], 0))

    def _remove_icon(self) -> None:
        icon, self._icon = self._icon, None
        if icon is not None:
            def do():
                icon.Visible = False
                icon.Dispose()
            self._on_window(do)


def main() -> int:
    parser = argparse.ArgumentParser(prog="autocua_desktop", description="Run and watch the AutoCua MCP server.")
    parser.add_argument("--hidden", action="store_true", help="start with only the icon by the clock")
    parser.add_argument("--screen", type=int, help="show the Agent Screen of this process")
    parser.add_argument("--home", help="the folder with .env and AutoCua_data")
    given = parser.parse_args()

    from .home import Home

    home = Home(given.home)
    if given.screen:
        home.ask_for(given.screen)
    only = Only(home.folder)
    if not only.first:
        if not given.hidden:
            only.call_the_first()
        return 0
    handler = logging.handlers.RotatingFileHandler(home.app_log, maxBytes=1_000_000, backupCount=1, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=[handler], force=True)
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("AutoCua.Control")
    try:
        app = App(home, given.hidden)
        only.when_called(app.called)
        app.run()
        return 0
    except Exception as e:
        logger.exception("the app ended")
        ctypes.windll.user32.MessageBoxW(None, f"AutoCua Control could not start.\n\n{type(e).__name__}: {e}\n\nLog: {home.app_log}", TITLE, 0x10)
        return 1
    finally:
        logging.shutdown()
