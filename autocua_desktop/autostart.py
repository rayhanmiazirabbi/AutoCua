"""With Windows, and in its Start menu. Only for this user: nothing here needs an administrator."""

from __future__ import annotations

import os
import subprocess
import sys
import winreg
from pathlib import Path

NAME = "AutoCua Control"
_RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
_APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"      # Task Manager's switch
ICON = Path(__file__).resolve().parent / "app.ico"


def _program() -> tuple[str, str]:
    quiet = Path(sys.executable).with_name("pythonw.exe")
    return str(quiet if quiet.is_file() else sys.executable), str(Path(__file__).resolve().parent / "launch.pyw")


def command() -> str:
    program, script = _program()
    return f'"{program}" "{script}" --hidden'


def _value(path: str):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            return winreg.QueryValueEx(key, NAME)[0]
    except OSError:
        return None


def state() -> dict[str, bool]:
    """`on`; `off_in_windows`: Task Manager or Windows' settings switched it off; `other`: it starts another copy."""
    told, approved = _value(_RUN), _value(_APPROVED)
    off = isinstance(approved, bytes) and len(approved) > 0 and approved[0] & 1 == 1
    return {"on": bool(told) and not off, "off_in_windows": bool(told) and off, "other": bool(told) and told.lower() != command().lower()}


def set_on(on: bool) -> None:
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _RUN) as key:
        if on:
            winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, command())
        else:
            try:
                winreg.DeleteValue(key, NAME)
            except FileNotFoundError:
                pass
    try:            # the user has just said it here: an older "off" of Task Manager's goes
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _APPROVED, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, NAME)
    except OSError:
        pass


_MAKE = r"""$shell = New-Object -ComObject WScript.Shell
$folder = $shell.SpecialFolders.Item($env:AC_WHERE)
$link = $shell.CreateShortcut((Join-Path $folder ($env:AC_NAME + '.lnk')))
$link.TargetPath = $env:AC_PROGRAM; $link.Arguments = '"' + $env:AC_SCRIPT + '"'
$link.WorkingDirectory = Split-Path -Parent $env:AC_SCRIPT; $link.IconLocation = $env:AC_ICON
$link.Description = 'Run and watch the AutoCua MCP server'; $link.Save()"""


def shortcut(where: str) -> None:
    """`where`: Programs (the Start menu) or Desktop."""
    if where not in ("Programs", "Desktop"):
        raise ValueError("where is Programs or Desktop")
    program, script = _program()
    env = {**os.environ, "AC_WHERE": where, "AC_NAME": NAME, "AC_PROGRAM": program, "AC_SCRIPT": script, "AC_ICON": str(ICON)}
    done = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _MAKE], env=env, capture_output=True, text=True,
                          timeout=30, creationflags=0x08000000)
    if done.returncode or done.stderr.strip():
        raise RuntimeError("Windows did not make the shortcut.")
