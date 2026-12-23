"""The file tools (autocua_mcp/files.py) and the index behind them. All files are in a folder of the test's own.

The index of a drive needs a whole NTFS drive, so files_check.py tests that; here folders are walked."""
import asyncio
import json
import os
import subprocess
import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


@pytest.fixture(scope="module")
def tools(tmp_path_factory):
    os.environ["AUTOCUA_FILE_INDEX"] = "0"
    os.environ.setdefault("AutoCua_DATA_DIR", str(tmp_path_factory.mktemp("data")))
    from autocua_mcp import files
    try:
        files.index()
    except RuntimeError as exc:
        pytest.skip(str(exc))
    from AutoCua.windows import safety
    safety.rules.write_default()
    return files


def call(tool, *args, **kwargs):
    got = asyncio.run(tool(*args, **kwargs))
    told = json.loads(got.content[0].text)
    assert got.is_error == (not told["ok"])
    return told


def names(told):
    return [os.path.basename(r["path"]) for r in told["results"]]


@pytest.fixture
def there(tmp_path):
    for name, text in {"Report 2024.pdf": "x" * 3000, "report.txt": "one\ntwo\nthree\n", "my report old.txt": "Two\n",
                       "sub/deep/Résumé.docx": "r", "sub/code.py": "def two():\n    return 2\n", "sub/code.rs": "fn two() {}\n",
                       "node_modules/a/code.py": "two\n", "photo.JPG": "\0\0two"}.items():
        file = tmp_path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8", newline="")
    return tmp_path


@pytest.mark.parametrize("query, more, wanted", [
    ("report", {}, {"Report 2024.pdf", "report.txt", "my report old.txt"}),
    ("old REPORT", {}, {"my report old.txt"}),
    ('"report old"', {}, {"my report old.txt"}),
    ('"old report"', {}, set()),
    ("report !old !2024", {}, {"report.txt"}),
    ("*.txt", {}, {"report.txt", "my report old.txt"}),
    ("repor?.*", {}, {"report.txt"}),
    ("RÉSUMÉ", {}, {"Résumé.docx"}),
    ("sub\\**\\*.docx", {}, {"Résumé.docx"}),
    ("sub/code", {}, {"code.py", "code.rs"}),
    ("", {"ext": "py,.rs"}, {"code.py", "code.rs"}),
    ("", {"ext": "jpg"}, {"photo.JPG"}),
    ("", {"min_size": "2KB"}, {"Report 2024.pdf"}),
    ("", {"recursive": False, "kind": "folder"}, {"sub", "node_modules"}),
    ("", {"recursive": False, "kind": "file"}, {"Report 2024.pdf", "report.txt", "my report old.txt", "photo.JPG"}),
    ("^report.*t$", {"regex": True}, {"report.txt"}),
    ("deep", {}, {"deep"}),
    ("", {"changed_before_days": 1}, set()),
])
def test_search(tools, there, query, more, wanted):
    told = call(tools.file_search, query, path=str(there), **more)
    assert set(names(told)) == wanted
    assert told["total"] == len(told["results"])


def test_best_first_and_limit(tools, there):
    assert names(call(tools.file_search, "report", path=str(there)))[0] == "report.txt"
    told = call(tools.file_search, "report", path=str(there), limit=1, sort="largest")
    assert names(told) == ["Report 2024.pdf"] and told["total"] == 3 and told["shown"] == 1


def test_many_in_one_folder(tools, tmp_path):
    for n in range(3000):
        (tmp_path / f"file {n:04}.dat").touch()
    told = call(tools.file_search, "file", path=str(tmp_path), sort="name", limit=3)
    assert told["total"] == 3000 and names(told) == ["file 0000.dat", "file 0001.dat", "file 0002.dat"]
    assert names(call(tools.file_search, "2999", path=str(tmp_path))) == ["file 2999.dat"]


def test_links_are_not_followed(tools, there):
    subprocess.run(["cmd", "/c", "mklink", "/J", str(there / "sub" / "loop"), str(there)], check=True, capture_output=True)
    assert call(tools.file_search, "report.txt", path=str(there))["total"] == 1
    assert names(call(tools.file_search, "loop", path=str(there))) == ["loop"]


def test_grep(tools, there):
    told = call(tools.file_grep, r"\btwo\b", str(there), ignore_case=True)
    assert {os.path.basename(f["path"]) for f in told["files"]} == {"report.txt", "my report old.txt", "code.py", "code.rs"}
    assert call(tools.file_grep, "two", str(there), files="py", everything=True)["of_files"] == 2
    one = call(tools.file_grep, "two", str(there / "report.txt"), context=1)["files"][0]
    assert one["lines"] == [{"line": 2, "text": "two", "before": ["one"], "after": ["three", ""]}] or \
        one["lines"] == [{"line": 2, "text": "two", "before": ["one"], "after": ["three"]}]
    assert call(tools.file_grep, "two()", str(there), regex=False)["files"][0]["count"] == 1
    told = call(tools.file_grep, "o", str(there / "report.txt"), limit=1)
    assert told["files"][0]["count"] == 2 and len(told["files"][0]["lines"]) == 1
    assert "invalid regex" in call(tools.file_grep, "(", str(there))["error"]


def test_grep_utf16_and_line_ends(tools, tmp_path):
    (tmp_path / "wide.txt").write_bytes("a\r\nfind é\r\n".encode("utf-16"))
    line = call(tools.file_grep, "é$", str(tmp_path))["files"][0]["lines"][0]
    assert line == {"line": 2, "text": "find é"}


def test_read(tools, tmp_path):
    file = tmp_path / "a.txt"
    file.write_bytes(b"\r\n".join(b"line %d" % n for n in range(1, 11)) + b"\r\n")
    told = call(tools.file_read, str(file), first_line=3, lines=2)
    assert told["text"] == "line 3\nline 4" and told["lines"] == 10 and told["next_line"] == 5
    assert call(tools.file_read, str(file), tail=2)["text"] == "line 9\nline 10"
    told = call(tools.file_read, [str(file), str(tmp_path / "none")])
    assert told["files"][0]["lines"] == 10 and "FileNotFoundError" in told["files"][1]["error"]
    big = tmp_path / "big.log"
    big.write_bytes(b"".join(b"row %d\n" % n for n in range(1, 900001)))
    assert call(tools.file_read, str(big), tail=2)["text"] == "row 899999\nrow 900000"
    told = call(tools.file_read, str(big), first_line=500000, lines=2)
    assert told["text"] == "row 500000\nrow 500001" and told["next_line"] == 500002
    assert "whole path" in call(tools.file_read, "a.txt")["error"]


def test_long_text_goes_on_where_it_stopped(tools, tmp_path):
    file = tmp_path / "long.txt"
    file.write_text("\n".join(f"{n:05} " + "x" * 90 for n in range(1, 2001)))
    told = call(tools.file_read, str(file))
    assert told["cut"]
    assert call(tools.file_read, str(file), first_line=told["next_line"])["text"].startswith(f"{told['next_line']:05}")


def test_write_and_edit(tools, tmp_path):
    file = tmp_path / "new" / "a.txt"
    assert not call(tools.file_write, str(file), "one\ntwo\n")["was_there"]
    assert "FileExistsError" in call(tools.file_write, str(file), "x")["error"]
    call(tools.file_write, str(file), "three\n", mode="append")
    assert file.read_bytes() == b"one\ntwo\nthree\n"
    for text, encoding in (("één\r\ntwo\r\ntwo\r\n", "cp1252"), ("één\r\ntwo\r\ntwo\r\n", "utf-16"), ("één\r\ntwo\r\ntwo\r\n", "utf-8-sig")):
        file.write_bytes(text.encode(encoding))
        assert "2 times" in call(tools.file_edit, str(file), [{"old": "één", "new": "x"}, {"old": "two", "new": "x"}])["error"]
        assert file.read_bytes() == text.encode(encoding)
        assert call(tools.file_edit, str(file), [{"old": "één\ntwo", "new": "é\n\\1"}, {"old": "two", "new": "2", "all": True}])["changes"] == 2
        assert file.read_bytes() == "é\r\n\\1\r\n2\r\n".encode(encoding)
    assert os.listdir(file.parent) == ["a.txt"]


def test_copy_move_rename(tools, there):
    to = there / "to"
    a, b = str(there / "report.txt"), str(there / "sub")
    call(tools.file_manage, "copy", [a, b], str(to))
    assert (to / "report.txt").exists() and (to / "sub" / "deep" / "Résumé.docx").exists() and os.path.exists(a)
    assert "there already" in call(tools.file_manage, "move", [a], str(to))["error"] and os.path.exists(a)
    assert "itself" in call(tools.file_manage, "copy", b, b + "\\x\\")["error"]
    assert "itself" in call(tools.file_manage, "move", b, str(there / "sub" / "deep") + "\\")["error"]
    call(tools.file_manage, "rename", a, "REPORT.txt")
    assert "REPORT.txt" in os.listdir(there)
    call(tools.file_manage, "move", a, str(there / "x" / "moved.txt"))
    assert (there / "x" / "moved.txt").exists() and not os.path.exists(a)
    assert "whole drive" in call(tools.file_manage, "delete", os.path.splitdrive(a)[0] + "\\")["error"]
    assert "Nothing was done" in call(tools.file_manage, "delete", [b, str(there / "none")])["error"] and os.path.exists(b)


def test_delete_goes_to_the_bin(tools, there):
    file = there / "sub" / "code.py"
    assert call(tools.file_manage, "delete", str(file))["recycle_bin"] and not file.exists()
    new, old = there / "report.txt", there / "my report old.txt"
    call(tools.file_manage, "copy", str(new), str(old), overwrite=True)
    assert old.read_bytes() == new.read_bytes()


def test_rules(tools, there):
    from AutoCua.windows.safety import rules, state
    file = there / "report.txt"
    before = rules.path().read_bytes()
    try:
        state.write_json(rules.path(), {**rules.DEFAULT, "tools": {"files": "block"}})
        for told in (call(tools.file_manage, "delete", str(file)), call(tools.file_edit, str(file), [{"old": "one", "new": "1"}]),
                     call(tools.file_write, str(there / "n.txt"), "x")):
            assert "Refused" in told["error"]
        assert file.read_text() == "one\ntwo\nthree\n" and not (there / "n.txt").exists()
        assert call(tools.file_read, str(file))["ok"]
        state.write_json(rules.path(), rules.DEFAULT)
        assert "rules" in call(tools.file_write, str(rules.path()), "{}", mode="overwrite")["error"]
        assert "rules" in call(tools.file_manage, "rename", str(state.folder()), "x")["error"]
    finally:
        rules.path().write_bytes(before)
