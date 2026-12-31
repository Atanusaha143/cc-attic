import json
import os
from pathlib import Path

import pytest

from cc_attic.model import Kind
from cc_attic.scan.data import scan_data
from cc_attic.scan.projects import Missing, encode, scan_projects
from cc_attic.store import DEFAULTS
from cc_attic.usage import scan_usage
from tests.fakehome import DAY, NOW, ms, set_mtime


def scan(home):
    usage = scan_usage(home.env)
    return scan_data(home.env, usage, scan_projects(home.env, usage, DEFAULTS), DEFAULTS, NOW)


def kind(home, wanted):
    return {i.name: i for i in scan(home) if i.kind is wanted}


@pytest.fixture
def jobs_can_move(monkeypatch):
    monkeypatch.setattr("cc_attic.scan.data.JOBS_CAN_MOVE", True)


def test_versions_keep_current_previous_and_running(home):
    home.versions("2.1.9", "2.1.10", "2.1.11", "2.1.12", "2.1.13", current="2.1.12")
    home.running(pid=os.getpid(), sid="s", cwd="/w", version="2.1.9")
    assert {n: i.lock for n, i in kind(home, Kind.VERSION).items()} == {
        "2.1.9": "running now",
        "2.1.10": None,
        "2.1.11": "kept as the previous version",
        "2.1.12": "current version",
        "2.1.13": "newer than the current version",
    }


def test_versions_are_all_locked_when_the_current_one_is_unknown(home):
    home.versions("2.1.9", "2.1.10", current="2.1.10")
    home.env.claude_link.unlink()
    assert {i.lock for i in kind(home, Kind.VERSION).values()} == {"can't tell which version is in use"}


def test_job_contents(home):
    home.job("a", state="done", chat_copy_of="gone-session")
    home.job("b", state="blocked", files={"tmp/out.py": "x" * 9000})
    j = kind(home, Kind.JOB)
    assert j["a"].extra["last_copy"] and not j["a"].extra["only_copy"]
    assert "last copy of the chat it was started from" in j["a"].labels
    assert j["b"].extra["only_copy"] and j["b"].extra["own_files"] >= 9000
    assert j["b"].reason == f"waiting for you since {NOW - 60 * DAY:%b %-d}" and j["b"].use.last == NOW - 60 * DAY


def test_a_job_whose_chat_still_exists_is_not_the_last_copy(home):
    home.job("a", chat_copy_of=home.session("/w/a").stem)
    assert not kind(home, Kind.JOB)["a"].extra["last_copy"]


def test_job_locks(home, jobs_can_move):
    home.job("run", state="running", live=True)
    home.job("pin", pinned=True)
    home.job("wt", cwd=home.worktree(home.repo("w/a"), "w/a/.claude/worktrees/x"))
    home.job("old-wt", cwd=home.at("w/a/.claude/worktrees/deleted"))
    j = kind(home, Kind.JOB)
    assert j["run"].lock == "running now" and j["pin"].lock is None and j["pin"].extra["pinned"]
    assert "claude rm wt" in j["wt"].lock and j["old-wt"].lock is None


def test_jobs_stay_until_moving_them_has_been_tested(home):
    home.job("a")
    assert kind(home, Kind.JOB)["a"].lock == "not checked yet"


def test_unreadable_and_leftover_job_folders(home, jobs_can_move):
    (home.job("broken") / "state.json").write_text("{")
    home.write_file(home.claude / "jobs/rest/tmp/x")
    j = kind(home, Kind.JOB)
    assert j["broken"].lock == "its record can't be read" and j["rest"].lock is None
    assert j["rest"].extra["only_copy"]


def test_a_jobs_request_counts_as_private_text(home):
    home.job("a")
    item = kind(home, Kind.JOB)["a"]
    assert item.what == "do it" and item.what_from_prompt


def test_paste_is_only_listed_when_nothing_refers_to_it(home):
    home.paste("aaa", referenced=True, days_old=60)
    home.paste("bbb", referenced=False, days_old=60)
    home.paste("ccc", referenced=False, days_old=5)
    assert [p.name for p in kind(home, Kind.CACHE)["Pasted text"].extra["paths"]] == ["bbb.txt"]
    (home.claude / "history.jsonl").unlink()
    assert "Pasted text" not in kind(home, Kind.CACHE)


def test_old_shell_snapshots_and_telemetry(home):
    for name in ("shell-snapshots/old.sh", "telemetry/old.json"):
        set_mtime(home.write_file(home.claude / name), NOW - 40 * DAY)
    set_mtime(home.write_file(home.claude / "shell-snapshots/new.sh"), NOW - 10 * DAY)
    got = {n: [p.name for p in i.extra["paths"]] for n, i in kind(home, Kind.CACHE).items()}
    assert got == {"Shell snapshots": ["old.sh"], "Telemetry": ["old.json"]}


def test_a_shell_snapshot_that_an_open_chat_may_use_is_left_out(home):
    set_mtime(home.write_file(home.claude / "shell-snapshots/a.sh"), NOW - 40 * DAY)
    home.running(pid=os.getpid(), sid="s", cwd="/w")
    record = home.claude / f"sessions/{os.getpid()}.json"
    record.write_text(json.dumps(json.loads(record.read_text()) | {"startedAt": ms(NOW - 41 * DAY)}))
    assert kind(home, Kind.CACHE) == {}


def test_memory_left_behind_is_shown_and_locked(home):
    home.data_folder("-h-gone", memory=["a.md"])
    home.data_folder(encode(home.root), memory=["home.md"])
    home.data_folder(encode(home.repo("w/live")), memory=["b.md"])
    (item,) = kind(home, Kind.MEMORY).values()
    assert item.lock == "protected" and item.name == "project unknown"


def test_memory_names_its_project_when_that_is_on_record(home):
    home.session("/h/dead")
    home.data_folder(encode(Path("/h/dead")), memory=["a.md"])
    assert list(kind(home, Kind.MEMORY)) == ["/h/dead"]


def test_chats_of_missing_projects_leave_memory_out(home):
    path = home.session("/h/dead", prompt="make it")
    home.data_folder(encode(Path("/h/dead")), memory=["a.md"])
    home.claude_json(githubRepoPaths={"me/dead": ["/h/dead"]})
    (item,) = kind(home, Kind.ORPHAN_CHATS).values()
    assert item.extra["paths"] == [path] and item.extra["state"] is Missing.GONE and item.lock is None
    assert (item.name, item.what, item.what_from_prompt, item.use.count) == ("/h/dead", "make it", True, 1)


def test_chats_of_a_moved_project_say_where_it_went(home):
    home.session("/h/old/app", when=NOW - 50 * DAY)
    home.session(home.repo("w/app"), when=NOW)
    (item,) = kind(home, Kind.ORPHAN_CHATS).values()
    assert item.extra["state"] is Missing.MOVED and item.labels == ["looks moved to ~/w/app"]


def test_a_running_chat_of_a_missing_project_is_locked(home):
    home.running(pid=os.getpid(), sid=home.session("/h/dead").stem, cwd="/h/dead")
    assert kind(home, Kind.ORPHAN_CHATS)["/h/dead"].lock == "running now"


def test_desktop_app_data_is_for_information_only(home, monkeypatch):
    monkeypatch.setattr("sys.platform", "darwin")
    home.write_file("Library/Application Support/Claude/x")
    assert kind(home, Kind.CACHE)["Claude desktop app"].lock == "shown for information"


def test_a_forked_jobs_name_leaves_out_the_request(home):
    record = home.job("a") / "state.json"
    data = json.loads(record.read_text())
    record.write_text(json.dumps(data | {"name": "Fix login ⑂ my own words"}))
    assert list(kind(home, Kind.JOB)) == ["Fix login"]
    record.write_text(json.dumps(data | {"name": "⑂ my own words"}))
    assert list(kind(home, Kind.JOB)) == ["a"]


def test_memory_of_a_moved_project_says_where_it_went(home):
    home.session(home.at("old/app"), when=NOW - 50 * DAY)
    home.data_folder(encode(home.at("old/app")), memory=["a.md"])
    home.session(home.repo("w/app"), when=NOW)
    assert kind(home, Kind.MEMORY)["~/old/app"].labels == ["looks moved to ~/w/app"]
