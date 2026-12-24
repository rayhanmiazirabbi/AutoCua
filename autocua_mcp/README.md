# AutoCua MCP server

    python -m autocua_mcp.server --transport streamable-http|stdio

`AUTOCUA_MCP_HOME` names the folder that holds `.env` (with `AUTOCUA_MCP_TOKEN`) and `AutoCua_data`. Without it, that is the
folder this one is in. The `AutoCua` package must be installed with its compiled module.

`autocua_desktop` is the app to run and watch it.

| File | Holds |
|---|---|
| `core.py` | settings, helpers, the state between calls, the server object |
| `gate.py` | what every tool call passes: stop, rules, action log. Tools `safety_status`, `action_log` |
| `desktop.py`, `agent_screen.py`, `browser.py`, `shell_web.py`, `android.py`, `runs.py`, `status.py` | the tools |
| `windows.py`, `elements.py` | windows and tray icons; find, read, wait for and use elements in the background |
| `files.py` | find, read, write, edit, copy, move and delete files |
| `transfer.py` | whole files to and from the caller, zip, checksums, waiting for new files |
| `jobs.py`, `apps.py` | shell commands that take long; start programs, list and end them |
| `user.py`, `printing.py` | presence, notices, questions, clipboard; printers |
| `agent_worker.py` | one agent's run, in a process of its own |
| `server.py` | HTTP routes, token check, start |
| `tokens.py`, `control.py`, `providers.py` | who may come in; `/control` for the desktop app and voice (runs, and a model's rewriting of a dictated text); names of keys |

## Windows and elements

| Tool | Does |
|---|---|
| `desktop_window` | activate, maximize, minimize, restore, move, resize or close one window. Closing never forces, and reports a "Save changes?" question without answering it |
| `desktop_tray` | list and click the icons by the clock (Windows 11) |
| `desktop_find` | find elements by automation id, control id, name, type or class, then by the words on the screen. It gives all that fit, not a guess |
| `desktop_read_element` | text and state of one element. Never a password |
| `desktop_wait_for` | wait until an element, text or window comes, goes or changes |
| `desktop_background_action` | click, type or scroll without the mouse, the keyboard or bringing the window to the front |

- Ids of `desktop_find` (`f1`, `f2`, ...) keep their meaning; numbers of `desktop_scan` change with each scan.
- Background actions work where a program supports accessibility. Others (games, some web views) may ignore them: the answer then says
  `unverified`. Shortcuts cannot be sent in the background.
- An icon by the clock belongs to Windows' taskbar, so a rule for its program does not stop a click on the icon.

## Files (Windows)

| Tool | Does |
|---|---|
| `file_search` | find files and folders by name, ending, size and date on all fixed NTFS drives at once |
| `file_grep` | find lines of text in a folder's files |
| `file_read` | read one text file or many, a part, or the end of a log of any size |
| `file_write`, `file_edit` | write a file; change parts of one, all or none, with its encoding and line ends kept |
| `file_manage` | copy, move, rename, delete (only to the Recycle Bin) and make folders |
| `file_index` | how far the index is; build it again |

- The index is in memory and in `AutoCua_data/file_index`: names, sizes and dates, never contents. Drives' change journals keep
  it right, without administrator rights. The first time, each drive is read whole: seconds on an SSD, minutes on a hard disk.
- Other drives (network, USB, exFAT) are not indexed: a search with such a `path` walks that folder.
- The index starts with the HTTP server. `AUTOCUA_FILE_INDEX=0` turns it off; each search with a `path` then walks.

## Files to and from the caller

| Tool | Does |
|---|---|
| `file_download` | any file, in parts of at most 2 MB, as an embedded resource or base64 text. `preview` gives a small picture instead, also of PDF, AI and PSD files where Explorer has previews for them |
| `file_upload` | any file, at once or in parts. It is at its place only when it is whole; `sha256` checks it |
| `file_hash` | sha256, sha1 or md5 |
| `file_archive` | zip, unzip, list. Nothing is written over; an archive with names that lead out of the folder is refused |
| `file_watch` | wait for new files. It tells of a file once it is whole and closed. What came between two calls is told too |

## Commands, programs, the user

| Tool | Does |
|---|---|
| `shell_job_start`, `_status`, `_output`, `_stop` | PowerShell commands that take minutes. Output is kept in `AutoCua_data/shell_jobs` for 7 days |
| `desktop_launch` | start a program, or open a file, folder or web page: normal, background, minimized or maximized |
| `process_list`, `process_stop` | what runs; end what was started here, and nothing else |
| `desktop_screenshot` | also one `window` (behind others too), a `monitor` or a `region` |
| `user_presence` | idle time, locked, full-screen program |
| `user_notify`, `user_ask` | a notice by the clock; a question with buttons that only a real mouse can press |
| `clipboard_get`, `clipboard_set` | text, a picture or files. What a password manager copied is not read |
| `agent_screen_viewer` | show, status and close |
| `print_status`, `print_file` | printers and their queues; print a file |

- Jobs are forgotten when the server ends, but their commands go on. A stop, a timeout and "stop everything" end a job with all it
  started, except programs with a window: there may be unsaved work in them.
- `process_stop` asks windows to close and answers no "Save changes?". `force` ends the program anyway.
- PDF and Word files are printed by the program that is set for them. Where that one cannot, `print_file` says so.

## Rules, stop and log (Windows)

They are in `AutoCua_data/safety`. The code is `AutoCua/windows/safety`.

**Stop everything:** Ctrl+Alt+F12, or right-click the shield by the clock. If another program has that shortcut, it is
Ctrl+Alt+Shift+F12; the icon says which. Agents' runs and the commands going on end, keys come up, and every tool call is refused
until you choose Resume at the icon. Programs that agents opened stay open: there may be unsaved work in them.

**`rules.json`:** everything is allowed that it does not name, except saying yes to Windows' administrator prompt. Changes
count at once.

```json
{
  "default": "allow",
  "apps": {"KeePass.exe": "block", "C:\\Program Files\\Bank\\bank.exe": "ask"},
  "tools": {"shell": "ask", "adb": "allow", "browser": "allow", "agent_run": "allow", "files": "allow",
            "clipboard": "allow", "print": "allow"},
  "uac": "block"
}
```

- `ask` shows a question on your screen for 45 seconds. No answer means no. It takes only a click of a real mouse, so it cannot
  be answered through remote control programs.
- To let agents use only some programs, set `default` to `block` and name those with `allow`.
- `files` is about writing, moving and deleting with the `file_*` tools. Reading and searching are always allowed.
- `clipboard` is about reading it and putting something on it, `print` about `print_file`. `shell` covers `shell_job_start`, and
  `desktop_launch` of programs that run commands (cmd, scripts, installers).
- With a mistake in the file, everything is blocked until it is mended.

**`actions.db`** (SQLite) has a row for each call, for 30 days. Typed text and tasks are not in it, only their length. Commands
are, with what looks like a password or key taken out.

## What the rules do not do

- They are no sandbox. With `shell` allowed, a command can do whatever you can, the rules file included. Block it, or ask, when
  you do not trust what the agent reads.
- They are about acting. A scan or picture still shows a blocked program that is on the screen.
- Coder, browser and Android agents are asked about when they start, not at each step. A stop ends the runs the MCP server started.
- AutoCua's own app keeps to the rules and to a stop, but does not bring up the icon and hotkey, and does not log.
