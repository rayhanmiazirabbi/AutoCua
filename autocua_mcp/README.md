# AutoCua MCP server

    python -m autocua_mcp.server --transport streamable-http|stdio

`AUTOCUA_MCP_HOME` names the folder that holds `.env` (with `AUTOCUA_MCP_TOKEN`) and `AutoCua_data`. Without it, that is the
folder this one is in. The `AutoCua` package must be installed with its compiled module.

| File | Holds |
|---|---|
| `core.py` | settings, helpers, the state between calls, the server object |
| `gate.py` | what every tool call passes: stop, rules, action log. Tools `safety_status`, `action_log` |
| `desktop.py`, `agent_screen.py`, `browser.py`, `shell_web.py`, `android.py`, `runs.py`, `status.py` | the tools |
| `windows.py`, `elements.py` | windows and tray icons; find, read, wait for and use elements in the background |
| `agent_worker.py` | one agent's run, in a process of its own |
| `server.py` | HTTP routes, token check, start |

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
  "tools": {"shell": "ask", "adb": "allow", "browser": "allow", "agent_run": "allow"},
  "uac": "block"
}
```

- `ask` shows a question on your screen for 45 seconds. No answer means no. It takes only a click of a real mouse, so it cannot
  be answered through remote control programs.
- To let agents use only some programs, set `default` to `block` and name those with `allow`.
- With a mistake in the file, everything is blocked until it is mended.

**`actions.db`** (SQLite) has a row for each call, for 30 days. Typed text and tasks are not in it, only their length. Commands
are, with what looks like a password or key taken out.

## What the rules do not do

- They are no sandbox. With `shell` allowed, a command can do whatever you can, the rules file included. Block it, or ask, when
  you do not trust what the agent reads.
- They are about acting. A scan or picture still shows a blocked program that is on the screen.
- Coder, browser and Android agents are asked about when they start, not at each step. A stop ends the runs the MCP server started.
- AutoCua's own app keeps to the rules and to a stop, but does not bring up the icon and hotkey, and does not log.
