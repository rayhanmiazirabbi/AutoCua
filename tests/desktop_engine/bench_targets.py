"""The engineering targets, measured. `bench_targets.py PART --out FILE`, one part at a time: parts run
together would slow each other down.

    fast          input dispatch, capture, change detection
    mcp           transport overhead (--url of a running server, --mcp-root for one over stdio)
    continuous    what the perception service reaches at 30 FPS, and what it costs
    idle          CPU of the running MCP server with nothing asked of it (--url)
    interference  the user's focus, pointer, clipboard and windows while the Agent screen works

It reads your screen and sends only input that does nothing. No picture is saved.
"""
import argparse
import asyncio
import json
import os
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

import bench                                # noqa: E402  (its imports set up the source tree)
import psutil
from PIL import ImageDraw, ImageGrab

from AutoCua.windows.engine import monitors
from AutoCua.windows.engine.perception import PerceptionService
from AutoCua.windows.engine.verify import changed_box


def cpu_of(processes):
    return sum(sum(p.cpu_times()[:2]) for p in processes)


def fast(_):
    import pyautogui

    move = bench._Input(0, bench._Union(mouse=bench._Mouse(flags=1)))
    down = bench._Input(1, bench._Union(key=bench._Key(vk=0xE8)))
    up = bench._Input(1, bench._Union(key=bench._Key(vk=0xE8, flags=2)))
    bench.run("dispatch/mouse_sendinput", lambda: bench.send(move), 500)
    bench.run("dispatch/key_sendinput", lambda: bench.send(down, up), 500)
    bench.run("dispatch/mouse_pyautogui_as_used", lambda: pyautogui.moveRel(0, 0), 30)
    bench.run("capture/gdi_primary", bench.bitblt_primary, 200)
    bench.run("capture/imagegrab_primary", ImageGrab.grab, 200)
    primary = next(m for m in monitors.monitors() if m.primary)
    bench.run("capture/engine_primary", lambda: monitors.capture(primary), 40)
    frame = ImageGrab.grab().convert("RGB")
    same, small, whole = frame.copy(), frame.copy(), frame.point(lambda v: 255 - v)
    ImageDraw.Draw(small).rectangle((900, 500, 940, 520), fill=(255, 0, 255))
    assert changed_box(frame, same) is None and changed_box(frame, small) and changed_box(frame, whole)
    for name, other in (("same", same), ("small", small), ("whole", whole)):
        bench.run(f"change/{name}_1080p", lambda: changed_box(frame, other), 200)
    return {}


def mcp(arguments):
    from dotenv import dotenv_values
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from mcp.client.streamable_http import streamable_http_client
    import httpx2

    async def measure(session, way):
        await session.initialize()
        # agent_run_list looks at an empty list: what is left is the transport, both ways.
        for name, call in (("list_tools", session.list_tools),
                           ("empty_tool", lambda: session.call_tool("agent_run_list", {}))):
            for _ in range(301):
                with bench.recorder.measure(f"mcp/{way}_{name}"):
                    result = await call()
                assert not getattr(result, "is_error", False)
            print(f"mcp/{way}_{name}", bench.recorder.summary()[f"mcp/{way}_{name}"], flush=True)

    async def go():
        token = dotenv_values(Path(arguments.mcp_root) / ".env")["AUTOCUA_MCP_TOKEN"]
        async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=30) as client:
            async with streamable_http_client(arguments.url, http_client=client) as (read, write):
                async with ClientSession(read, write) as session:
                    await measure(session, "http")
        parameters = StdioServerParameters(command=sys.executable, cwd=arguments.mcp_root,
                                           args=["-m", "autocua_mcp.server", "--transport", "stdio"])
        async with stdio_client(parameters) as (read, write):
            async with ClientSession(read, write) as session:
                await measure(session, "stdio")

    asyncio.run(go())
    return {}


def continuous(_):
    primary = next(m for m in monitors.monitors() if m.primary)
    out = {}
    for name, capture in (("imagegrab_primary", ImageGrab.grab), ("gdi_primary_no_compare", None),
                          ("engine_primary", lambda: monitors.capture(primary))):
        cpu, start = cpu_of([bench.me]), time.perf_counter()
        if capture is None:                 # the ceiling: capture alone, as fast as it goes
            frames = 0
            while time.perf_counter() - start < 8:
                bench.bitblt_primary()
                frames += 1
        else:
            with PerceptionService(fps=30, capture=capture) as service:
                time.sleep(12)
            frames = service.stats["captured"]
        seconds = time.perf_counter() - start
        used = 100 * (cpu_of([bench.me]) - cpu) / seconds
        out[name] = {"fps": round(frames / seconds, 1), "cpu_one_core": round(used, 1),
                     "cpu_whole_machine": round(used / psutil.cpu_count(), 2)}
        print("continuous", name, out[name], flush=True)
    return out


def idle(arguments):
    port = urlparse(arguments.url).port
    pid = next(c.pid for c in psutil.net_connections("tcp")
               if c.status == psutil.CONN_LISTEN and c.laddr.port == port)
    processes = [psutil.Process(pid)] + psutil.Process(pid).children(recursive=True)
    readings = []
    for _ in range(6):
        cpu, start = cpu_of(processes), time.perf_counter()
        time.sleep(7)
        readings.append(round(100 * (cpu_of(processes) - cpu) / (time.perf_counter() - start), 3))
    out = {"cpu_one_core_per_7s": readings, "cpu_one_core": round(sum(readings) / len(readings), 3),
           "cpu_whole_machine": round(sum(readings) / len(readings) / psutil.cpu_count(), 4),
           "rss_mb": round(sum(p.memory_info().rss for p in processes) / 1e6, 1), "processes": len(processes)}
    print("idle", out)
    return out


class Watch:
    """What happens on the user's desktop, and whose doing it is. Focus, clipboard and new windows are looked
    at every 5 ms or so and named by the process behind them. Mouse and keyboard events are counted by a hook
    that reads one thing of them: whether a program injected them. Which key it was is not looked at."""

    def __init__(self):
        self.events, self.samples, self.stop = [], 0, threading.Event()
        self.input = {"injected_mouse": 0, "injected_keys": 0, "real_mouse": 0, "real_keys": 0}
        self.threads = [threading.Thread(target=t, daemon=True) for t in (self.work, self.hook)]

    @staticmethod
    def owner(hwnd):
        import win32process

        try:
            return psutil.Process(win32process.GetWindowThreadProcessId(hwnd)[1]).name() if hwnd else "none"
        except Exception:
            return "gone"

    def work(self):
        import win32clipboard
        import win32gui

        def look():
            windows = set()
            win32gui.EnumWindows(lambda h, _: windows.add(h) if win32gui.IsWindowVisible(h) else None, None)
            return win32gui.GetForegroundWindow(), win32clipboard.GetClipboardSequenceNumber(), windows

        start, before = time.perf_counter(), look()
        while not self.stop.wait(0.005):
            now, at = look(), round(time.perf_counter() - start, 2)
            self.samples += 1
            if now[0] != before[0]:
                self.events.append(("focus", at, self.owner(now[0])))
            if now[1] != before[1]:
                try:
                    holder = win32clipboard.GetClipboardOwner()
                except Exception:
                    holder = 0
                self.events.append(("clipboard", at, self.owner(holder)))
            self.events += [("window", at, f"{self.owner(h)}:{win32gui.GetClassName(h) if win32gui.IsWindow(h) else ''}")
                            for h in now[2] - before[2]]
            before = now

    def hook(self):
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32")
        kind = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, ctypes.c_void_p)
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, kind, wintypes.HINSTANCE, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = user32.CallNextHookEx.restype = ctypes.c_ssize_t
        user32.CallNextHookEx.argtypes = [ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, ctypes.c_void_p]
        user32.UnhookWindowsHookEx.argtypes = [ctypes.c_ssize_t]

        def counter(name, offset, bit):         # the flags' place in MSLLHOOKSTRUCT / KBDLLHOOKSTRUCT
            @kind
            def called(code, w, l):
                if code == 0:
                    injected = ctypes.c_uint32.from_address(l + offset).value & bit
                    self.input[("injected_" if injected else "real_") + name] += 1
                return user32.CallNextHookEx(0, code, w, l)
            return called

        mouse, keys = counter("mouse", 12, 0x01), counter("keys", 8, 0x10)
        hooks = [user32.SetWindowsHookExW(14, mouse, None, 0), user32.SetWindowsHookExW(13, keys, None, 0)]
        self.hooked = all(hooks)
        message = wintypes.MSG()
        while not self.stop.is_set():
            while user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):
                pass
            user32.MsgWaitForMultipleObjects(0, None, False, 20, 0x04FF)
        for each in hooks:
            user32.UnhookWindowsHookEx(each)

    def __enter__(self):
        for thread in self.threads:
            thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        for thread in self.threads:
            thread.join()

    def summary(self):
        return {**self.input, "hooked": self.hooked, "samples": self.samples,
                **{key: [e[1:] for e in self.events if e[0] == key] for key in ("focus", "clipboard", "window")}}


def interference(given):
    from AutoCua.agent_screen.windows import service
    from AutoCua.windows.controller.service import ControllerService
    from AutoCua.windows.tree.element import AgentScreenScanner

    if service._windows_there(apps=True):
        raise SystemExit("another Agent screen has apps open")
    with Watch() as control:                # an injected event is seen as one: the check of the check
        time.sleep(0.5)
        bench.send(*[bench._Input(0, bench._Union(mouse=bench._Mouse(dx=by, flags=1))) for by in (1, -1)])   # and back
        bench.send(bench._Input(1, bench._Union(key=bench._Key(vk=0xE8, flags=2))))
        time.sleep(0.5)
    out = {"control_mouse_and_key_injected": control.summary()}
    print(json.dumps(out), flush=True)
    actions, began = [], time.perf_counter()

    def done(name, reply):
        actions.append([round(time.perf_counter() - began, 2), name, reply.get("verification") or reply.get("status")])

    with Watch() as watch:
        screen = service.agent_screen()
        try:
            screen.launch(given.app or f'"{sys.executable}" "{bench.HERE / "form_app.py"}"')
            time.sleep(1.5)
            controller = ControllerService()
            controller.agent_screen = True
            for turn in range(given.turns):
                scanner = AgentScreenScanner()
                scanner.scan_elements()
                found = scanner.elements_mapping
                controller.set_elements(found, scanner.application_name)
                edit = next(n for n, e in found.items() if e["type"] == "Edit")
                done("input", controller.input(edit, f"turn {turn}"))
                done("typewrite", controller.typewrite(" more"))
                select = next(n for n, e in found.items() if e["name"] == "Select")
                done("click", controller.click(select))
                screen.shot()
        finally:
            service.stop()
    out["agent_screen_working"] = {**watch.summary(), "actions": actions}
    print(json.dumps(out["agent_screen_working"]))
    return out


if __name__ == "__main__":
    parts = {f.__name__: f for f in (fast, mcp, continuous, idle, interference)}
    parser = argparse.ArgumentParser()
    parser.add_argument("part", choices=parts)
    parser.add_argument("--out", required=True)
    parser.add_argument("--url", default="http://127.0.0.1:8765/mcp")
    parser.add_argument("--app", help="interference: another app to work in, with a text box and a Select button")
    parser.add_argument("--turns", type=int, default=3)
    parser.add_argument("--mcp-root", default=str(bench.HERE.parents[2]))
    given = parser.parse_args()
    result = parts[given.part](given)
    path = Path(given.out)
    report = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    report[given.part] = result or {"latency": bench.recorder.summary(), "notes": bench.notes}
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("\n".join(bench.notes))
