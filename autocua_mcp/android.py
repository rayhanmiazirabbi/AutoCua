"""Android phones and emulators."""

from __future__ import annotations

import subprocess

import anyio
from mcp.types import CallToolResult

from .core import STATE, _reencode_b64_if_needed, _tool_err, _tool_ok, _truncate, mcp


@mcp.tool()
async def android_status() -> CallToolResult:
    """Report ADB path, connected Android devices/emulators, and paired devices."""

    def _run():
        from AutoCua.android_connector import adb
        from AutoCua.android_connector.session import paired_devices, phones

        adb_path = adb.adb_path()
        devices = adb.devices(adb_path) if adb_path else []
        return {
            "ok": True,
            "adb_path": adb_path,
            "adb_devices": devices,
            "usb_phones": phones() if adb_path else [],
            "paired_devices": paired_devices(),
        }

    try:
        return _tool_ok(await anyio.to_thread.run_sync(_run))
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")


@mcp.tool()
async def android_adb(args: list[str], serial: str | None = None, timeout_seconds: int = 30) -> CallToolResult:
    """Run an `adb` command against a connected Android device/emulator."""

    def _run():
        from AutoCua.android_connector import adb

        adb_path = adb.adb_path()
        if not adb_path:
            raise RuntimeError("adb not found on this system")
        cmd = [adb_path]
        if serial:
            cmd += ["-s", serial]
        cmd += [str(a) for a in args]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=max(1, min(120, timeout_seconds)))
        return {
            "ok": proc.returncode == 0,
            "command": cmd,
            "returncode": proc.returncode,
            "stdout": _truncate(proc.stdout, 20000),
            "stderr": _truncate(proc.stderr, 10000),
        }

    try:
        return _tool_ok(await anyio.to_thread.run_sync(_run))
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")


@mcp.tool()
async def android_scan(
    serial: str | None = None,
    include_image: bool = True,
    max_width: int = 1080,
    quality: int = 85,
) -> CallToolResult:
    """Connect to an Android phone/emulator via AutoCua's `android_session` and scan its screen using `UIElementScanner`."""

    def _run():
        with STATE.android_lock:
            from AutoCua.android.agent import UIElementScanner
            from AutoCua.android_connector.session import android_session

            res = android_session.activate(serial)
            if not res.get("ok"):
                raise RuntimeError(f"Android connection failed: {res.get('error')}")
            try:
                scanner = UIElementScanner()
                scanner.scan_elements()
                tree, img_b64 = scanner.get_scan_data()
                out_img = _reencode_b64_if_needed(img_b64, max_width=max_width, quality=quality) if include_image else None
                return {"ok": True, "device": res, "element_tree": _truncate(tree, 30000)}, out_img
            finally:
                android_session.deactivate()

    try:
        payload, out_img = await anyio.to_thread.run_sync(_run)
        return _tool_ok(payload, out_img)
    except Exception as exc:
        return _tool_err(f"{type(exc).__name__}: {exc}")
