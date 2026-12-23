"""Files to and from the caller, archives, folder watches and shell jobs (autocua_mcp/transfer.py, jobs.py). All files are in a
folder of the test's own; no window, mouse or key is used."""
import asyncio
import base64
import hashlib
import json
import os
import sys
import threading
import time
import zipfile

import pytest
from PIL import Image

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


@pytest.fixture(scope="module")
def tools(tmp_path_factory):
    os.environ["AUTOCUA_FILE_INDEX"] = "0"
    os.environ.setdefault("AutoCua_DATA_DIR", str(tmp_path_factory.mktemp("data")))
    from autocua_mcp import transfer
    from AutoCua.windows import safety
    safety.rules.write_default()
    return transfer


@pytest.fixture(scope="module")
def jobs(tools):
    from autocua_mcp import jobs
    return jobs


def raw(tool, *args, **kwargs):
    return asyncio.run(tool(*args, **kwargs))


def call(tool, *args, **kwargs):
    got = raw(tool, *args, **kwargs)
    told = json.loads(got.content[0].text)
    assert got.is_error == (not told["ok"])
    return told


b64 = lambda data: base64.b64encode(data).decode()


# ---- download

def test_a_file_comes_in_parts_as_it_is(tools, tmp_path):
    data = os.urandom(5000)
    file = tmp_path / "a.bin"
    file.write_bytes(data)
    got, offset, version, first = b"", 0, None, None
    while offset is not None:
        answer = raw(tools.file_download, str(file), offset=offset, length=2000, version=version)
        told = json.loads(answer.content[0].text)
        first = first or told
        got += base64.b64decode(answer.content[1].resource.blob)
        offset, version = told.get("next_offset"), told["version"]
    assert got == data and first["sha256"] == hashlib.sha256(data).hexdigest()
    told = call(tools.file_download, str(file), form="text")
    assert base64.b64decode(told["data"]) == data and "next_offset" not in told
    file.write_bytes(data + b"x")
    assert "changed" in call(tools.file_download, str(file), offset=2000, version=version)["error"]
    assert "offset" in call(tools.file_download, str(file), offset=9999)["error"]
    assert "folder" in call(tools.file_download, str(tmp_path))["error"]


def test_an_empty_file(tools, tmp_path):
    (tmp_path / "e.txt").write_bytes(b"")
    told = call(tools.file_download, str(tmp_path / "e.txt"))
    assert told["size"] == 0 == told["length"] and "next_offset" not in told


def test_preview_of_pictures(tools, tmp_path):
    Image.new("RGBA", (3000, 1500), (255, 0, 0, 0)).save(tmp_path / "clear.png")
    answer = raw(tools.file_download, str(tmp_path / "clear.png"), preview=True, max_width=600)
    told = json.loads(answer.content[0].text)
    assert told["returned_size"] == [600, 300] and told["picture_size"] == [3000, 1500]
    import io
    assert Image.open(io.BytesIO(base64.b64decode(answer.content[1].data))).getpixel((5, 5)) == (255, 255, 255)   # see-through is white
    (tmp_path / "x.zzz").write_bytes(b"nothing to see")
    assert "preview" in call(tools.file_download, str(tmp_path / "x.zzz"), preview=True)["error"]


# ---- upload

def test_upload_at_once_and_in_parts(tools, tmp_path):
    data, target = os.urandom(3000), tmp_path / "new" / "f.bin"
    assert call(tools.file_upload, b64(data), str(target))["sha256"] == hashlib.sha256(data).hexdigest()
    assert target.read_bytes() == data
    assert "there already" in call(tools.file_upload, b64(b"x"), str(target))["error"] and target.read_bytes() == data
    other = os.urandom(2500)
    told = call(tools.file_upload, b64(other[:1000]), str(target), last=False, mode="overwrite")
    assert target.read_bytes() == data and told["next_offset"] == 1000
    assert "offset 1000" in call(tools.file_upload, b64(b"x"), upload_id=told["upload_id"], offset=5, last=False)["error"]
    told = call(tools.file_upload, b64(other[1000:]), upload_id=told["upload_id"], offset=1000, sha256=hashlib.sha256(other).hexdigest())
    assert target.read_bytes() == other and told["size"] == 2500
    assert os.listdir(target.parent) == ["f.bin"]


def test_a_bad_upload_leaves_nothing(tools, tmp_path):
    target = tmp_path / "f.bin"
    assert "sha256" in call(tools.file_upload, b64(b"abc"), str(target), sha256="0" * 64)["error"]
    assert "base64" in call(tools.file_upload, "not base64!", str(target))["error"]
    assert "No upload" in call(tools.file_upload, b64(b"abc"), upload_id="zz", offset=3)["error"]
    told = call(tools.file_upload, b64(b"abc"), str(target), last=False)
    target.write_bytes(b"theirs")                   # someone else was faster: it is not written over
    assert not call(tools.file_upload, b64(b"d"), upload_id=told["upload_id"], offset=3)["ok"]
    assert target.read_bytes() == b"theirs" and os.listdir(tmp_path) == ["f.bin"]
    target.unlink()
    call(tools.file_upload, b64(b"abc"), str(target), last=False)
    tools._forget_old(-1)
    assert os.listdir(tmp_path) == []


def test_an_upload_keeps_to_the_rules(tools, tmp_path):
    from AutoCua.windows.safety import rules, state
    before = rules.path().read_bytes()
    try:
        assert "rules" in call(tools.file_upload, b64(b"{}"), str(rules.path()), mode="overwrite")["error"]
        state.write_json(rules.path(), {**rules.DEFAULT, "tools": {"files": "block"}})
        assert "Refused" in call(tools.file_upload, b64(b"x"), str(tmp_path / "n"))["error"]
        assert "Refused" in call(tools.file_archive, "zip", str(tmp_path), str(tmp_path / "n.zip"))["error"]
        assert os.listdir(tmp_path) == []
    finally:
        rules.path().write_bytes(before)


# ---- checksums and archives

def test_hash(tools, tmp_path):
    (tmp_path / "a").write_bytes(b"abc")
    assert call(tools.file_hash, str(tmp_path / "a"), "md5")["files"][0]["md5"] == "900150983cd24fb0d6963f7d28e17f72"
    told = call(tools.file_hash, [str(tmp_path / "a"), str(tmp_path / "b")])["files"]
    assert told[0]["sha256"] == hashlib.sha256(b"abc").hexdigest() and "error" in told[1]


def test_zip_and_back(tools, tmp_path):
    source = tmp_path / "work"
    (source / "sub" / "empty").mkdir(parents=True)
    (source / "a.txt").write_text("a" * 1000)
    (source / "sub" / "Ünï.txt").write_text("u")
    archive = tmp_path / "out.zip"
    told = call(tools.file_archive, "zip", str(source), str(archive))
    assert told["files"] == 2 and archive.stat().st_size == told["size"] < 1000
    assert "there already" in call(tools.file_archive, "zip", str(source), str(archive))["error"]
    names = {e["name"] for e in call(tools.file_archive, "list", str(archive))["entries"]}
    assert {"work/a.txt", "work/sub/Ünï.txt", "work/sub/empty/"} <= names
    told = call(tools.file_archive, "unzip", str(archive))
    assert told["to"] == str(tmp_path / "out") and told["files"] == 2
    assert (tmp_path / "out/work/sub/Ünï.txt").read_text() == "u" and (tmp_path / "out/work/sub/empty").is_dir()
    assert "there already" in call(tools.file_archive, "unzip", str(archive))["error"]
    into = source / "self.zip"                      # an archive in the folder it is of
    assert call(tools.file_archive, "zip", str(source), str(into))["files"] == 2


@pytest.mark.parametrize("name", ["../out.txt", "/abs.txt", "C:/x.txt", "a/../../b", "file.txt:stream", "con.txt", "dot./x", "a\\..\\..\\b"])
def test_an_archive_that_leads_out_is_refused_whole(tools, tmp_path, name):
    with zipfile.ZipFile(tmp_path / "bad.zip", "w") as archive:
        archive.writestr("good.txt", "x")
        entry = zipfile.ZipInfo("x")
        entry.filename = name
        archive.writestr(entry, "x")
    told = call(tools.file_archive, "unzip", str(tmp_path / "bad.zip"), str(tmp_path / "in"))
    assert "not safe" in told["error"] and os.listdir(tmp_path) == ["bad.zip"]


# ---- watching a folder

def test_a_watch_tells_of_whole_new_files(tools, tmp_path):
    (tmp_path / "old.txt").write_text("x")
    watch = call(tools.file_watch, str(tmp_path), wait_seconds=0)["watch_id"]
    again = lambda wait=0.0: call(tools.file_watch, watch_id=watch, wait_seconds=wait)
    assert again()["events"] == []
    (tmp_path / "between.txt").write_text("came between two calls")
    (tmp_path / "x.crdownload").write_text("...")
    with open(tmp_path / "growing.pdf", "wb") as file:
        file.write(b"1")
        file.flush()
        told = again(4)
        assert [os.path.basename(e["path"]) for e in told["events"]] == ["between.txt"]
        told = again(2)
        assert told["events"] == [] and told["being_written"] == [str(tmp_path / "growing.pdf")]
        file.write(b"2" * 10)
    told = again(5)
    assert [(e["event"], e["path"], e["size"]) for e in told["events"]] == [("new", str(tmp_path / "growing.pdf"), 11)]
    os.rename(tmp_path / "x.crdownload", tmp_path / "x.zip")
    assert [os.path.basename(e["path"]) for e in again(5)["events"]] == ["x.zip"]
    assert again()["events"] == []
    assert call(tools.file_watch, watch_id=watch, stop=True)["stopped"]
    assert "No watch" in again()["error"]


def test_a_watch_answers_at_once_when_something_comes(tools, tmp_path):
    threading.Timer(1.0, lambda: (tmp_path / "a" / "n.png").write_bytes(b"x")).start()
    (tmp_path / "a").mkdir()
    began = time.monotonic()
    told = call(tools.file_watch, str(tmp_path), names="*.png", recursive=True, wait_seconds=20)
    assert told["count"] == 1 and time.monotonic() - began < 6


def test_a_watch_of_changes_and_what_is_gone(tools, tmp_path):
    (tmp_path / "a.txt").write_text("1")
    (tmp_path / "b.txt").write_text("1")
    watch = call(tools.file_watch, str(tmp_path), events="changed,gone", wait_seconds=0)["watch_id"]
    (tmp_path / "a.txt").write_text("22")
    (tmp_path / "b.txt").unlink()
    (tmp_path / "c.txt").write_text("new")
    found = []
    for _ in range(4):
        found += [(e["event"], os.path.basename(e["path"])) for e in call(tools.file_watch, watch_id=watch, wait_seconds=2)["events"]]
    assert sorted(found) == [("changed", "a.txt"), ("gone", "b.txt")]


# ---- shell jobs

def finish(jobs, job_id, seconds=30):
    end = time.monotonic() + seconds
    while (told := call(jobs.shell_job_status, job_id))["status"] == "running":
        assert time.monotonic() < end, told
        time.sleep(0.1)
    return told


def test_a_job_and_its_output(jobs, tmp_path):
    began = time.monotonic()
    told = call(jobs.shell_job_start, "Write-Output 'Grüße'; Start-Sleep 2; (Get-Location).Path; [Console]::Error.WriteLine('oops')",
                str(tmp_path), name="greet")
    assert told["status"] == "running" and time.monotonic() - began < 2
    first = call(jobs.shell_job_output, told["job_id"], wait_seconds=20)
    assert "Grüße" in first["output"] and first["status"] == "running"
    ended = finish(jobs, told["job_id"])
    rest = call(jobs.shell_job_output, told["job_id"], after=first["next"])
    assert ended["status"] == "success" and str(tmp_path) in rest["output"] and "oops" in rest["output"] and "Grüße" not in rest["output"]
    assert call(jobs.shell_job_output, told["job_id"], tail_lines=1)["output"] == "oops"
    assert call(jobs.shell_job_status)["jobs"][0]["name"] == "greet"


@pytest.mark.parametrize("command, status, code", [
    ("cmd /c exit 7", "error", 7), ("cmd /c exit 3; 'fine'", "success", 0), ("Get-Item C:\\not\\there", "error", 1), ("{ broken", "error", 1),
    ("'x' # a comment at the end", "success", 0)])
def test_the_exit_code(jobs, command, status, code):
    told = finish(jobs, call(jobs.shell_job_start, command)["job_id"])
    assert (told["status"], told["exit_code"]) == (status, code)


def test_a_stop_and_a_timeout_end_all_of_it(jobs):
    import psutil
    # A child of a child whose parent has ended: only the job object still knows it.
    command = "cmd /c 'start /b ping -n 60 127.0.0.1'; Start-Sleep 60"
    for limit in (None, 4):
        told = call(jobs.shell_job_start, command, timeout_seconds=limit)
        job = jobs._jobs[told["job_id"]]
        ping = lambda: [p for p in job.pids() if psutil.pid_exists(p) and psutil.Process(p).name().lower() == "ping.exe"]
        end = time.monotonic() + 10
        while not ping() and time.monotonic() < end:
            time.sleep(0.05)
        pids = job.pids()
        assert ping() and jobs.owns(ping()[0])
        told = call(jobs.shell_job_stop, told["job_id"]) if limit is None else finish(jobs, told["job_id"])
        assert told["status"] == ("stopped" if limit is None else "timeout")
        time.sleep(0.5)
        assert job.pids() == [] and not any(psutil.pid_exists(p) for p in pids)


def test_the_user_stops_everything(jobs):
    from AutoCua.windows.safety import state
    told = call(jobs.shell_job_start, "ping -n 60 127.0.0.1")
    try:
        state.stop("a test")
        assert finish(jobs, told["job_id"], 8)["status"] == "stopped by the user"
    finally:
        state.resume()


def test_a_password_is_not_in_the_list(jobs):
    told = call(jobs.shell_job_start, "$null = 'tool --password hunter22'")
    finish(jobs, told["job_id"])
    assert "hunter22" not in json.dumps(call(jobs.shell_job_status))


# ---- the clipboard, in a window station of its own

def test_the_clipboard_tools():
    import subprocess
    run = subprocess.run([os.environ.get("AUTOCUA_PYTHON", sys.executable), os.path.join(os.path.dirname(__file__), "clipboard_tools_child.py")],
                         capture_output=True, text=True, encoding="utf-8", env={**os.environ, "PYTHONUTF8": "1"}, timeout=90)
    if "NO-STATION" in run.stdout:
        pytest.skip("no private window station here, and the user's clipboard is not used")
    for name in ("text", "image", "image_on_white", "palette_image", "files", "private", "empty"):
        assert f"{name} OK" in run.stdout.splitlines(), run.stdout + run.stderr
