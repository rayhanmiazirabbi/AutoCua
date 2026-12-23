# Windows desktop engine, phase 4: actions are watched to their outcome

Measured 2026-12-23 on an i5-13400F, Radeon RX 580, Windows 11 Pro build 26300, two 1920x1080 monitors at 60 Hz and 100%
scale, machine in normal use. Raw data: `actions_windows.json`. Not committed. Not installed into `.venv`: it was tested in
a copy, `E:\apps\autocua\test_env`, and the MCP server that is running was not touched.

## Results

The same 24 actions in the same disposable window, five rounds each way (120 actions each), in turns. ms, median / P95 / P99.
What really happened, and when, is from the window's own log.

| | Fixed waits | Watched |
|---|---|---|
| Whole action cycle, with the scan after it | 2349 / 2477 / 2487 | 521 / 1351 / 2934 |
| Input to the moment the next scan may start | 2121 / 2141 / 2277 | 229 / 1094 / 2686 |
| Input to first visual change | not measured | 45 / 81 / 147 |
| Input to verified outcome | never verified | 85 / 499 / 2288 |
| Settling | none | 90 / 296 / 427 |
| Partial scan after it | 240 / 324 / 349 | 252 / 364 / 387 |
| Went on before the effect was there | 5 of 105 (4.8%) | 0 of 105 |
| Said "verified" wrongly | says nothing | 0 of 120 |
| Timeout: effect came, but was not seen | says nothing | 0 of 120 |

- **It is not always faster.** A button that takes 2.2 s costs 2692 instead of 2390: the fixed waits went on 0.1 s too early
  there, all five times. That is the whole of the higher P99. A press with no result costs its full second.
- 10 of the 120 were rightly unverified: a button that does nothing, and a save that ends in "Disk error".
- 0 of 120 does not mean never: the true rate can still be up to about 2.5% (95%), and on programs unlike these, higher.

| Native agent | Fixed | Watched |
|---|---|---|
| Scripted model, 8 actions, 4 sessions each: total | 27.9 s | 18.6 s |
| The same without the model's time | 23.4 s | 14.1 s |
| Scans that came before the effect | 1 in each session | none |
| Real model (gemini-3.8-flash), one small form, 5 sessions each: total | 25.5 s | 21.1 s |
| The same without the model's time | 10.0 s | 5.6 s |
| Model call, median / P95 | 5619 / 6320 ms | 5586 / 6259 ms |
| Task success | 4 of 4, 5 of 5 | 4 of 4, 5 of 5 |

Success did not change; so few and so easy tasks could not show a difference. P95 and P99 of the sessions are in the JSON,
but of four or five they are only the slowest one.

| Rest | Input to next scan, median | Wrong of 48 |
|---|---|---|
| 30 ms | 211 | 0 |
| 50 ms (used) | 249 | 0 |
| 75 ms | 322 | 0 |
| 100 ms | 313 | 0 |

This window does not tell the four apart. 50 ms, three frames, was kept as a margin over the fastest.

`desktop_scan` in the MCP server, 20 calls each: 27 ms kept against 192 ms in full; the whole call 69 against 237 ms.

## What was built

| File | Does |
|---|---|
| `windows/engine/observe.py` | Notes how things are right before an action, then looks until its outcome is there and the screen near it is still. Says "verified" or "unverified" |
| `windows/engine/events.py` | Listens to what programs tell accessibility clients (pressed, ticked, renamed), one thread for the last 6 windows |
| `windows/engine/runtime.py` | A capture shared by whoever watches, with the changed rectangles of the last frames; it ends after 30 s without use |
| `windows/engine/target.py` | The check before a click also refuses what was greyed out since, is covered by another window, or is held back by a dialog |
| `windows/tree/incremental.py` | `look_at`: what the smallest known element around a changed box says now, without touching the kept tree |
| `computer/service.rs` | The agent's loop asks the controller how long to wait before the next scan, in place of its fixed second |
| `Win_CUA.rs` | Stopping the Agent screen spares programs with a window on the user's own desktop |
| `autocua_mcp/server.py` | `desktop_scan` keeps its scanner; `desktop_watch` scans with the same one; actions answer `verification` |

`AUTOCUA_OBSERVE=fixed` brings all the fixed waits back.

## The fixed waits, found before anything was changed

In sessions with a real model (25.5 s, `trace_agent.py`), 6.5 s were fixed waits, about 15.6 s the model and 3.5 s scans.

| Where | Seconds | What for | Now |
|---|---|---|---|
| `computer/service.rs`, after every step | 1.0 | the screen comes to rest before the next scan. Also after steps with nothing on the screen, and once more after a `wait` | 0 when every action was watched, or did nothing on the screen |
| `service.py`, each kind of click | 1.0 | the program takes the click and draws | watched |
| `_paste_text` | 0.8 or more | the program reads the clipboard before the user's goes back | until the field holds the text; as before when it cannot be read |
| `scroll` | 0.1 + 3 x 0.05 + 0.5 | pointer arrives, wheel paced, the program draws | 0.02 + 3 x 0.01, then watched |
| `typewrite` | 0.22 | the last keys are read | watched |
| `input` | 0.1 + 0.05 + 0.05 | focus, select, delete | until the field has the cursor, then is empty |
| `drag` | 0.1 before, 0.1 after | pointer arrives; the drop is taken | before: kept. After: watched |
| `switch_app` | 4 x 0.15, 0.5 | the window comes in front; it draws | asked every 5 ms; watched |
| pywinauto, after each click | 0.09 | the program takes the click | 0 while watched |
| `hotkey` | none, then the loop's 1.0 | | watched |
| Shell command | none, then the loop's 1.0 | a started program shows | its window is waited for, 15 s at most |
| Mouse on its way, before OCR clicks | 0.05 | hover | kept: it is part of the input |
| Between typed letters | 0.01 | the program reads each | kept |
| Kernel driver (`kernel_input.py`, `_interception_mouse_click`) | 0.005 to 0.22 | the driver's own pace | kept, and the loop's second with it for typing |
| UAC answers (`hotkey/service.py`) | 0.05 each, 1.2 at most | the secure desktop cannot be looked at | kept, with the loop's second |
| Snipping Tool (`screenshot.py`) | 0.2 to 1.0 | its own window opens step by step | kept |
| Browser scan (`element.py`) | 0.1; 0.25 a look | Chromium builds its tree; a page loads | kept |
| Agent screen: clicks 1.0, typing 0.22, keys 0.1 to 0.2 | | as above | kept, see Limits |
| Shell card, web card in the app | 2.0, 0.7 | its animation | kept: only with the app open |

## How an outcome is told

- **Truth is what the program says when asked:** ticked, selected, open, the text in the field, a window that is there.
- **Events and changed rectangles only say when and where to look.** A changed picture alone never verifies anything.

| Action | Verified by |
|---|---|
| Click on a box, radio button, list, tab | its own state changed |
| Click on a field | it has the cursor |
| Click on a button, link, menu item | it took the press, **and** something came of it: a new text in the window, its own name, a window named for it, the window closed or renamed |
| Double click | a window opened, the title changed, or a word is selected |
| Right click | a menu opened |
| `input`, `typewrite` | the field holds the text, and did not before |
| Shortcut | by what it is for (about 60 are known): Tab moves the cursor, Ctrl+C changes the clipboard, Alt+F4 closes. Others are unverified |
| Scroll | the scroll position moved and rests; without one, the picture there moved as a whole |
| Drag | the thing moved with the mouse, a value changed, or text is selected |
| `switch_app` | the window is in front |
| Start of a program | a window of that name, that answers |

- **Watched for 1 s.** While the program shows that it is at work (it does not answer, a progress bar, "Saving...", a loading
  page) up to 10 s, a started program 15 s. `wait_seconds` in the MCP server sets it.
- **Rest:** nothing near the element has changed for 50 ms, 0.4 s at most.
- **Left out:** what kept changing in the 3 s before (films, spinners, text cursors, clocks), and all outside the window.
- **A dialog nobody asked for** makes it unverified at once, and the rest of the turn is not run.
- **Unverified is said so**, with what was seen, and the model is told to look before doing it again. Nothing is repeated.
  Two old ways to do a thing twice are closed: a second click after a failed Invoke, and typing a text again from its start
  when the driver takes over in the middle.

## Agent screen: what stopping it ends

| Program | At stop |
|---|---|
| Started from the Agent screen, windows only there | ended, as before |
| It, or one it started, has a window on the user's desktop | left running and named; its windows on the Agent screen are asked to close |
| A Store app nobody started from here | never put among the programs that end; its window there is asked to close |
| The user's desktop cannot be looked at | nothing is ended |

If the app is ended by force, the same programs are spared, as seen at the last look (about once a second).

## Tests

- `pytest tests/desktop_engine`: 34 passed, 6 skipped (those 6 are run by AutoCua's own interpreter inside another test).
- Real clicks in disposable windows: outcomes 24, safety 15, programs 4, web (Edge) 8. Safety has a moved window, stale
  coordinates, a changed label, a control greyed out since, one that went, dialogs, Stop, and each press counted once.
- `ownership_child.py`: 9 of 9. `mcp_actions_check.py`: no failure. `mcp_check.py`: 39 of 39.
- The tests wait until nobody has touched the machine for 5 s, and stop before a key would go to another window.

```powershell
$env:AUTOCUA_NATIVE_PYD = "E:\apps\autocua\build_native\agent_native_phase4.pyd"
$env:AUTOCUA_PYTHON = "E:\apps\autocua\.venv\Scripts\python.exe"
$env:AUTOCUA_TEST_INPUT = "1"
python -m pytest tests/desktop_engine -q
```

## Limits

- **The Agent screen's own actions keep the fixed waits.** Its desktop cannot be captured by DXGI, and events do not cross
  desktops. Only `input` is read back there.
- **"Verified" means the action's own result, not the task's.** A press counts when something came of it in the window. A text
  that another part of the program changes within that second can be taken for it.
- **Programs with little accessibility** (games, canvases, some old toolkits) are mostly unverified, at 1 s an action.
- **In Edge, a button's result was missed once in about 20 tries** during the work. The cause was not found; two later looks
  were added, and it has not come back since. It errs to "unverified".
- **A slow result with no sign of work** (no bar, no text, no wait cursor) after more than 1 s is unverified. Pass
  `wait_seconds` or `expect_text` through the MCP server; the native agent's tools have no such field yet.
- **Shortcuts:** only those in the list are verified. Words for trouble and for work under way are English only.
- **Primary monitor only** for changed rectangles; elsewhere only what programs say counts.
- **Scans take about 1 s in the first 15 s of a native session**, with either way of waiting, and 0.3 s after. The likely
  cause is the purple cursor and glow being drawn then (`utils/agent_glow.py`), which holds the interpreter. Not changed.
- **Not tested:** Office, Store apps, Chrome, Firefox, UAC, scales other than 100%, a Store app that serves both desktops
  (a stand-in program was used), and an app ended by force while a program has windows on both.
