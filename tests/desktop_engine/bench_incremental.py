"""Is a scan that reads only what changed the same as a full one, and how much faster? Read only: it looks at
whatever window is in front and sends no input. Prints and saves counts and times, no names.

    python tests/desktop_engine/bench_incremental.py [--seconds 45] [--out incremental.json]

Each round scans with a kept tree, then in full, then in full again. What the two full ones do not agree on moves by
itself and is not counted against the first.
"""
import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import conftest  # noqa: E402,F401

from AutoCua.windows.tree import element as tree  # noqa: E402


def rows(nodes, depth=0):
    for n in nodes:
        if n.get("source") != "ocr":
            yield depth, n["type"], n["name"], n.get("value"), n["visibility"], tuple(n["visible_rect"])
            for part in ("browser_top_layer", "browser_second_layer", "children"):
                yield from rows(n.get(part) or [], depth + 1)


def everything(scanner):
    disabled = Counter(("disabled", r.left, r.top, r.right, r.bottom) for r in scanner.disabled_button_rects)
    listed = Counter(("app",) + r for r in rows(scanner.element_tree))
    bar = [n for n in scanner.taskbar_tree]
    listed.update(("taskbar", n["type"], n["name"], n["rect"].left, n["rect"].top) for n in bar)
    return listed + disabled


def ocr(scanner):
    """The words that OCR alone adds to the tree, however it grouped them: not those in some element's name."""
    words, known = Counter(), {w for e in scanner.elements_mapping.values() if e["type"] != "OCR_TEXT"
                               for w in (e["name"] or "").split()}
    for entry in scanner.elements_mapping.values():
        if entry["type"] == "OCR_TEXT":
            words.update(w for w in entry["name"].split() if w not in known)
    return words


def scan(scanner):
    began = time.perf_counter()
    scanner.scan_elements()
    return (time.perf_counter() - began) * 1000


def middle(values):
    return round(sorted(values)[len(values) // 2], 1) if values else None


def compare(kept, pause=0.0):
    """One round: what the kept scan was, its time, a full scan's, and what differs."""
    ms = scan(kept)
    mine, my_text, last = everything(kept), ocr(kept), dict(kept.kept.last)
    numbers = [n for n in kept.elements_mapping]
    fulls = []
    for _ in range(2):
        full = tree.UIElementScanner(tree.ELEMENT_CONFIG)
        fulls.append((scan(full), everything(full), ocr(full)))
    steady = fulls[0][1] == fulls[1][1]
    difference = (mine - fulls[0][1]) + (fulls[0][1] - mine)
    text = (my_text - fulls[0][2]) + (fulls[0][2] - my_text)
    noise = (fulls[1][2] - fulls[0][2]) + (fulls[0][2] - fulls[1][2])
    assert numbers == [str(i + 1) for i in range(len(numbers))]
    time.sleep(pause)
    return {"kind": last["kind"], "why": last["why"], "ms": round(ms, 1), "full_ms": round(fulls[1][0], 1),
            "elements": sum(mine.values()), "steady": steady, "different": sum(difference.values()),
            "text_different": sum(text.values()), "text_moving": sum(noise.values()), "words": sum(my_text.values()),
            "read": last.get("elements_read"), "ocr_ms": last.get("ocr_ms"), "_": difference}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=float, default=45)
    parser.add_argument("--out")
    parser.add_argument("--show", action="store_true", help="print what differs, names included")
    arguments = parser.parse_args()
    kept, found, end = tree.UIElementScanner(tree.ELEMENT_CONFIG), [], time.monotonic() + arguments.seconds
    while time.monotonic() < end:
        found.append(compare(kept, 0.2))
        difference = found[-1].pop("_")
        if arguments.show and found[-1]["steady"]:
            print(found[-1], ascii(list(difference.items())[:4]) if difference else "")
    report = {"rounds": len(found)}
    for kind in ("full", "part", "same"):
        of = [f for f in found if f["kind"] == kind]
        steady = [f for f in of if f["steady"]]
        report[kind] = {"rounds": len(of), "p50_ms": middle([f["ms"] for f in of]), "max_ms": max([f["ms"] for f in of], default=None),
                        "full_p50_ms": middle([f["full_ms"] for f in of]), "compared": len(steady),
                        "different": sum(f["different"] > 0 for f in steady),
                        "text_words_different_p50": middle([f["text_different"] for f in of]),
                        "text_words_moving_p50": middle([f["text_moving"] for f in of])}
    report["why_full"] = Counter(f["why"] for f in found if f["kind"] == "full")
    print(json.dumps(report, indent=1))
    if arguments.out:
        Path(arguments.out).write_text(json.dumps(report, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
