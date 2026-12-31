import os

import pytest

from cc_attic.files import Unreadable, clean, disk_size, is_missing, read_json, read_jsonl


def test_clean_removes_terminal_codes():
    assert clean("a\x1b[31mred\x1b[0m\nb\x07") == "ared b"
    assert clean("\x1b]0;title\x07after") == "after"
    assert clean("safe\u202etxt.exe") == "safetxt.exe"


def test_clean_shortens_long_text():
    assert clean("word " * 100, limit=20) == "word word word word…"


def test_half_written_json_is_read_once_more(tmp_path, monkeypatch):
    p = tmp_path / "x.json"
    p.write_text('{"a": ')
    monkeypatch.setattr("time.sleep", lambda s: p.write_text('{"a": 1}'))
    assert read_json(p) == {"a": 1}


def test_invalid_json_raises_unreadable(tmp_path):
    p = tmp_path / "x.json"
    p.write_text("{")
    with pytest.raises(Unreadable):
        read_json(p)


def test_missing_json_is_empty(tmp_path):
    assert read_json(tmp_path / "none.json") == {}


def test_bad_lines_are_skipped(tmp_path):
    p = tmp_path / "x.jsonl"
    p.write_text('{"a":1}\nnot json\n[1]\n{"a":2}\n')
    assert [d["a"] for d in read_jsonl(p, lambda b: True)] == [1, 2]


def test_size_counts_hard_links_once_and_does_not_follow_links(tmp_path):
    (tmp_path / "in").mkdir()
    (tmp_path / "out.bin").write_bytes(b"x" * 100_000)
    (tmp_path / "in/a.bin").write_bytes(b"x" * 100_000)
    one = disk_size(tmp_path / "in")
    os.link(tmp_path / "in/a.bin", tmp_path / "in/b.bin")
    (tmp_path / "in/link").symlink_to(tmp_path / "out.bin")
    assert 100_000 <= one <= disk_size(tmp_path / "in") < one + 10_000


def test_size_is_unknown_when_a_folder_is_closed(tmp_path):
    closed = tmp_path / "in/closed"
    closed.mkdir(parents=True)
    closed.chmod(0)
    try:
        assert disk_size(tmp_path / "in") is None
    finally:
        closed.chmod(0o700)


def test_missing_present_and_cant_tell(tmp_path):
    assert is_missing(tmp_path) is False
    assert is_missing(tmp_path / "gone") is True
    assert is_missing(type(tmp_path)("/Volumes/Not Plugged In/app")) is None
    closed = tmp_path / "closed"
    closed.mkdir()
    closed.chmod(0)
    try:
        assert is_missing(closed / "app") is None
    finally:
        closed.chmod(0o700)


def test_size_of_a_single_file(tmp_path):
    (tmp_path / "x").write_bytes(b"x" * 9000)
    assert disk_size(tmp_path / "x") >= 9000
    assert disk_size(tmp_path / "nothing") is None
