"""Latency benchmarks of the Windows desktop engine. Writes numbers only: no picture is saved.

    python tests/desktop_engine/bench.py --out bench.json [--mcp-root DIR]

It reads your screen (capture, scan, OCR) and sends only input that does nothing
(a mouse move by 0,0 and a key no program uses). The click is timed on the Agent
screen, in a window of its own. `--mcp-root` is the folder that holds the
autocua_mcp package; its server is started here, over stdio.
"""
import argparse
import asyncio
import ctypes
import io
import json
import os
import platform
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import conftest  # noqa: E402,F401  (the source tree, and the built module when named)

import psutil  # noqa: E402
from PIL import ImageGrab  # noqa: E402

from AutoCua.windows.engine import monitors  # noqa: E402
from AutoCua.windows.engine.perception import RATES, PerceptionService  # noqa: E402
from AutoCua.windows.engine.timing import Recorder  # noqa: E402

N = 100        # warm samples of a fast operation
SLOW = 20      # of a slow one
recorder, usage, notes = Recorder(), {}, []
me = psutil.Process()


def run(name, function, times=N):
    cpu, wall = sum(me.cpu_times()[:2]), time.perf_counter()
    try:
        for _ in range(times + 1):
            with recorder.measure(name):
                function()
    except Exception as e:
        notes.append(f"{name}: not measured: {type(e).__name__}: {e}")
        recorder.samples.pop(name, None)
        return
    used = sum(me.cpu_times()[:2]) - cpu
    usage[name] = {"cpu_percent_of_one_core": round(100 * used / (time.perf_counter() - wall), 1),
                   "rss_mb": round(me.memory_info().rss / 1e6, 1)}
    print(name, recorder.summary()[name], flush=True)


def bitblt_primary():
    """The primary screen's pixels with GDI calls alone, no library in between."""
    user32, gdi32 = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
    for f in (user32.GetDC, gdi32.CreateCompatibleDC, gdi32.CreateCompatibleBitmap, gdi32.SelectObject):
        f.restype = wintypes.HANDLE
    user32.GetDC.argtypes = [wintypes.HWND]
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HANDLE]
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HANDLE]
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_int]
    gdi32.SelectObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    gdi32.BitBlt.argtypes = [wintypes.HANDLE] + [ctypes.c_int] * 4 + [wintypes.HANDLE] + [ctypes.c_int] * 2 + [wintypes.DWORD]
    gdi32.GetDIBits.argtypes = [wintypes.HANDLE, wintypes.HANDLE, wintypes.UINT, wintypes.UINT, ctypes.c_void_p,
                                ctypes.c_void_p, wintypes.UINT]
    gdi32.DeleteObject.argtypes = gdi32.DeleteDC.argtypes = [wintypes.HANDLE]
    with monitors.physical_pixels():
        w, h = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
        screen = user32.GetDC(None)
        dc = gdi32.CreateCompatibleDC(screen)
        bitmap = gdi32.CreateCompatibleBitmap(screen, w, h)
        before = gdi32.SelectObject(dc, bitmap)
        try:
            gdi32.BitBlt(dc, 0, 0, w, h, screen, 0, 0, 0x00CC0020)
            gdi32.SelectObject(dc, before)
            header = (ctypes.c_uint32 * 10)(40, w, -h & 0xFFFFFFFF, 1 | 32 << 16)
            pixels = ctypes.create_string_buffer(w * h * 4)
            gdi32.GetDIBits(dc, bitmap, 0, h, pixels, ctypes.byref(header), 0)
        finally:
            gdi32.DeleteObject(bitmap)
            gdi32.DeleteDC(dc)
            user32.ReleaseDC(None, screen)


class _Mouse(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("data", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


class _Key(ctypes.Structure):
    _fields_ = [("vk", wintypes.WORD), ("scan", wintypes.WORD), ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("extra", ctypes.c_size_t)]


class _Union(ctypes.Union):
    _fields_ = [("mouse", _Mouse), ("key", _Key)]


class _Input(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _Union)]


def send(*inputs):
    array = (_Input * len(inputs))(*inputs)
    if ctypes.windll.user32.SendInput(len(inputs), array, ctypes.sizeof(_Input)) != len(inputs):
        raise OSError("SendInput refused (a locked or elevated screen)")


def desktop():
    primary = monitors.monitors()[0]
    run("capture/native_gdi_primary", bitblt_primary)
    run("capture/python_imagegrab_primary", ImageGrab.grab)
    run("capture/engine_all_monitors", monitors.capture, SLOW)
    picture = ImageGrab.grab()

    def encode(fmt, **options):
        picture.save(io.BytesIO(), format=fmt, **options)

    run("encode/jpeg_q85", lambda: encode("JPEG", quality=85), SLOW)
    run("encode/png", lambda: encode("PNG"), SLOW)
    run("input/mouse_move_zero", lambda: send(_Input(0, _Union(mouse=_Mouse(flags=1)))))
    run("input/key_unassigned", lambda: send(_Input(1, _Union(key=_Key(vk=0xE8))),
                                             _Input(1, _Union(key=_Key(vk=0xE8, flags=2)))))
    notes.append(f"primary monitor {primary.width}x{primary.height} at {primary.dpi} dpi")

    try:
        from AutoCua.windows.tree.element import ELEMENT_CONFIG, UIElementScanner
        from AutoCua.windows.tree.ocr_detection import OCRScanner

        def scan():
            UIElementScanner(ELEMENT_CONFIG).scan_elements()

        run("scan/accessibility", scan, SLOW)
        run("scan/ocr", lambda: OCRScanner().scan(), SLOW)
    except Exception as e:
        notes.append(f"scan/ocr: not measured: {type(e).__name__}: {e}")


def perception():
    out = {}
    for fps in RATES:
        service = PerceptionService(fps=fps, capture=ImageGrab.grab)
        cpu, wall = sum(me.cpu_times()[:2]), time.perf_counter()
        with service:
            time.sleep(8)
        seconds = time.perf_counter() - wall
        out[str(fps)] = {"achieved_fps": round(service.stats["captured"] / seconds, 1),
                         "changed_frames": service.stats["changed"],
                         "cpu_percent_of_one_core": round(100 * (sum(me.cpu_times()[:2]) - cpu) / seconds, 1),
                         "rss_mb": round(me.memory_info().rss / 1e6, 1)}
        print("perception", fps, out[str(fps)], flush=True)
    return out


def agent_screen():
    from AutoCua.agent_screen.windows import service

    if service._windows_there(apps=True):
        notes.append("agent screen: skipped, another one has apps open")
        return
    screen = service.agent_screen()
    try:
        started = screen.launch(f'"{sys.executable}" "{HERE / "click_app.py"}"')
        if not started.get("window"):
            notes.append(f"agent screen: the test window did not come up: {started}")
            return
        time.sleep(1.5)
        area = tuple(screen.screen[k] for k in ("x0", "y0", "width", "height"))
        run("agent_screen/capture_native", service._desktop.shot, N)
        clamp = service._keep_in_picture
        for _ in range(N * 2 + 1):          # before and after in turn, so that both see the same machine
            for name, check in (("without", lambda area: []), ("with", clamp)):
                service._keep_in_picture = check
                with recorder.measure(f"agent_screen/shot_{name}_window_check"):
                    screen.shot()
        service._keep_in_picture = clamp
        for name in ("without", "with"):
            key = f"agent_screen/shot_{name}_window_check"
            print(key, recorder.summary()[key], flush=True)
        run("agent_screen/keep_in_picture", lambda: clamp(area), N)
        on_second_desktop(service, lambda: clicks(service, screen))
    finally:
        service.stop()


def on_second_desktop(service, work):
    """Run `work` on a thread of the second desktop: a message can only be posted from there."""
    def body():
        user32 = ctypes.WinDLL("user32")
        user32.OpenDesktopW.restype = wintypes.HANDLE
        user32.SetThreadDesktop.argtypes = [wintypes.HANDLE]
        desk = user32.OpenDesktopW(service._DESKTOP, 0, False, 0x10000000)
        if not desk or not user32.SetThreadDesktop(desk):
            notes.append("agent screen: click not timed, the second desktop could not be joined")
            return
        work()

    thread = threading.Thread(target=body)
    thread.start()
    thread.join(120)


def clicks(service, screen):
    """A posted click on the test window, timed until the picture shows its new colour."""
    hwnd = next(iter(service._windows_there(apps=True)))
    x, y = 450, 300                                    # inside the 900x600 test window at the top left

    def click_to_visible():
        before = screen.shot().getpixel((x, y))
        service._user32.PostMessageW(hwnd, 0x0201, 1, (100 << 16) | 100)
        service._user32.PostMessageW(hwnd, 0x0202, 0, (100 << 16) | 100)
        end = time.monotonic() + 2.0
        while screen.shot().getpixel((x, y)) == before:
            if time.monotonic() > end:
                raise TimeoutError("the click did not show")

    run("agent_screen/click_to_visible", click_to_visible, SLOW)


async def mcp(root):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    parameters = StdioServerParameters(command=sys.executable, args=["-m", "autocua_mcp.server", "--transport", "stdio"],
                                       cwd=root)
    async with stdio_client(parameters) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            for name, tool, arguments, times in (
                    ("mcp/list_tools", None, None, N),
                    ("mcp/desktop_screenshot", "desktop_screenshot", {"max_width": 1920}, SLOW * 2)):
                for _ in range(times + 1):
                    with recorder.measure(name):
                        result = await (session.call_tool(tool, arguments) if tool else session.list_tools())
                    if tool and result.is_error:
                        raise RuntimeError(result.content[0].text)
                print(name, recorder.summary()[name], flush=True)


def direct_screenshot():
    """What the MCP server's desktop_screenshot does, without MCP around it."""
    import base64

    picture = ImageGrab.grab()
    out = io.BytesIO()
    picture.convert("RGB").save(out, format="JPEG", quality=85)
    base64.b64encode(out.getvalue())


def main():
    global recorder
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="bench.json")
    parser.add_argument("--mcp-root")
    parser.add_argument("--agent-screen-only", action="store_true", help="replace only those rows in --out")
    arguments = parser.parse_args()
    if arguments.agent_screen_only:
        agent_screen()
        report = json.loads(Path(arguments.out).read_text(encoding="utf-8"))
        report["latency"] = {k: v for k, v in report["latency"].items() if not k.startswith("agent_screen/")}
        report["latency"].update(recorder.summary())
        report["usage"].update(usage)
        report["notes"] = [n for n in report["notes"] if not n.startswith(("agent_screen/", "agent screen:"))] + notes
        Path(arguments.out).write_text(json.dumps(report, indent=2), encoding="utf-8")
        print("\n".join(notes))
        return
    desktop()
    run("python/desktop_screenshot_equivalent", direct_screenshot, SLOW * 2)
    if arguments.mcp_root:
        try:
            asyncio.run(mcp(arguments.mcp_root))
        except Exception as e:
            notes.append(f"mcp: not measured: {type(e).__name__}: {e}")
    rates = perception()
    if os.environ.get("AUTOCUA_NATIVE_PYD"):
        agent_screen()
    report = {"machine": {"os": platform.platform(), "python": platform.python_version(),
                          "cpus": psutil.cpu_count(), "monitors": [vars(m) for m in monitors.monitors()]},
              "latency": recorder.summary(), "usage": usage, "perception": rates, "notes": notes}
    Path(arguments.out).write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("\n".join(notes))


if __name__ == "__main__":
    main()
