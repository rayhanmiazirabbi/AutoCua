"""Fetch TinyASR's source and English model at one known version, build the DLL, and put them in the data folder.

Needs git and Rust. TinyASR is GPL-3.0: it is fetched for this user and is in no AutoCua package."""

from __future__ import annotations

import gzip
import hashlib
import os
import shutil
import subprocess
from pathlib import Path

SOURCE = "https://github.com/dkaraush/tinyasr.git"
COMMIT = "39021c5372df3d311c9968583c60331e03ab097b"
MODELS = {      # file in the source: (its name here, SHA-256 of the packed file as Hugging Face publishes it)
    "models/en-ru-uk.tzf.gz": ("asr.tzf", "5215d4e6c90b9c119f1267862d83833ba5b6ea9c28c5df4ebefe4265e26f2f53"),
    "models/silero_vad.onnx.gz": ("vad.onnx", "4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13"),
}


def data_folder() -> Path:
    """AutoCua_data/voice, in the same home as the server and the desktop app."""
    home = Path(os.environ.get("AUTOCUA_MCP_HOME") or Path(__file__).resolve().parents[1])
    return Path(os.environ.get("AutoCua_DATA_DIR") or home / "AutoCua_data").resolve() / "voice"


def _run(*command: str, cwd: Path) -> str:
    # Git Bash would turn the patterns that begin with / into Windows paths.
    done = subprocess.run(command, cwd=cwd, env={**os.environ, "MSYS_NO_PATHCONV": "1"}, capture_output=True, text=True, encoding="utf-8",
                          errors="replace")
    if done.returncode:
        raise RuntimeError(f"{' '.join(command[:3])} failed:\n{done.stderr[-2000:]}")
    return done.stdout.strip()


def setup(folder: Path, source: Path | None = None) -> None:
    for tool in ("git", "cargo"):
        if not shutil.which(tool):
            raise RuntimeError(f"{tool} is needed for setup and was not found.")
    folder.mkdir(parents=True, exist_ok=True)
    source = source or folder / "source"
    if not (source / ".git").is_dir():
        source.mkdir(parents=True, exist_ok=True)
        _run("git", "init", "-q", cwd=source)
        _run("git", "remote", "add", "origin", SOURCE, cwd=source)
    # Only what is needed: with all its languages the repository is over a gigabyte.
    _run("git", "sparse-checkout", "set", "--no-cone", "/Cargo.toml", "/LICENSE", "/README.md", "/include/", "/src/",
         *("/" + name for name in MODELS), cwd=source)
    print("Fetching TinyASR (about 35 MB)")
    _run("git", "fetch", "-q", "--depth", "1", "--filter=blob:none", "origin", COMMIT, cwd=source)
    _run("git", "checkout", "-q", "--detach", COMMIT, cwd=source)
    for name, (here, right) in MODELS.items():
        packed = (source / name).read_bytes()
        if hashlib.sha256(packed).hexdigest() != right:
            raise RuntimeError(f"{name} is not the file that was expected.")
        _put(folder / here, gzip.decompress(packed))
    print("Building tinyasr.dll")
    _run("cargo", "rustc", "--release", "--lib", "--features", "c-api", "--crate-type", "cdylib", cwd=source)
    _put(folder / "tinyasr.dll", (source / "target/release/tinyasr.dll").read_bytes())
    _put(folder / "TinyASR-LICENSE.txt", (source / "LICENSE").read_bytes())
    print(f"Ready: {folder}")


def _put(path: Path, data: bytes) -> None:
    """All of it or nothing."""
    part = path.with_name(path.name + ".part")
    part.write_bytes(data)
    os.replace(part, path)
