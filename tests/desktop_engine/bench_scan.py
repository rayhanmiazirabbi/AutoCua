"""Where the accessibility scan's time goes, stage by stage. Read only: sends no input, saves no names or pictures.

    python tests/desktop_engine/bench_scan.py [--times 10] [--out scan.json]
"""
import argparse
import json
import os
import sys
import threading
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import conftest  # noqa: E402,F401

os.environ["AUTOCUA_SCAN"] = "full"      # what a scan of everything costs; bench_incremental.py has the other

from AutoCua.windows.tree import element as tree  # noqa: E402
from AutoCua.windows.tree.ocr_detection import OCRScanner  # noqa: E402

STAGES = ("_scan_layer", "_scan_window_cached", "_scan_taskbar_parallel", "_scan_with_win32_parallel",
          "_scan_with_raw_uia_parallel", "_update_taskbar_visibility", "_dedupe_and_merge", "_filter_and_merge_ocr")
samples, runs, began = defaultdict(list), [], [0.0]


def timed(owner, name):
    inner = getattr(owner, name)

    def outer(*args, **kwargs):
        start = time.perf_counter()
        try:
            return inner(*args, **kwargs)
        finally:
            end = time.perf_counter()
            samples[name].append(((start - began[0]) * 1000, (end - start) * 1000))
    setattr(owner, name, outer)


def count(nodes):
    return sum(1 + count(n.get("children") or []) for n in nodes)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--times", type=int, default=10)
    parser.add_argument("--out")
    arguments = parser.parse_args()
    for name in STAGES:
        timed(tree.UIElementScanner, name)
    timed(tree, "get_topmost_layers")
    timed(OCRScanner, "scan")
    scanner = tree.UIElementScanner(tree.ELEMENT_CONFIG)
    for _ in range(arguments.times + 1):
        began[0] = time.perf_counter()
        scanner.scan_elements()
        runs.append({"ms": round((time.perf_counter() - began[0]) * 1000, 1),
                     "app": (scanner.top_layer_info or {}).get("class"),
                     "browser": scanner._is_browser, "second_layer": bool(scanner.second_layer_info),
                     "elements": count(scanner.element_tree), "taskbar": count(scanner.taskbar_tree),
                     "win32": count(scanner.win32_elements)})
        print(runs[-1], flush=True)
    middle = lambda values: round(sorted(values)[len(values) // 2], 1)  # noqa: E731
    report = {"total_p50_ms": middle([r["ms"] for r in runs[1:]]), "total_max_ms": max(r["ms"] for r in runs[1:]),
              "stages": {name: {"start_p50_ms": middle([s for s, _ in v]), "p50_ms": middle([d for _, d in v]),
                                "max_ms": round(max(d for _, d in v), 1), "calls": len(v)}
                         for name, v in samples.items()}, "runs": runs}
    for name, row in sorted(report["stages"].items(), key=lambda kv: -kv[1]["p50_ms"]):
        print(f"{name:32}", row)
    print("total", report["total_p50_ms"], report["total_max_ms"])
    if arguments.out:
        Path(arguments.out).write_text(json.dumps(report, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
