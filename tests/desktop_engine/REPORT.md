# Windows desktop engine: state after the first reliability pass

## Where the pieces are

| Piece | Code |
|---|---|
| Capture, your screen | `PIL.ImageGrab` in `windows/tree/element.py` (`_grab_screen`) and `ocr_detection.py` (primary monitor) |
| Capture, Agent screen | `capture` in `agent_screen/windows/Win_CUA.rs` (PrintWindow per window); parked apps in `service.py` (`_parked_pixels`) |
| Input | `windows/controller/service.py` (pywinauto, pyautogui, optional Interception driver); Agent screen: posted messages and UI Automation |
| Accessibility scan | `windows/tree/element.py` (`UIElementScanner`, `AgentScreenScanner`) |
| Store app parking | `agent_screen/windows/service.py` (`parked_*`, `_StoreAppStarts`) |
| Session cleanup | `stop` in `service.py`, `close_device` and the kill-on-close jobs in `Win_CUA.rs` |

## What was added

| Module (`AutoCua/windows/engine/`) | Does | Used by the agent |
|---|---|---|
| `ownership.py` | Owned = launched by the session (or a descendant), identified by pid and creation time; closes only those, never terminates | no, library only |
| `monitors.py` | Monitors with DPI, virtual desktop coordinates, per-monitor capture, window clamping | clamping only |
| `verify.py` | verified / not_verified / unknown / changed verdicts | `input` returns `verification` |
| `timing.py` | `perf_counter_ns` samples, cold and warm, p50/p95/p99 | benchmarks |
| `perception.py` | Optional capture worker, latest frame buffer, changed region, separate observe worker, 5/10/15/30 FPS | no, nothing starts it |

Changes to existing behaviour:

- **Clipboard** (`windows/controller/service.py`): a paste that raises now still restores your clipboard; "did you copy something meanwhile?" is asked while the clipboard is held open, so no copy can slip in before the restore.
- **Input**: the field is read back through UI Automation. `status` still means the input was sent; `verification` says whether the field holds it. It adds up to 1 s when the field does not match.
- **Agent screen windows**: before a picture is taken, titled windows partly outside it (not maximized or minimized) are moved inside.
- **Agent screen stop** (`Win_CUA.rs`): a Store app process that was running before the Agent screen started is no longer put in a kill-on-close job. It compiles; the case it protects is **not tested** (see below).

The screenshot based interface is unchanged.

## The Notepad closure

Not reproduced. What the evidence shows:

- `keep_in_jobs` put every packaged app with a window on the second desktop into a kill-on-close job, whoever started it and whenever. Stopping the Agent screen ends those processes.
- Windows 11 Notepad is a packaged app that can serve several windows from one process. If your process showed a window on the second desktop, stopping the Agent screen would end it, tabs included.

This is a reading of the code, a likely cause and not a proven one. Proving it needs a disposable packaged app, or a machine where Notepad may be closed. The fix covers only processes older than the Agent screen: an app you start *after* it, which then also shows a window there, is still swept in.

Checked with the built module: all tests pass, and a Paint that the Agent screen started is still closed by stop. Not checked: that a Store app process older than the Agent screen survives stop. That needs a throwaway packaged app, which needs Windows Developer Mode (off on this machine).

A separate risk in the first live test: on your own desktop, launching Notepad adds a tab to the Notepad you already have, so closing "the test window" acts on your tabs. Use disposable apps in tests.

## Tests

```powershell
$env:AUTOCUA_NATIVE_PYD = "E:\apps\autocua\.venv\Lib\site-packages\AutoCua\agent_native.pyd"
$env:AUTOCUA_PYTHON = "E:\apps\autocua\.venv\Scripts\python.exe"
python -m pytest tests/desktop_engine -q
```

`python` needs pytest; `AUTOCUA_PYTHON` needs the Windows requirements. They use their own processes and windows. Clipboard tests run in a private window station, so your clipboard is not touched. Agent screen tests use whichever native module is named: the installed 4.1.0 one lacks the Rust change above; one built as below has it.

## Building the native module

Rust 1.97.1 (MSVC) with the Visual Studio 2019 Build Tools. The output goes outside the source tree:

```powershell
$env:CARGO_TARGET_DIR = "E:\apps\autocua\build_native"
$env:PYO3_PYTHON = "E:\apps\autocua\.venv\Scripts\python.exe"
cargo build --release --locked --manifest-path AutoCua\Cargo.toml
Copy-Item E:\apps\autocua\build_native\release\agent_native.dll E:\apps\autocua\build_native\agent_native.pyd
```

## Benchmarks

Raw data: `benchmark_windows.json` beside this file. Two 1920x1080 monitors at 96 DPI, machine in normal use, milliseconds. `cold` is the first call in a process.

| Operation | cold | p50 | p95 | p99 | n |
|---|---|---|---|---|---|
| capture, native GDI, primary | 30.3 | 33.1 | 36.5 | 38.2 | 100 |
| capture, ImageGrab, primary | 36.2 | 33.4 | 46.7 | 51.9 | 100 |
| capture, all monitors | 75.7 | 68.1 | 81.7 | 82.3 | 20 |
| encode JPEG q85 | 23.4 | 4.8 | 5.3 | 5.3 | 20 |
| encode PNG | 38.5 | 33.4 | 34.9 | 35.2 | 20 |
| mouse SendInput (no-op) | 0.30 | 0.03 | 0.06 | 0.09 | 100 |
| key SendInput (no-op) | 1.36 | 1.28 | 1.78 | 2.03 | 100 |
| accessibility scan | 1521 | 1442 | 6073 | 6116 | 20 |
| OCR | 200 | 168 | 197 | 206 | 20 |
| screenshot, Python API | 53.8 | 48.8 | 54.5 | 59.7 | 40 |
| screenshot, MCP (stdio) | 54.1 | 45.5 | 53.1 | 54.8 | 40 |
| MCP list_tools | 3.1 | 2.2 | 2.8 | 3.7 | 100 |
| Agent screen capture, native | 57.8 | 18.7 | 35.3 | 37.6 | 100 |
| Agent screen shot, no window check | 38.3 | 50.6 | 121.8 | 160.0 | 200 |
| Agent screen shot, with window check | 37.3 | 50.3 | 120.9 | 323.9 | 200 |
| Agent screen click to visible | 93.7 | 73.7 | 122.4 | 126.6 | 20 |

With 20 samples p99 is in effect the maximum.

Reading:

- The accessibility scan is the bottleneck, by more than an order of magnitude.
- MCP stdio overhead is about 2 ms; the screenshot through MCP and direct are equal within noise. The MCP server runs the installed package, not this source. HTTP transport was not measured.
- The window check costs about 1 ms alone and nothing measurable inside a shot (interleaved A/B).
- Agent screen timings vary a lot between runs (click p50 74 to 197 ms).

Perception service, ImageGrab backend, 8 s per rate:

| asked FPS | achieved | CPU, one core | RSS |
|---|---|---|---|
| 5 | 5.1 | 10.9% | 147 MB |
| 10 | 10.1 | 21.5% | 147 MB |
| 15 | 13.2 | 46.1% | 147 MB |
| 30 | 14.4 | 55.9% | 147 MB |

GDI capture takes about two display refreshes, so 15 and 30 FPS are not reached.

## Not done, and known limits

- DXGI Desktop Duplication and Windows Graphics Capture are not evaluated: no capture package for them is installed.
- Accessibility updates are not incremental. The observe worker can run a full scan per changed frame, no faster than a scan.
- The scanner, OCR and screenshot tool still see the primary monitor only. `monitors.py` is not wired into them.
- Mixed DPI is tested only with a made-up layout; both real monitors are at 100%.
- `ownership.py` does not gate the agent's existing close paths (`alt+f4`, shell commands, MCP `agent_screen_stop`).
- Only `input` is verified. Click, typewrite, hotkey, scroll and drag report that input was sent.
- Clipboard formats held as GDI handles with no byte form (a lone enhanced metafile, private formats) are still lost by a paste.
- Installed on 2026-12-22 into `.venv` (the MCP server): the built module, the two changed `.py` files and `windows/engine`. Untouched 4.1.0 is in `E:\apps\autocua\backup_AutoCua_4.1.0`. The version still reads 4.1.0, and reinstalling the wheel undoes all of it.
- The benchmarks were taken with the 4.1.0 module.
- Concurrent user activity is covered only for the clipboard, not for focus or mouse.
