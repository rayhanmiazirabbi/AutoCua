"""Subprocess runner for AutoCua autonomous agent jobs (`run_agent`)."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from pathlib import Path


def _write_json(path: Path, payload: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    os.replace(tmp, path)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--result", required=True)
    args = parser.parse_args()

    config_path = Path(args.config)
    result_path = Path(args.result)
    cfg = json.loads(config_path.read_text(encoding="utf-8"))

    # Ensure AutoCua keeps user data and .env anchored to the workspace
    base_dir = cfg.get("base_dir") or str(Path(__file__).resolve().parents[1])
    os.environ.setdefault("AutoCua_DATA_DIR", str(Path(base_dir) / "AutoCua_data"))
    os.environ.setdefault("AutoCua_ENV_FILE", str(Path(base_dir) / ".env"))

    from dotenv import load_dotenv

    load_dotenv(os.environ["AutoCua_ENV_FILE"], override=False)

    kwargs = dict(cfg.get("kwargs") or {})
    api_key = os.environ.pop("AUTOCUA_JOB_API_KEY", None)       # out of the environment before anything else is started
    if api_key:
        kwargs["api_key"] = api_key
    started = time.time()
    try:
        if sys.platform == "win32":
            from AutoCua.windows import safety

            safety.start("job")
            safety.guard.not_stopped()
        from AutoCua.agent_launcher import run_agent

        try:        # for the user's notice, when it works on the Agent Screen
            from AutoCua.agent_screen.windows import turns

            turns.tell(who="AutoCua agent", purpose=str(kwargs.get("task") or "")[:200])
        except Exception:       # another system, or an AutoCua from before the notice
            pass

        print(f"[agent_worker] starting mode={kwargs.get('mode')!r} provider={kwargs.get('provider')!r} model={kwargs.get('model')!r}", flush=True)
        res = run_agent(**kwargs)
        payload = {
            "status": res.get("status", "success") if isinstance(res, dict) else "success",
            "elapsed_seconds": round(time.time() - started, 2),
            "result": res,
        }
        _write_json(result_path, payload)
        print(f"[agent_worker] finished status={payload['status']} in {payload['elapsed_seconds']}s", flush=True)
        return 0
    except BaseException as exc:
        if isinstance(exc, KeyboardInterrupt):
            payload = {
                "status": "stopped",
                "elapsed_seconds": round(time.time() - started, 2),
                "error": "Interrupted",
            }
            _write_json(result_path, payload)
            return 130
        tb = traceback.format_exc()
        print(tb, file=sys.stderr, flush=True)
        payload = {
            "status": "error",
            "elapsed_seconds": round(time.time() - started, 2),
            "error": f"{type(exc).__name__}: {exc}",
            "traceback": tb,
        }
        _write_json(result_path, payload)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
