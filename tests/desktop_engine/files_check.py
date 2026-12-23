"""The index on the real drives: does it have what is there, does it see changes at once, and how fast is it?
It changes only a folder of its own.

    files_check.py INDEX_FOLDER WORK_FOLDER [DRIVE ...]"""
import json
import os
import shutil
import sys
import time

from AutoCua.agent_native.windows.files import FileIndex

store, work, drives = sys.argv[1], sys.argv[2], sys.argv[3:] or None
bad = 0


def say(name, good, why=""):
    global bad
    bad += not good
    print("PASS" if good else "FAIL", name, why, flush=True)


began = time.perf_counter()
index = FileIndex(store, drives)
while not all(d["ready"] and not d["walking"] for d in index.status()) and time.perf_counter() - began < 50:
    time.sleep(0.2)
print("ready after", round(time.perf_counter() - began, 1), "s", json.dumps(index.status()))
if not all(d["ready"] for d in index.status()):
    sys.exit("not ready yet")
print("notes at the first search:", index.search("warm")["notes"])


def total(query, **more):
    return index.search(query, None, **more)["total"]


root = os.path.join(work, "files_check_%d" % os.getpid())
os.makedirs(root)
try:
    tag = "zq%dqz" % os.getpid()
    at = lambda name: os.path.join(root, name)
    open(at(tag + " a.txt"), "w").close()
    say("a new file", total(tag) == 1)
    os.rename(at(tag + " a.txt"), at(tag + " b.txt"))
    say("a new name", [os.path.basename(r["path"]) for r in index.search(tag)["results"]] == [tag + " b.txt"])
    with open(at(tag + " b.txt"), "w") as f:
        f.write("x" * 5000)
    say("a new size", index.search(tag)["results"][0]["size"] == 5000)
    os.makedirs(at("one/two/three"))
    for n in range(500):
        open(at(f"one/two/three/{tag} {n}"), "w").close()
    say("a new tree", total(tag) == 501, total(tag))
    os.makedirs(at("other"))
    os.rename(at("one/two"), at("other/moved"))
    paths = [r["path"] for r in index.search(tag, limit=1000)["results"]]
    say("a moved tree", len(paths) == 501 and sum("\\other\\moved\\three\\" in p for p in paths) == 500, len(paths))
    os.rename(at("other"), at("one/x"))
    os.makedirs(at("other/moved"))
    paths = [r["path"] for r in index.search(tag, limit=1000)["results"]]
    say("a folder in its old place", sum("\\one\\x\\moved\\three\\" in p for p in paths) == 500 and len(paths) == 501, len(paths))
    shutil.rmtree(at("one"))
    say("a deleted tree", total(tag) == 1, total(tag))
finally:
    shutil.rmtree(root)
say("all gone", total(tag) == 0, total(tag))

for folder in [p for p in (r"E:\apps\autocua\AutoCua", r"C:\Program Files", r"F:\temp") if os.path.isdir(p)]:
    if drives and folder[:2] not in drives:
        continue
    real, errors = set(), []
    for base, inside, files in os.walk(folder, onerror=errors.append):
        real.update(os.path.join(base, f) for f in files)
        inside[:] = [d for d in inside if not os.path.isjunction(os.path.join(base, d)) and not os.path.islink(os.path.join(base, d))]
    got = {r["path"] for r in index.search("", folder, kind="file", limit=10**7)["results"]}
    off = sorted(real ^ got)
    say(f"{folder}: the same files as os.walk ({len(real)})", len(off) <= len(real) // 5000, f"{len(off)} differ {off[:3]}" if off else "")

for query, more in [("report", {}), ("e", {}), ("*.psd", {}), ("zzqqxxyy", {}), ("invoice 2024", {}), ("windows\\**\\*.dll", {}),
                    ("", {"sort": "largest", "kind": "file"}), ("", {"sort": "newest", "kind": "file"}), ("", {"names": ["*.mp4", "*.mkv"]}),
                    ("^img_\\d+", {"regex_query": True})]:
    times = []
    for _ in range(7):
        began = time.perf_counter()
        n = total(query, **more)
        times.append((time.perf_counter() - began) * 1000)
    print(f"{query!r:24} {json.dumps(more):44} {n:>9} hits  median {sorted(times)[3]:7.1f} ms  worst {max(times):7.1f} ms")
sys.exit(bad > 0)
