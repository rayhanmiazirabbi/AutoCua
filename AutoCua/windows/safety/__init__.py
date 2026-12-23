"""What an agent may do on this machine, the switch that stops it, and the record of what it did.

    rules.json   which programs and kinds of tool are allowed, asked about or blocked (rules.py)
    state.json   whether everything is stopped, by whom and since when (state.py)
    actions.db   one row for each tool call and action (log.py)

All three are in <data folder>/safety. ControllerService and HotkeyService ask guard.py before each action, so agents
in their own processes keep to the rules too, and the MCP server asks it before each tool. start() is for a program
that lets agents act: it brings up guardian.py, a process of its own with the hotkey and the icon by the clock.

The rules hold back an agent that errs or was talked into something. They are no sandbox: with the shell allowed, a
command can do whatever the user can, these files included.
"""
import ctypes
import hashlib
import logging
import os
import subprocess
import sys
from pathlib import Path

from . import log, rules, state
from .guard import Refused, check, check_command, check_window, exe_at, exe_of, guarded, uac_allowed
from .state import StopFlag, stopped

logger = logging.getLogger(__name__)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.OpenMutexW.restype = ctypes.c_void_p
_kernel32.OpenMutexW.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
_kernel32.CloseHandle.argtypes = [ctypes.c_void_p]

_kind = None        # what this process registered itself as


def mutex_name():
    """One guardian for each data folder."""
    return "Local\\AutoCuaGuardian-" + hashlib.sha256(os.path.normcase(str(state.folder())).encode()).hexdigest()[:16]


def guardian_running():
    handle = _kernel32.OpenMutexW(0x00100000, False, mutex_name())      # SYNCHRONIZE
    if handle:
        _kernel32.CloseHandle(handle)
    return bool(handle)


def start(kind):
    """This process lets agents act, as a "server" or a "job". Its actions are logged from now on."""
    global _kind
    _kind = kind
    state.folder().mkdir(parents=True, exist_ok=True)
    rules.write_default()
    state.register(os.getpid(), kind)
    log.enable()
    ensure_guardian()


def ensure_guardian():
    """Start the guardian if it is not there, or no longer. Gives whether it is or was started."""
    if _kind is None or guardian_running():
        return _kind is not None
    env = dict(os.environ)
    package_home = str(Path(__file__).resolve().parents[3])
    env["PYTHONPATH"] = os.pathsep.join(p for p in (package_home, env.get("PYTHONPATH")) if p)
    try:
        subprocess.Popen([sys.executable, "-m", "AutoCua.windows.safety.guardian"], env=env, cwd=str(state.folder()),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
                         creationflags=0x08000000)      # CREATE_NO_WINDOW
        return True
    except OSError as e:
        logger.error("The stop hotkey and icon could not be started: %r", e)
        return False
