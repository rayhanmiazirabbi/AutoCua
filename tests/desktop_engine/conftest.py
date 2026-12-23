"""Tests of the Windows desktop engine. They use only processes, windows and a
clipboard of their own.

The compiled Rust module is not in the source tree. To run the Agent screen
tests against this source, name a built one:
    $env:AUTOCUA_NATIVE_PYD = "...\\site-packages\\AutoCua\\agent_native.pyd"
"""
import importlib.util
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_pyd = os.environ.get("AUTOCUA_NATIVE_PYD")
if _pyd and Path(_pyd).is_file():
    import AutoCua

    spec = importlib.util.spec_from_file_location("AutoCua.agent_native", _pyd)
    module = importlib.util.module_from_spec(spec)
    sys.modules["AutoCua.agent_native"] = module
    spec.loader.exec_module(module)
    AutoCua.agent_native = module
    # The named module is used as it is: without this, importing the controller
    # tries to rebuild it from source, which needs cargo.
    from AutoCua.utils import rust

    rust.ensure_built = lambda *a, **k: None
