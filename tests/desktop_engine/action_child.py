"""Real clicks and keys in disposable windows, and what is said of them. `action_child.py outcomes|safety|programs|web`

One JSON object a line: {"case", "good", "said"}. Every press that reached the window is in its own log, so a press done
twice is seen, and so is one that was called done before it was. It uses the real mouse and keyboard, not the clipboard."""
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import time

import action_kit as kit

from AutoCua.windows.controller import service as controller  # noqa: E402


def no_paste():
    raise controller._ClipboardUnavailable("not used in this test")


controller._own_clipboard = no_paste


def say(case, good, said=None):
    print(json.dumps({"case": case, "good": bool(good), "said": said}, default=str), flush=True)


def acted(app, hands, do, done=None):
    """Run `do()`: (its result, ms it took, ms from its return back to the moment the effect was there: negative when it
    returned too early; None when nothing was done)."""
    began = time.perf_counter_ns()
    result = do()
    ended = time.perf_counter_ns()
    late = None
    if done:
        try:
            late = round((ended - app.wait("done", done, began, 4)["ns"]) / 1e6, 1)
        except TimeoutError:
            pass
    return result, round((ended - began) / 1e6), late


def outcomes(app, hands):
    s = hands.service
    for name, done, want in (("Apply", "Apply", "verified"), ("Slow save", "Slow save", "verified"),
                             ("Very slow", "Very slow", "verified"), ("Freeze", "Freeze", "verified"),
                             ("Nothing", None, "unverified"), ("Play", "Play", "verified"), ("Agree", "Agree", "verified"),
                             ("Agree", "Agree", "verified"), ("Large", "Large", "verified"), ("Colour", "Colour", "verified")):
        index = hands.look().find(name)
        before = app.count("press", name)
        result, ms, late = acted(app, hands, lambda: s.click(index), done)
        time.sleep(0.1)
        good = result.get("verification") == want and app.count("press", name) == before + 1 and (done is None or late > 0)
        say(f"click {name}", good, [ms, late, result.get("observed"), hands.outcome.times])
    result, ms, _ = acted(app, hands, lambda: hands.keys.send("esc"))
    say("esc closes the list", result["verification"] == "verified", [ms, result])
    index = hands.look().find("Row 3")
    result, ms, late = acted(app, hands, lambda: s.right_click(index), "context")
    say("right click opens a menu", result["verification"] == "verified" and late > 0, [ms, late, result])
    hands.keys.send("esc")
    index = hands.look().find("Apply")
    result, ms, _ = acted(app, hands, lambda: s.right_click(index))
    say("right click with no menu", result["verification"] == "unverified", [ms, result])
    index = hands.look().find("File")
    result, ms, late = acted(app, hands, lambda: s.click(index), "File")
    say("a menu opens", result["verification"] == "verified" and late > 0, [ms, late, result])
    index = hands.look().find("Export")
    result, ms, late = acted(app, hands, lambda: s.click(index), "Export")
    say("a menu's item is done", result["verification"] == "verified" and late > 0, [ms, late, result])
    index = hands.look().find("Row 2")
    result, ms, late = acted(app, hands, lambda: s.scroll(index, "down"), "scroll")
    say("scroll down", result["verification"] == "verified" and late > 0, [ms, late, result])
    index = hands.look().find("Apply")
    result, ms, _ = acted(app, hands, lambda: s.scroll(index, "down"))
    say("scroll where nothing scrolls", result["verification"] == "unverified", [ms, result])
    index = hands.look().find("Name field", "Edit")
    result, ms, _ = acted(app, hands, lambda: s.click(index))
    say("a field gets the cursor", result["verification"] == "verified", [ms, result])
    result, ms, _ = acted(app, hands, lambda: s.typewrite("hello"))
    say("typed text is there", result["verification"] == "verified" and app.events()[-2]["name"] == "hello", [ms, result])
    result, ms, _ = acted(app, hands, lambda: s.input(index, "Ada"))
    texts = [e["name"] for e in app.events() if e["event"] == "text"]
    say("input fills the field", result["verification"] == "verified" and texts[-1] == "Ada", [ms, result, texts[-3:]])
    result, ms, _ = acted(app, hands, lambda: hands.keys.send("ctrl+a"))
    say("ctrl+a selects", result["verification"] == "verified", [ms, result])
    result, ms, _ = acted(app, hands, lambda: hands.keys.send("tab"))
    say("tab moves on", result["verification"] == "verified", [ms, result])
    result, ms, _ = acted(app, hands, lambda: hands.keys.send("f9"))
    say("a shortcut nobody knows is not called done", result["verification"] == "unverified", [ms, result])
    track = kit.scanned(hands.look().scanner, "IncreaseLarge")[1]["rect"]
    y = (track.top + track.bottom) // 2
    result, ms, _ = acted(app, hands, lambda: s.drag(track.left - 6, y, track.left + 150, y))
    say("a slider is dragged", result["verification"] == "verified" and app.count("press", "x") == 0, [ms, result])


def safety(app, hands):
    s = hands.service

    def presses():
        return [e["name"] for e in app.events() if e["event"] == "press"]

    index, ready = hands.look().find("Apply"), hands.find("Ready")
    app.tell("move 420 40")
    result = s.click(index)
    say("a moved window: the element is pressed where it is now", presses() == ["Apply"] and result["verification"] == "verified", result)
    result = s.click(ready) if hands.service.elements_mapping[ready]["element"] is None else {"status": "error", "message": "not by OCR"}
    say("a moved window: text at stale coordinates is refused", result["status"] == "error" and presses() == ["Apply"], result)

    index = hands.look().find("Send")
    app.tell("rename Send|Delete all")
    result = s.click(index)
    say("a changed label is refused", result["status"] == "error" and presses() == ["Apply"], result)
    index = hands.look().find("Delete all")
    app.tell("disable Delete all")
    result = s.click(index)
    say("a control greyed out since is refused", result["status"] == "error" and presses() == ["Apply"], result)
    try:
        offered = hands.look().find("Delete all", "Button")
    except LookupError:
        offered = None
    say("nor is it offered by the next scan", offered is None, offered)
    app.tell("rename Details|Particulars")
    index = hands.look().find("Particulars")
    app.tell("remove Particulars")
    result = s.click(index)
    say("an element that went is refused", result["status"] == "error" and presses() == ["Apply"], result)

    index = hands.look().find("Apply")
    app.tell("modal Session expired")
    app.wait("done", "Session expired")
    result = s.click(index)
    say("a dialog that came up holds the click back", result["status"] == "error" and presses() == ["Apply"], result)
    result = s.click(hands.look().find("Close it"))
    say("the dialog is closed", result["verification"] == "verified", result)

    batch = [{"type": "left_click", "id": hands.look().find("Trap")}, {"type": "left_click", "id": hands.find("Apply")}]
    result = hands.view.route_action(batch)
    said = result["results"]
    say("an unexpected dialog ends the turn", said[0]["verification"] == "unverified" and said[0]["dialog"] == "Not allowed"
        and said[1]["status"] == "skipped" and presses().count("Apply") == 1, result)
    s.click(hands.look().find("Close it"))
    result = s.click(hands.look().find("Save file"))
    say("an error where a file was to be saved is not called done", result["verification"] == "unverified"
        and result["dialog"] == "Disk error", result)
    s.click(hands.look().find("Close it"))

    before = presses().count("Nothing")
    index = hands.look().find("Nothing")
    result = s.click(index)
    time.sleep(1.2)
    say("an unverified press is not done again", result["verification"] == "unverified" and presses().count("Nothing") == before + 1, result)
    say("nor is it asked for blindly", "before doing it again" in result["message"], result["message"])

    stop = hands.service.stop_event
    index = hands.look().find("Very slow")
    threading.Timer(0.6, stop.set).start()
    began = time.perf_counter()
    result = s.click(index)
    say("Stop ends the watching", time.perf_counter() - began < 1.2 and result["verification"] == "unverified", result)
    stop.clear()
    time.sleep(2.2)

    os.environ["AUTOCUA_OBSERVE"] = "fixed"
    index = hands.look().find("Apply")
    began = time.perf_counter()
    result = hands.view.route_action([{"type": "left_click", "id": index}])
    say("AUTOCUA_OBSERVE=fixed waits as before", "verification" not in result and time.perf_counter() - began >= 1.0
        and hands.view.next_scan_wait is None, result)
    del os.environ["AUTOCUA_OBSERVE"]
    say("steps with nothing on the screen do not wait", hands.view.route_action([{"type": "wait", "value": "0.1"}])
        and hands.view.next_scan_wait == 0.0)


def programs(app, hands):
    folder = tempfile.mkdtemp(prefix="autocua-launch-")
    log, commands = os.path.join(folder, "log"), os.path.join(folder, "commands")
    open(commands, "w").close()
    hands.look()
    began = time.perf_counter_ns()
    result = hands.view.route_action([{"type": "shell", "value": f"Start-Process '{kit.build()}' -ArgumentList '{log}','{commands}'"}])
    ended = time.perf_counter_ns()
    events = [json.loads(line) for line in open(log, encoding="utf-8")] if os.path.exists(log) else []
    ready = next((e["ns"] for e in events if e["event"] == "ready"), None)
    with open(commands, "a") as f:
        f.write("close\n")
    say("a started program is waited for", result.get("verification") == "verified" and ready and ready <= ended,
        [round((ended - began) / 1e6), ready and round((ready - began) / 1e6), result])
    time.sleep(0.5)
    began = time.perf_counter()
    result = hands.view.route_action([{"type": "shell", "value": "echo hello"}])
    say("a command that shows nothing is not waited for", "verification" not in result and hands.view.next_scan_wait == 0.0, result)
    index = hands.look().find("Details")
    result = hands.service.click(index)
    say("a window named as its button is what it was for", result["verification"] == "verified", result)
    result = hands.keys.send("alt+f4")
    say("alt+f4 closes it", result["verification"] == "verified", result)


PAGE = """<!doctype html><title>autocua web%s</title><style>body{font:16px Segoe UI}div{height:2000px}</style>
<button onclick="s.textContent='Applied '+performance.now()">Apply</button> <button>Nothing</button>
<button onclick="setTimeout(()=>s.textContent='Loaded later',400)">Later</button>
<label><input type=checkbox> Agree</label> <input aria-label=Field> <a href=/slow>Go on</a> <p id=s>Ready</p><div>Long</div>"""


def web(_, hands):
    asked = []

    class Pages(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/slow":
                time.sleep(1.5)
            asked.append((self.path, time.perf_counter()))
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write((PAGE % (" two" if self.path == "/slow" else "")).encode())

        def log_message(self, *_):
            pass

    kit.wait_for_quiet()
    import win32con
    import win32gui

    profile = tempfile.mkdtemp(prefix="autocua-web-")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Pages)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    subprocess.Popen([r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", f"http://127.0.0.1:{server.server_port}/",
                             "--user-data-dir=" + profile, "--no-first-run", "--disable-sync",
                             "--no-default-browser-check", "--disable-extensions", "--window-size=1100,700", "--window-position=200,120",
                             "--disable-features=msEdgeWelcomePage"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        hwnd, end = 0, time.monotonic() + 20
        while not hwnd and time.monotonic() < end:
            found = []
            win32gui.EnumWindows(lambda h, _: found.append(h) if win32gui.GetWindowText(h).startswith("autocua web") else None, None)
            hwnd = found[0] if found else 0
            time.sleep(0.1)
        win32gui.SetWindowPos(hwnd, win32con.HWND_TOPMOST, 0, 0, 0, 0, 3)
        for _ in range(30):
            try:
                hands.look().find("Apply")
                break
            except LookupError:
                time.sleep(0.3)
        time.sleep(3)               # what the page did as it came up is no background
        s = hands.service
        for name, want in (("Apply", "verified"), ("Later", "verified"), ("Nothing", "unverified"), ("Agree", "verified"),
                           ("Field", "verified")):
            result, ms, _ = acted(None, hands, lambda i=hands.look().find(name): s.click(i))
            say(f"web: click {name}", result.get("verification") == want, [ms, result.get("observed"), hands.outcome.times])
        result, ms, _ = acted(None, hands, lambda: s.typewrite("hello"))
        say("web: typed text", result["verification"] == "verified", [ms, result])
        result, ms, _ = acted(None, hands, lambda i=hands.look().find("Long"): s.scroll(i, "down"))
        say("web: scroll", result["verification"] == "verified", [ms, result])
        hands.keys.send("ctrl+home")
        result, ms, _ = acted(None, hands, lambda i=hands.look().find("Go on"): s.click(i))
        arrived = [at for path, at in asked if path == "/slow"]
        say("web: a slow page is waited for", result["verification"] == "verified" and arrived and "two" in win32gui.GetWindowText(hwnd),
            [ms, result, hands.outcome.times])
    except LookupError:
        say("web: windows", False, [win32gui.GetWindowText(win32gui.GetForegroundWindow()), win32gui.IsWindow(hwnd), win32gui.IsWindowVisible(hwnd), win32gui.GetWindowText(hwnd), hands.scanner.top_layer_info and {k: v for k, v in hands.scanner.top_layer_info.items() if k != "element"}])
        raise
    finally:
        kit.end_profile(profile)


def finish(app, hands):
    """`finish` ends a turn only on what was seen."""
    def turn(*calls):
        hands.look()
        items = [{"type": "left_click", "id": hands.find(c), "clicks": 1} if isinstance(c, str) else {"type": "finish", "value": "all done", **c}
                 for c in calls]
        return hands.view.route_action(items)

    def ended(result):
        return result.get("action") == "done"

    result = turn("Apply", "Slow save", {"expect_text": "Saved"})
    say("finish: the text came", ended(result) and result["summary"] == "all done" and len(result["results"]) == 3, result)
    result = turn("Slow save", {"expect_text": "Saved"})
    say("finish: the text was there before", not ended(result), result)
    result = turn("Apply", {"expect_text": "Published"})
    say("finish: another text came", not ended(result) and result["results"][0]["verification"] == "unverified", result)
    result = turn("Nothing", "Apply", {"expect_text": "Applied"})
    say("finish: an action before it was not verified", not ended(result), result)
    result = turn("Save file", {"expect_text": "Saved"})
    say("finish: a dialog came instead", not ended(result), result)
    hands.look()
    hands.service.click(hands.find("Close it"))
    result = turn({"expect_text": "Applied"})
    say("finish: no action", not ended(result), result)
    result = turn("Slow save", {"expect_text": ""})
    say("finish: no text", not ended(result), result)
    hands.view._browser_tasks.append({"id": 5})
    result = turn("Send", {"expect_text": "Sent"})
    hands.view._browser_tasks.clear()
    say("finish: a sub-agent runs", not ended(result), result)
    say("finish: nothing left behind", hands.service.expected == {})


def then(app, hands):
    """The calls that go on across a change of the screen: what is pressed is counted by the window itself."""
    hands.view.scanner = hands.scanner

    def turn(*calls):
        """What was pressed, in order, and the result. "=name" is a then_click, "name" a click by its [id] in the scan before."""
        hands.look()
        items = [c if isinstance(c, dict) else {"type": "then_click", "name": c[1:]} if c[0] == "=" else
                 {"type": "left_click", "id": hands.find(c), "clicks": 1} for c in calls]
        began = time.perf_counter_ns()
        result = hands.view.route_action(items)
        time.sleep(0.1)
        return [e["name"] for e in app.events() if e["event"] == "press" and e["ns"] > began], result

    pressed, result = turn("Details", "=Close it", "=Apply", {"type": "finish", "expect_text": "Applied", "value": "all done"})
    say("then: three screens and finish", pressed == ["Details", "Close it", "Apply"] and result["action"] == "done", result)
    pressed, result = turn("Details", "=Close it", {"type": "then_input", "name": "Name field", "text": "Ada"})
    texts = [e["name"] for e in app.events() if e["event"] == "text"]
    say("then: input", pressed == ["Details", "Close it"] and texts[-1:] == ["Ada"], [texts, result])
    pressed, result = turn("Save file", "=Close it", "=Apply")
    say("then: a dialog nobody asked for ends it", pressed == ["Save file"], result)
    pressed, result = turn("Close it", "=Send")
    say("then: Send is not pressed unseen", pressed == ["Close it"], result)
    pressed, result = turn("Nothing", "=Apply")
    say("then: not after an unverified action", pressed == ["Nothing"], result)
    pressed, result = turn("=Apply")
    say("then: not as the first call", pressed == [], result)
    pressed, result = turn("Details", "=Apply", "=Close it")
    say("then: no such element, and nothing after it", pressed == ["Details"], result)
    index = hands.look().find("Close it")
    pressed, result = turn("Close it", "=Play", {"type": "left_click", "id": index, "clicks": 1})
    say("then: an old id is refused", pressed == ["Close it", "Play"], result)
    app.tell("rename Freeze|Apply")
    pressed, result = turn("Slow save", "=Apply")
    say("then: two of that name", pressed == ["Slow save"], result)


if __name__ == "__main__":
    part = {"outcomes": outcomes, "safety": safety, "programs": programs, "web": web, "finish": finish, "then": then}[sys.argv[1]]
    hands = kit.Hands(threading.Event())
    kit.keys_only_for("autocua_action_app", "msedge")
    if part is web:
        try:
            web(None, hands)
        except LookupError as e:
            from AutoCua.windows.engine.capture import grab
            if os.environ.get("AUTOCUA_TEST_SHOT"):
                grab().save(os.environ["AUTOCUA_TEST_SHOT"])
            say("web: the page is there", False, str(e))
    else:
        with kit.App() as app:
            hands.look()
            time.sleep(1.0)             # what keeps moving is known by then, as after the model's thinking
            part(app, hands)
    sys.stdout.flush()
    os._exit(0)
