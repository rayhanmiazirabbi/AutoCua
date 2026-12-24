# AutoCua Control

The desktop app for the MCP server (`autocua_mcp`) on Windows.

    pythonw autocua_desktop\launch.pyw [--hidden] [--home FOLDER]

Use the Python that has `AutoCua` with its compiled module, `mcp`, `pywebview` and `psutil`. The home is the folder with `.env` and
`AutoCua_data`: `--home`, else `AUTOCUA_MCP_HOME`, else the folder this package is in.

| Page | Does |
|---|---|
| Overview | the way of a request, calls of the last 24 hours, clients, latest actions |
| MCP server | start, stop, restart, test; port and other settings; the list of tools |
| Public address | ngrok or cloudflared: start, stop, test, domain, authtoken |
| Tokens | the main token; named ones that expire or are revoked one by one |
| Connect a client | what to paste into Claude Code, Claude Desktop, Cursor, VS Code or Codex |
| Agent Screen | see it live, start it, take it over, close it |
| Runs, Activity, Logs | agents' runs and long commands; the action log; what the server, tunnel and app wrote |
| Rules | allow, ask or block by kind of tool and by program |
| Model keys, Settings | keys in `.env`; start with Windows, colors, shortcuts, checks |

- The server and the tunnel are processes of their own. They go on when the app is closed or quit, and it finds them again,
  also those it did not start.
- Only what was started here is started again when it ends by itself: after 2, 5, 15, 60, then 300 seconds.
- Server settings are in `.env`, the app's own in `AutoCua_data/desktop/settings.json`, logs beside that.

## How it is guarded

- The app opens no port. Its page is one text without a file server, and shows everything as text, never as HTML.
- It talks to the server by `/control`, with a key in `AutoCua_data/control/control.key`. Requests that came through a tunnel or
  proxy are refused there, even with the key. With an older server the app still starts, stops and watches.
- Of a named token only its SHA-256 is kept. New, revoked and expired tokens count at once.
- AutoCua's agents cannot click or type in this window (`AutoCua/windows/safety/guard.py`). That is no sandbox: a program with
  the user's rights can read `.env`.

| File | Holds |
|---|---|
| `app.py` | the window, the icon by the clock, one app for each home |
| `api.py` | what the page can ask for |
| `watch.py` | looks every two seconds; starts again what ended |
| `server.py`, `tunnel.py` | the two processes |
| `home.py`, `autostart.py`, `connect.py` | folders and settings; start with Windows, shortcuts; texts for clients |
| `ui/` | the page: plain HTML, CSS and JavaScript, nothing to build |

Tests: `python -m pytest tests/desktop_app`, and `tests/desktop_app/control_check.py` with a real server.
