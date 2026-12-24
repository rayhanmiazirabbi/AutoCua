"""Fetch TinyASR's source and models at one known version, build the DLL, fetch the speaker model, and put all in the data folder.

Needs git and Rust. TinyASR is GPL-3.0: it is fetched for this user and is in no AutoCua package."""

from __future__ import annotations

import gzip
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

SOURCE = "https://github.com/dkaraush/tinyasr.git"
COMMIT = "39021c5372df3d311c9968583c60331e03ab097b"
MODELS = {      # file in the source: (its name here, SHA-256 of the packed file. Hugging Face publishes the same ones, but for tinylid's)
    "models/en-ru-uk.tzf.gz": ("asr.tzf", "5215d4e6c90b9c119f1267862d83833ba5b6ea9c28c5df4ebefe4265e26f2f53"),
    "models/silero_vad.onnx.gz": ("vad.onnx", "4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13"),
    "models/bn.tzf.gz": ("asr-bn.tzf", "acf676cdf33b97072f83224a5af7af105f1a4d86d7e448b6a4afc5d387cba791"),
    "models/tinylid.bin.gz": ("lid.bin", "3c5a84e8ef21c8245f07a9fe1f3ea2c0bf1366b2a2db7ecc26668d491ecf8e79"),
}

SPEAKER = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx",
           "speaker.onnx", "98daf9bcf1c8abf3db374fec4c27a5eda7c58705bb3f180d057b085a72a88bb5")

PACKAGES = ("numpy>=1.26", "sounddevice>=0.5", "sherpa-onnx>=2.0,<3", "psutil>=5.9", "python-dotenv>=1.2")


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


def setup(folder: Path, source: Path | None = None, build: bool = True) -> None:
    """Without `build` only TinyASR's models, for an installation from before it had all of them."""
    for tool in ("git", "cargo") if build else ("git",):
        if not shutil.which(tool):
            raise RuntimeError(f"{tool} is needed for setup and was not found.")
    folder.mkdir(parents=True, exist_ok=True)
    if build:
        _speaker(folder)
    source = source or folder / "source"
    if not (source / ".git").is_dir():
        source.mkdir(parents=True, exist_ok=True)
        _run("git", "init", "-q", cwd=source)
        _run("git", "remote", "add", "origin", SOURCE, cwd=source)
    # Only what is needed: with all its languages the repository is over a gigabyte.
    _run("git", "sparse-checkout", "set", "--no-cone", "/Cargo.toml", "/LICENSE", "/README.md", "/include/", "/src/",
         *("/" + name for name in MODELS), cwd=source)
    print("Fetching TinyASR and its models (about 75 MB)", flush=True)
    _run("git", "fetch", "-q", "--depth", "1", "--filter=blob:none", "origin", COMMIT, cwd=source)
    _run("git", "checkout", "-q", "--detach", COMMIT, cwd=source)
    for name, (here, right) in MODELS.items():
        packed = (source / name).read_bytes()
        if hashlib.sha256(packed).hexdigest() != right:
            raise RuntimeError(f"{name} is not the file that was expected.")
        _put(folder / here, gzip.decompress(packed))
    if not build:
        print(f"Ready: {folder}")
        return
    print("Building tinyasr.dll", flush=True)
    _run("cargo", "rustc", "--release", "--lib", "--features", "c-api", "--crate-type", "cdylib", cwd=source)
    _put(folder / "tinyasr.dll", (source / "target/release/tinyasr.dll").read_bytes())
    _put(folder / "TinyASR-LICENSE.txt", (source / "LICENSE").read_bytes())
    print(f"Ready: {folder}")


def python(folder: Path) -> Path:
    """The interpreter that packages() makes, apart from the server's."""
    return folder / "env" / "Scripts" / "python.exe"


def packages(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    print("Installing the packages for sound and the voice check", flush=True)
    if not python(folder).is_file():
        _run(sys.executable, "-m", "venv", str(folder / "env"), cwd=folder)
    _run(str(python(folder)), "-m", "pip", "install", "--disable-pip-version-check", "-q", *PACKAGES, cwd=folder)


def _fetch(url: str) -> bytes:
    """By Windows' own curl, which checks certificates as Windows does. Python takes them from Windows' store in an order that is
    another one in each process. Where that store has a root twice, itself and signed by an older one that is missing, as
    USERTrust ECC for GitHub, it fails every second time."""
    curl = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "curl.exe"
    try:
        done = subprocess.run([str(curl), "-q", "-sSfL", "--proto", "=https", "--retry", "3", "--connect-timeout", "20", "--max-time", "900", url],
                              capture_output=True, creationflags=0x08000000)
    except OSError as e:
        raise RuntimeError(f"Windows' curl.exe could not be started: {e}") from e
    if done.returncode:
        raise RuntimeError(f"{url.rsplit('/', 1)[-1]} could not be fetched: {done.stderr.decode('utf-8', 'replace').strip()[-300:]}")
    return done.stdout


def _speaker(folder: Path) -> None:
    url, name, right = SPEAKER
    path = folder / name
    if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == right:
        return
    print("Fetching the speaker model (28 MB)", flush=True)
    data = _fetch(url)
    if hashlib.sha256(data).hexdigest() != right:
        raise RuntimeError("The speaker model is not the file that was expected.")
    _put(path, data)


def _put(path: Path, data: bytes) -> None:
    """All of it or nothing."""
    part = path.with_name(path.name + ".part")
    part.write_bytes(data)
    os.replace(part, path)
