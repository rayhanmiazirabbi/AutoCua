# Windows desktop engine, phase 3: native capture, input and runtime

Measured 2026-12-22 on an i5-13400F, Radeon RX 580, Windows 11 Pro build 26300, two 1920x1080 monitors at 60 Hz and
100% scale, machine in normal use. Raw data: `phase3_windows.json`. Times are ms, median / P95 / P99 over 1,000
samples (300 for PNG). Not committed, and not installed into `.venv`.

## What was built

| File | Does |
|---|---|
| `windows/engine/capture.rs` | Persistent capture of one monitor by DXGI Desktop Duplication, Windows Graphics Capture (WGC) or GDI. Reused buffers, dirty and move rectangles, frame timestamps, vectorised comparison |
| `windows/engine/capture.py` | `grab()`: DXGI, then WGC, then GDI, then ImageGrab. Its session closes after 10 s without use. `AUTOCUA_CAPTURE` picks one |
| `windows/engine/input.py` | Mouse, wheel, drag, keys and text by SendInput |
| `windows/engine/runtime.py` | Capture, OCR, scan and actions on threads of their own; the newest picture only |
| `autocua_mcp/server.py` | Screenshot and mouse use the above. New, off until asked: `desktop_watch_start`, `desktop_watch_latest`, `desktop_watch_stop` |

Pictures from DXGI and WGC were equal to ImageGrab's, pixel for pixel, on the still primary monitor.

## Targets

| Target | Before | Now | |
|---|---|---|---|
| Dispatch < 5 ms | mouse 0.02, key 1.27 | mouse 0.03 / 0.04 / 0.10, key 1.49 / 2.67 / 3.28 | met for the call, see limits |
| Capture < 16 ms | 33.2 / 37.4 / 41.8 | RGB picture 5.96 / 7.03 / 7.77 | met |
| Change detection < 5 ms | 6.4 / 7.3 / 7.9 | DXGI 0.12 / 0.26 / 0.52, comparison 1.25 / 1.58 / 1.81 | met |
| MCP overhead < 10 ms | 2.4 / 3.4 / 3.9 | not changed | met |
| 30 FPS | 26, or 13.7 | 58.6 | met |
| Idle CPU < 2% | 0.22% of a core | 0.16% of a core | met |
| No interference | Agent screen 0 | Agent screen 0 | met there; the clipboard is shared, see Safety |

## Capture on animated content

The test window draws its frame number, and a frame counts only when the number read from the captured pixels is a
new one. FPS is out of the window's own rate. "Processing" is everything but waiting for Windows' next frame.

| Backend / monitor | New FPS | Wait | Processing | GPU to CPU | CPU, one core | GPU % | RSS MB |
|---|---|---|---|---|---|---|---|
| dxgi/primary | 58.6 of 60.0 | 16.11 / 16.73 / 32.53 | 0.45 / 0.98 / 1.57 | 0.27 / 0.80 / 1.39 | 3.8% | 1.2 | 52 |
| dxgi/second | 58.1 of 60.0 | 15.88 / 16.51 / 17.58 | 0.62 / 3.99 / 6.67 | 0.44 / 3.14 / 5.68 | 2.5% | 3.4 | 53 |
| dxgi/both #1 | 57.7 of 60.0 | 15.68 / 16.35 / 32.36 | 0.91 / 1.65 / 3.25 | 0.72 / 1.41 / 2.98 | 5.1% | 3.6 | 63 |
| dxgi/both #2 | 57.9 of 60.0 | 15.83 / 16.60 / 32.58 | 0.75 / 1.64 / 5.04 | 0.56 / 1.31 / 3.83 | 5.1% | 3.6 | 63 |
| wgc/primary | 59.5 of 60.0 | 15.84 / 16.44 / 16.83 | 0.74 / 1.40 / 2.90 | 0.32 / 0.83 / 1.95 | 4.7% | 2.5 | 60 |
| wgc/second | 59.6 of 60.0 | 15.95 / 16.58 / 16.91 | 0.62 / 1.70 / 2.62 | 0.24 / 0.71 / 1.33 | 2.4% | 1.8 | 61 |
| wgc/both #1 | 58.8 of 60.0 | 15.04 / 15.96 / 31.24 | 1.52 / 2.04 / 2.41 | 1.09 / 1.52 / 1.85 | 6.1% | 4.3 | 72 |
| wgc/both #2 | 58.8 of 60.0 | 15.86 / 16.80 / 32.14 | 0.67 / 1.16 / 1.46 | 0.39 / 0.88 / 1.14 | 6.1% | 4.3 | 72 |
| gdi/primary | 40.6 of 48.3 | 0.00 / 0.00 / 0.00 | 18.73 / 35.56 / 37.19 | n/a | 25.2% | not used | 52 |
| gdi/second | 36.9 of 45.7 | 0.00 / 0.00 / 32.34 | 30.14 / 35.70 / 36.85 | n/a | 21.4% | not used | 52 |
| gdi/both #1 | 29.7 of 30.5 | 0.00 / 0.00 / 0.00 | 33.17 / 37.20 / 43.59 | n/a | 35.9% | not used | 53 |
| gdi/both #2 | 29.6 of 30.4 | 0.00 / 0.00 / 0.00 | 33.17 / 37.04 / 43.05 | n/a | 35.9% | not used | 53 |

- GDI slows the captured program: the window itself fell from 60 to 30-48 FPS while GDI read the screen.
- Only changed rectangles are carried. A whole 1080p picture costs 1.11 / 1.22 / 1.31 (DXGI), 1.10 / 1.20 / 1.30 (WGC).
- More than 60 FPS cannot be shown on 60 Hz monitors.

## The rest

| Operation | ms |
|---|---|
| Comparison, unchanged picture: PIL / native | 6.16 / 7.11 / 7.99 // 1.25 / 1.58 / 1.81 |
| Comparison, all changed: PIL / native (it stops at a tile's first difference) | 6.03 / 6.76 / 7.25 // 0.09 / 0.10 / 0.13 |
| Change taken in without reading a pixel: DXGI / WGC | 0.12 / 0.26 / 0.52 // 0.29 / 0.36 / 0.46 |
| Encode JPEG q85 / PNG | 3.99 / 4.80 / 5.41 // 26.09 / 29.04 / 30.64 |
| Press posted to seen: DXGI / WGC / GDI | 23.06 / 33.37 / 34.05 // 24.76 / 36.84 / 37.95 // 27.01 / 37.08 / 56.77 |
| MCP `desktop_screenshot`: before / now | 48.53 / 67.83 / 74.59 // 19.62 / 40.78 / 44.61 |
| Agent screen: native capture / RGB picture | 16.66 / 17.79 / 29.47 // 17.30 / 34.37 / 37.28 |
| Agent screen: click posted to seen | 33.72 / 64.11 / 67.40 |

Watching with OCR on costs 13.9% of a core (0.87% of the machine), 122 MB, with about one OCR a second on a busy screen.
Press to seen is mostly the wait for the screen's refresh: faster capture gains little there.

## Compatibility

| | GDI | DXGI | WGC |
|---|---|---|---|
| Primary monitor | yes | yes | yes |
| Second monitor | yes | yes (its first frame can be black: it is waited out) | yes |
| Both at once | yes, 30 FPS | yes | yes |
| Changed rectangles from Windows | no, compared | yes, and moves | yes (needs Windows 11 24H2; compared before) |
| Agent screen, from its own desktop | screen: no (invalid handle). PrintWindow a window: yes | no: access denied | monitor: gives the USER's desktop. Window: refused (0x8007139F) |
| Two sessions of a monitor in one program | yes | no: the second is refused | not tested |
| Rotated monitor | not tested | refused, falls to WGC | not tested |
| Scale other than 100%, HDR, RDP, two graphics cards, Windows 10, ARM | not tested | not tested | not tested |

So the Agent screen keeps GDI (PrintWindow). It waits for one refresh, 16.7 ms. Reusing its buffers was tried and
gave the same pictures at the same speed, so it was taken out again.

## Input

Compared event by event with PyAutoGUI in a test window on both monitors: click, double, triple and right click, wheel,
Ctrl+A and text are the same. Two things PyAutoGUI got wrong are now right:

- Scroll left and right turned the vertical wheel.
- Shift with End (or another key of that block) lost its Shift.

Also new: characters no key makes are typed, and `typewrite` paces 10 ms a character (40 before). `hotkey` still uses
the `keyboard` library, and the kernel driver fallbacks are as they were.

## Safety

Tested in private window stations with disposable programs. The user's clipboard was not used.

| Way | Result |
|---|---|
| Job limits on the clipboard (nested jobs and child programs too) | reading and writing are refused, but a program can still EMPTY it: what the user copied is lost |
| A window station of its own | its clipboard is separate, but PrintWindow gives an empty picture of its windows: the agent would be blind |
| Put the user's clipboard back after | not reliable: some formats cannot be copied, and it races with the user |

**The clipboard cannot be protected reliably while the Agent screen is a desktop of the user's session.** No guard was
added. Complete isolation needs one of these (assessed from their documentation, not tested here):

- **Hyper-V virtual machine.** Hyper-V is on already. Full isolation, a Windows installation to keep, more memory.
- **Windows Sandbox**, with clipboard sharing off. Needs the feature turned on (administrator, restart). Forgets all.
- **A child session** (WTSEnableChildSessions). A session with its own clipboard for the same user, lighter than a machine.
  Same files and account, so it does not isolate those.

Ownership: `ownership.py` closes only what was launched by the session, and is tested. The Agent screen's stop does not
use it yet.

## Tests

- `pytest tests/desktop_engine`: 24 passed, with `AUTOCUA_NATIVE_PYD` and `AUTOCUA_TEST_INPUT=1`.
- `mcp_check.py`: 0 failures. Desktop, watch and Agent screen tools in disposable windows.
- `test_mcp.py` (the smoke test from before): 23 of 23, 37 tools listed.

Not run: `desktop_action` `input` and `screenshot_element` on the user's desktop (both use the clipboard),
`web_search`, a connected phone, a real agent run, UAC and the lock screen.

## Limits

- A real click on a window took 2-16 ms in single measurements, the same with PyAutoGUI. The dispatch figures are of
  events that do nothing. Why is not known; other programs' mouse hooks are a likely cause.
- The accessibility scan took about 1.2-1.4 s here. It now finds windows by handle: 259 ms median, 332 ms maximum
  over 50 scans of a Chromium window (`bench_scan.py`, `scan_windows.json`). Windows slow to answer stay slow
  (Illustrator 1.5-2 s, Notepad 0.6 s), and an open Start menu takes about 0.4 s.
- Scan, OCR and `desktop_screenshot` still cover the primary monitor only.
- With content that never rests, OCR runs about once a second.
- `windows` 0.62 (Microsoft, MIT or Apache-2.0) is a new dependency: THIRD_PARTY_LICENSES.txt is to be made again.

## Scans that read only what changed

`windows/tree/incremental.py`: a scanner keeps its tree, compares the screen with the last one, and reads again only the
elements around what changed. `AUTOCUA_SCAN=full` turns it off. `windows/engine/target.py` asks before each click or input
on the user's desktop whether the element is still what the scan said.

| | kept tree, ms | full scan, ms |
|---|---|---|
| Live Chromium window, small changes (53 scans, `bench_incremental.py`) | 63 median, 100 maximum | 211 median |
| Test page and WPF window, a box ticked or a button disabled | 35-58 | 160-390 |
| The same, elements pushed aside, inserted or scrolled | about a full scan, at worst some 50% more | 145-390 |

Elements equalled a full scan's in every comparison, 53 live and 27 test steps (`incremental_child.py`), each step twice.

- Text only OCR sees can differ by a few words from a full scan's: it is read in smaller pieces.
- A change that shows no pixel is seen by the next full read: after 60 s or 25 partial scans at the latest.
- Overlays, menus of their own window, and windows with elements only the Win32 scan finds are always read in full.
- Under an unseen window of a program with more rights (Avro Keyboard's preview, top left), the whole window is read.
- A scanner made anew for each scan (the MCP server's `desktop_scan`) gains nothing: it has to be kept.
