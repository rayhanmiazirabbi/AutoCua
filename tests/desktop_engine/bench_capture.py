"""Phase 3 benchmarks: every way of capture, on content that really changes.

    bench_capture.py PART --out FILE [--samples N]

    animated     each backend, each monitor and both at once: FPS of frames proven new (the window numbers
                 them), and how long each part of a frame took. CPU, GPU and memory with it.
    change       change detection alone: PIL as before, native comparison, Windows' own word
    transfer     whole-picture transfer from the graphics card, encoding, and a screenshot as the tools make it
    observe      from posting a press to a test window until its effect is in a captured picture
    dispatch     input calls
    agent        the Agent screen: its picture, and a posted click until it shows
    watching     what the runtime costs with OCR on: a still screen, and a small animation
    screenshot   desktop_screenshot through MCP (--url, --mcp-root)

One part at a time. Test windows are small, on top, and never take the focus. Percentiles are over all samples but
the first.
"""
import argparse
import io
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import conftest  # noqa: E402,F401

import anim_app  # noqa: E402
import psutil  # noqa: E402
import win32gui  # noqa: E402
import win32pdh  # noqa: E402
from PIL import ImageDraw  # noqa: E402

from AutoCua.windows.engine import capture  # noqa: E402
from AutoCua.windows.engine.timing import percentile  # noqa: E402
from AutoCua.windows.engine.verify import changed_box  # noqa: E402

me = psutil.Process()
AT = (24, 24)               # the test window's place on its monitor


def row(values, digits=3):
    warm = values[1:]
    return {"n": len(warm), "p50": round(percentile(warm, 0.5), digits), "p95": round(percentile(warm, 0.95), digits),
            "p99": round(percentile(warm, 0.99), digits)}


def window(place, *options):
    app = subprocess.Popen([sys.executable, str(Path(anim_app.__file__)), str(place[0] + AT[0]), str(place[1] + AT[1]),
                            "--seconds", "120", *options], stdout=subprocess.PIPE, text=True)
    return app, int(app.stdout.readline())


def close(app, hwnd):
    win32gui.PostMessage(hwnd, 0x0010, 0, 0)
    end = app.stdout.readline().split()
    app.wait(5)
    return int(end[1]) / float(end[2])          # its own frames a second


def pixel_of(session, rows):
    """pixel(x, y) of the test window, from a read of its first rows only."""
    width = anim_app.WIDTH
    data = session.pixels((AT[0], AT[1], AT[0] + width, AT[1] + rows))
    return lambda x, y: tuple(data[(y * width + x) * 4:][2::-1]) if (y * width + x) == 0 else (
        data[(y * width + x) * 4 + 2], data[(y * width + x) * 4 + 1], data[(y * width + x) * 4])


class Load:
    """CPU, GPU and memory of this process while something runs."""

    def __enter__(self):
        self.gpu, self.stop = [], threading.Event()
        self.thread = threading.Thread(target=self.sample, daemon=True)
        self.cpu, self.start = sum(me.cpu_times()[:2]), time.perf_counter()
        self.thread.start()
        return self

    def sample(self):
        self.stop.wait(1.0)                     # the counters are there once the graphics card has been used
        query, counters = win32pdh.OpenQuery(), []
        try:
            for path in win32pdh.ExpandCounterPath(rf"\GPU Engine(pid_{me.pid}_*)\Utilization Percentage"):
                counters.append(win32pdh.AddCounter(query, path))
        except Exception:
            return
        while counters and not self.stop.wait(1.0):
            total = 0.0
            try:
                win32pdh.CollectQueryData(query)
            except Exception:
                continue
            for counter in counters:
                try:
                    total += win32pdh.GetFormattedCounterValue(counter, win32pdh.PDH_FMT_DOUBLE)[1]
                except Exception:
                    pass                        # an engine it has stopped using
            self.gpu.append(total)

    def __exit__(self, *_):
        seconds = time.perf_counter() - self.start
        used = 100 * (sum(me.cpu_times()[:2]) - self.cpu) / seconds
        self.stop.set()
        self.thread.join()
        gpu = self.gpu[1:]                      # a rate needs two readings
        self.result = {"cpu_one_core": round(used, 1), "cpu_whole_machine": round(used / psutil.cpu_count(), 2),
                       "gpu_percent": round(sum(gpu) / len(gpu), 1) if gpu else None,
                       "rss_mb": round(me.memory_info().rss / 1e6)}


def follow(backend, place, samples, out):
    """Capture until `samples` new frames have come."""
    session = capture.open_capture(backend, place)
    try:
        session.acquire(500)
        parts, numbers, ages, returned = {}, [], [], 0
        started = time.perf_counter()
        while len(numbers) < samples and time.perf_counter() - started < 95:
            began = time.perf_counter()
            news = session.acquire(200)
            if news is None:
                continue
            returned += 1
            number = anim_app.read_number(pixel_of(session, anim_app.CELL))
            if numbers and number == numbers[-1]:
                continue                        # something else on the screen changed: not a new frame of the window
            numbers.append(number)
            for key in ("wait_ms", "gpu_ms", "grab_ms", "transfer_ms", "compare_ms", "store_ms", "total_ms"):
                parts.setdefault(key, []).append(news[key])
            parts.setdefault("processing_ms", []).append(news["total_ms"] - news["wait_ms"])
            ages.append((news["acquired_ns"] - news["presented_ns"]) / 1e6)
        seconds = time.perf_counter() - started
        steps = [(b - a) & 0xFFFF for a, b in zip(numbers, numbers[1:])]
        out.update({"new_frames": len(numbers), "fps": round(len(numbers) / seconds, 1), "returned": returned,
                    "missed": sum(s - 1 for s in steps if 0 < s <= 1000), "backwards": sum(s > 1000 for s in steps),
                    "ms": {k: row(v) for k, v in parts.items()}, "age_ms": row(ages)})
    finally:
        session.close()


def animated(samples, backends=capture.BACKENDS):
    out, places = {}, [m["place"] for m in capture.monitors()]
    for backend in backends:
        for name, on in [("primary", places[:1]), ("second", places[1:2]), ("both", places[:2])]:
            if not on or name == "both" and len(on) < 2:
                continue
            apps, found = [window(p) for p in on], [{} for _ in on]
            time.sleep(0.5)
            with Load() as load:
                threads = [threading.Thread(target=follow, args=(backend, p, samples, f)) for p, f in zip(on, found)]
                [t.start() for t in threads]
                [t.join() for t in threads]
            own = [round(close(*a), 1) for a in apps]
            out[f"{backend}/{name}"] = {"monitors": found, "window_fps": own, **load.result}
            for f in found:
                print(backend, name, "fps", f.get("fps"), "of", own, "missed", f.get("missed"), "processing",
                      f.get("ms", {}).get("processing_ms"), load.result, flush=True)
    return out


def change(samples):
    width, height = capture.open_capture("gdi").size
    frame = capture.grab()
    pictures = {"same": frame.copy(), "small": frame.copy(), "whole": frame.point(lambda v: 255 - v)}
    ImageDraw.Draw(pictures["small"]).rectangle((900, 500, 940, 520), fill=(255, 0, 255))
    capture._primary.close()                    # Windows lets a program duplicate a monitor once
    raw, out, module = frame.tobytes("raw", "BGRX"), {}, capture.native()
    for name, other in pictures.items():
        other_raw = other.tobytes("raw", "BGRX")
        for way, work in (("pil", lambda: changed_box(frame, other)),
                          ("native", lambda: module.changed_rects(raw, other_raw, width, height))):
            times = []
            for _ in range(samples + 1):
                start = time.perf_counter()
                found = work()
                times.append((time.perf_counter() - start) * 1000)
            assert bool(found) == (name != "same")
            out[f"{way}/{name}"] = row(times)
            print("change", way, name, out[f"{way}/{name}"], flush=True)
    place = capture.primary_place()
    for backend in ("dxgi", "wgc"):             # Windows' word: take the change in, read no pixel
        app, hwnd = window(place)
        session = capture.open_capture(backend, place)
        try:
            session.acquire(500, read=False)
            times, areas = [], []
            while len(times) <= samples:
                news = session.acquire(200, read=False)
                if news:
                    times.append(news["gpu_ms"])
                    areas.append(sum((r - l) * (b - t) for l, t, r, b in news["rects"]) / (width * height) * 100)
            out[f"{backend}/metadata"] = {**row(times), "changed_percent_of_screen": round(percentile(areas, 0.5), 2)}
            print("change", backend, out[f"{backend}/metadata"], flush=True)
        finally:
            session.close()
            close(app, hwnd)
    return out


def transfer(samples):
    out = {}
    for backend in ("dxgi", "wgc"):
        session = capture.open_capture(backend)
        session.acquire(500)
        out[f"{backend}/whole_1080p"] = row([session.transfer_all() for _ in range(samples + 1)])
        print("transfer", backend, out[f"{backend}/whole_1080p"], flush=True)
        session.close()

    def timed(name, work, times):
        values = []
        for _ in range(times + 1):
            start = time.perf_counter()
            work()
            values.append((time.perf_counter() - start) * 1000)
        out[name] = row(values)
        print(name, out[name], flush=True)

    capture.grab()
    timed("grab/rgb_picture", capture.grab, samples)
    print("grab came from", capture.last_backend())
    picture = capture.grab()
    timed("encode/jpeg_q85", lambda: picture.save(io.BytesIO(), format="JPEG", quality=85), samples)
    timed("encode/png", lambda: picture.save(io.BytesIO(), format="PNG", compress_level=1), min(samples, 300))
    return out


def observe(samples, backends=capture.BACKENDS):
    out, place = {}, capture.primary_place()
    for backend in backends:
        app, hwnd = window(place, "--still")
        session = capture.open_capture(backend, place)
        try:
            session.acquire(500)
            pressed = anim_app.read_pressed(pixel_of(session, anim_app.CELL * 3))
            times, lost, began = [], 0, time.perf_counter()
            while len(times) <= samples and time.perf_counter() - began < 85:
                time.sleep(0.0031 * (len(times) % 5))       # not in step with the screen's refresh
                start = time.perf_counter()
                win32gui.PostMessage(hwnd, 0x0201, 1, 0)
                while time.perf_counter() - start < 1.0:
                    if session.acquire(100) and anim_app.read_pressed(pixel_of(session, anim_app.CELL * 3)) != pressed:
                        pressed = not pressed
                        times.append((time.perf_counter() - start) * 1000)
                        break
                else:
                    lost += 1
            out[backend] = {**row(times), "lost": lost}
            print("observe", backend, out[backend], flush=True)
        finally:
            session.close()
            close(app, hwnd)
    return out


def dispatch(samples):
    from AutoCua.windows.engine import input as native

    out = {}
    for name, work in (("mouse_event", lambda: native._send([native._mouse(native._MOVE)])),
                       ("move_in_place", lambda: native.move(*native.position())),
                       ("key_unassigned", lambda: native.press(0xE8))):
        times = []
        for _ in range(samples + 1):
            start = time.perf_counter()
            work()
            times.append((time.perf_counter() - start) * 1000)
        out[name] = row(times)
        print("dispatch", name, out[name], flush=True)
    return out


def agent(samples):
    import bench

    from AutoCua.agent_screen.windows import service

    if service._windows_there(apps=True):
        raise SystemExit("another Agent screen has apps open")
    screen, out = service.agent_screen(), {}
    try:
        screen.launch(f'"{sys.executable}" "{Path(__file__).with_name("click_app.py")}"')
        time.sleep(1.5)
        for name, work in (("native_capture", service._desktop.shot), ("rgb_picture", screen.shot)):
            times = []
            for _ in range(samples + 1):
                start = time.perf_counter()
                work()
                times.append((time.perf_counter() - start) * 1000)
            out[name] = row(times)
            print("agent", name, out[name], flush=True)
        bench.SLOW = samples
        bench.run.__defaults__ = (samples,)
        bench.on_second_desktop(service, lambda: bench.clicks(service, screen))
        out["click_to_visible"] = row(bench.recorder.samples["agent_screen/click_to_visible"])
    finally:
        service.stop()
    return out


def watching(_):
    from AutoCua.windows.engine import runtime

    out, place = {}, capture.primary_place()
    for name in ("as_it_is", "small_animation"):
        app = window(place) if name == "small_animation" else None
        try:
            with runtime.Runtime(place) as watch:
                watch.add_worker("ocr", runtime.ocr)
                time.sleep(2)
                before = watch.stats["changes"], watch.workers()["ocr"]["runs"]
                with Load() as load:
                    time.sleep(18)
                out[name] = {**load.result, "changes_per_s": round((watch.stats["changes"] - before[0]) / 18, 1),
                             "ocr_runs": watch.workers()["ocr"]["runs"] - before[1]}
        finally:
            if app:
                close(*app)
        print("watching", name, out[name], flush=True)
    return out


def screenshot(samples, url, root):
    import asyncio

    import httpx2
    from dotenv import dotenv_values
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    async def go():
        token = dotenv_values(Path(root) / ".env")["AUTOCUA_MCP_TOKEN"]
        async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=30) as client:
            async with streamable_http_client(url, http_client=client) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    times = []
                    for _ in range(samples + 1):
                        start = time.perf_counter()
                        assert not (await session.call_tool("desktop_screenshot", {})).is_error
                        times.append((time.perf_counter() - start) * 1000)
                    return row(times)

    found = {url.split(":")[-1].split("/")[0]: asyncio.run(go())}
    print("screenshot", found, flush=True)
    return found


if __name__ == "__main__":
    parts = {f.__name__: f for f in (animated, change, transfer, observe, dispatch, agent, watching, screenshot)}
    parser = argparse.ArgumentParser()
    parser.add_argument("part", choices=parts)
    parser.add_argument("--out", required=True)
    parser.add_argument("--samples", type=int, default=1000)
    parser.add_argument("--backend", choices=capture.BACKENDS, help="animated, observe: this one only")
    parser.add_argument("--url", default="http://127.0.0.1:8765/mcp")
    parser.add_argument("--mcp-root", default=str(Path(__file__).resolve().parents[3]))
    given = parser.parse_args()
    more = (given.url, given.mcp_root) if given.part == "screenshot" else ((given.backend,),) if given.backend else ()
    result = parts[given.part](given.samples, *more)
    path = Path(given.out)
    report = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    report.setdefault(given.part, {}).update(result)
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
