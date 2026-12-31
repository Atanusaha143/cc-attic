import errno
import json
import os
import stat
from dataclasses import replace
from datetime import timedelta

import pytest

from cc_attic import system_trash
from cc_attic import trash as module
from cc_attic.model import Kind
from cc_attic.store import Store
from cc_attic.trash import Refused, Trash, guard, single_instance
from tests.fakehome import NOW, SECRET, tree_state

PLUGIN = {"do": "plugin", "id": "p@m", "scope": "user"}
SERVER = {"do": "mcp", "name": "db", "scope": "user", "config": {}}


class Clock:
    def __init__(self):
        self.now = NOW

    def add(self, days):
        self.now += timedelta(days=days)

    def __call__(self):
        return self.now


class Crash(BaseException):
    """The app or the computer stops at once: nothing gets to clean up."""


@pytest.fixture(params=["mac", "linux"])
def home(home, request):
    home.mac = request.param == "mac"
    return home


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def trash(home, clock):
    return Trash(home.env, Store(home.env), clock)


def left(home):
    """Everything in the Trash folder."""
    folder = home.at(".cc-attic/trash")
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


def server(trash, name="db", **more):
    """Settings of a server that was removed. Only cc-attic keeps those, so only it can forget them."""
    return trash.move(name, "mcp", [], only_copy=False, action=SERVER, **more)


def as_before(home, entry):
    """Makes it look as in the first versions, which kept the files themselves."""
    folder = home.at(".cc-attic/trash") / entry.id
    record = json.loads((folder / "entry.json").read_text())
    for number, row in enumerate(record["items"]):
        place = folder / f"files/{number}" / os.path.basename(row["src"])
        place.parent.mkdir(parents=True)
        os.rename(row.pop("place"), place)
        row.pop("ino")
        row["stored"] = f"files/{number}/{place.name}"
    record |= {"format": 1, "expires": (entry.removed + timedelta(days=30)).isoformat()}
    (folder / "entry.json").write_text(json.dumps(record))
    return folder


# moving and restoring


def test_move_and_restore_round_trip(home, trash):
    p = home.write_file("w/a/specs/x.md", "hello")
    e = trash.move("x", "doc", [p], only_copy=True)
    assert not p.exists() and home.binned()["x.md"].read_text() == "hello"
    assert [(i.src, i.size > 0) for i in e.items] == [(p, True)]
    assert trash.restore(e.id) == [p] and p.read_text() == "hello"
    assert trash.entries() == [] and left(home) == [] and home.binned() == {}


def test_a_folder_comes_back_exactly_as_it_was(home, trash):
    folder = home.repo("w/app", files={"a.txt": "1", "run.sh": "x"}, executable=["run.sh"])
    home.link("w/app/link", home.write_file("w/elsewhere.txt"))
    (folder / "empty").mkdir()
    before = tree_state(folder)
    e = trash.move("app", "project", [folder], only_copy=True, whole_project=folder)
    assert not folder.exists() and home.at("w/elsewhere.txt").exists()
    trash.restore(e.id)
    assert tree_state(folder) == before and (folder / "empty").is_dir() and (folder / "link").is_symlink()
    assert os.access(folder / "run.sh", os.X_OK)


def test_entries_are_read_back_newest_first(home, clock):
    first, second = home.write_file("w/a.md"), home.write_file("w/b.md")
    trash = Trash(home.env, Store(home.env), clock)
    trash.move("one", "doc", [first], only_copy=True)
    clock.add(days=1)
    trash.move("two", "cache", [second], only_copy=False, action=PLUGIN)
    found = Trash(home.env, Store(home.env), clock).entries()
    assert [(e.title, e.kind, e.only_copy, e.state) for e in found] == [
        ("two", "cache", False, "done"),
        ("one", "doc", True, "done"),
    ]
    assert found[0].action == PLUGIN
    assert found[0].expires is None and found[1].removed == NOW  # its file stays until the Trash is emptied


def test_restore_one_file_of_many(home, trash):
    a, b = home.write_file("w/a.md"), home.write_file("w/b.md")
    e = trash.move("two", "doc", [a, b], only_copy=True)
    trash.restore(e.id, [e.items[0].stored])
    assert a.exists() and not b.exists() and [i.src for i in trash.entries()[0].items] == [b]
    trash.restore(e.id)
    assert b.exists() and trash.entries() == []


@pytest.mark.parametrize(
    "name, second, third",
    [
        ("x.md", "x (restored).md", "x (restored 2).md"),
        (".hidden", ".hidden (restored)", ".hidden (restored 2)"),
        ("a.b.md", "a.b (restored).md", "a.b (restored 2).md"),
    ],
)
def test_restore_never_overwrites(home, trash, name, second, third):
    p = home.write_file(f"w/{name}", "old")
    e = trash.move("x", "doc", [p], only_copy=True)
    p.write_text("new")
    assert trash.restore(e.id) == [p.with_name(second)] and p.read_text() == "new"
    e = trash.move("x", "doc", [p], only_copy=True)
    p.write_text("newer")
    assert trash.restore(e.id) == [p.with_name(third)]


def test_restore_beside_a_dangling_link(home, trash):
    p = home.write_file("w/x.md", "old")
    e = trash.move("x", "doc", [p], only_copy=True)
    p.symlink_to(home.at("w/nowhere"))
    assert trash.restore(e.id) == [p.with_name("x (restored).md")] and p.is_symlink()


def test_restore_makes_the_folder_it_came_from_again(home, trash):
    p = home.write_file("w/deep/er/x.md", "hello")
    e = trash.move("x", "doc", [p], only_copy=True)
    p.parent.rmdir(), p.parent.parent.rmdir()
    assert trash.restore(e.id) == [p] and p.read_text() == "hello"


def test_a_restore_that_fails_keeps_the_rest_in_the_trash(home, trash):
    a, b = home.write_file("w/one/a.md"), home.write_file("w/two/b.md")
    e = trash.move("two", "doc", [a, b], only_copy=True)
    b.parent.rmdir()
    home.write_file("w/two", "a file where the folder was")
    with pytest.raises(Refused, match="b.md"):
        trash.restore(e.id)
    (entry,) = trash.entries()
    assert a.exists() and [i.src for i in entry.items] == [b] and entry.state == "done"


def test_a_link_is_moved_and_its_target_stays(home, trash):
    target = home.write_file("w/real/SKILL.md")
    link = home.link("w/link", target.parent)
    e = trash.move("l", "skill", [link], only_copy=False)
    assert target.exists() and not link.is_symlink()
    trash.delete(e.id)
    assert target.exists()


@pytest.mark.parametrize(
    "name", ["a [b].md", "naïve 🎉.md", b"bad\xff.md", "-rf", "new\nline.md", " spaces ", "a" * 200]
)
def test_odd_names_round_trip(home, clock, name):
    p = home.at("w") / os.fsdecode(name)
    p.parent.mkdir()
    try:
        p.write_bytes(b"same")
    except OSError:
        pytest.skip("this disk refuses the name")
    listed = os.listdir(p.parent)
    e = Trash(home.env, Store(home.env), clock).move("odd", "doc", [p], only_copy=True)
    assert os.listdir(p.parent) == []
    Trash(home.env, Store(home.env), clock).restore(e.id)
    assert os.listdir(p.parent) == listed and p.read_bytes() == b"same"


def test_two_files_with_the_same_name(home, trash):
    a, b = home.write_file("w/one/x.md", "1"), home.write_file("w/two/x.md", "2")
    e = trash.move("two", "doc", [a, b], only_copy=True)
    trash.restore(e.id)
    assert (a.read_text(), b.read_text()) == ("1", "2")


def test_a_file_inside_a_picked_folder_goes_with_it_once(home, trash):
    inner = home.write_file("w/out/deep/x.json", "1")
    e = trash.move("out", "output", [inner, home.at("w/out"), home.at("w/out")], only_copy=False)
    assert [i.src for i in e.items] == [home.at("w/out")]
    trash.restore(e.id)
    assert inner.read_text() == "1"


def test_nothing_moves_when_one_of_them_is_gone(home, trash):
    a = home.write_file("w/a.md")
    with pytest.raises(Refused, match="no longer there"):
        trash.move("x", "doc", [a, home.at("w/gone.md")], only_copy=True)
    assert a.exists() and left(home) == []


def test_nothing_to_move_is_refused_unless_there_is_an_action(home, trash):
    with pytest.raises(Refused):
        trash.move("x", "doc", [], only_copy=False)
    assert trash.move("p", "plugin", [], only_copy=False, action=PLUGIN).items == []


def test_the_trash_is_private(home, trash):
    trash.move("x", "doc", [home.write_file("w/a.md")], only_copy=True)
    for folder in (home.at(".cc-attic"), home.at(".cc-attic/trash"), *home.at(".cc-attic/trash").iterdir()):
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700, folder
    assert stat.S_IMODE(next(home.at(".cc-attic/trash").glob("*/entry.json")).stat().st_mode) == 0o600


# when something goes wrong halfway


def crash_at(monkeypatch, stop_at):
    """Stops everything at one point of a move of two files."""
    rename, write, done = os.rename, module.write_private, []

    def renaming(src, dst):
        if stop_at == "before_first_rename":
            raise Crash
        rename(src, dst)
        done.append(src)
        if len(done) == {"after_first_rename": 1, "after_last_rename": 2}.get(stop_at):
            raise Crash

    def writing(path, data):
        write(path, data)
        if stop_at == "after_record":
            raise Crash

    monkeypatch.setattr(module.os, "rename", renaming)
    monkeypatch.setattr(module, "write_private", writing)


@pytest.mark.parametrize("stop_at", ["after_record", "before_first_rename", "after_first_rename", "after_last_rename"])
def test_interrupted_move_is_undone_at_next_start(home, clock, stop_at):
    a, b = home.write_file("w/a.md", "1"), home.write_file("w/b.md", "2")
    with pytest.MonkeyPatch.context() as patch:
        crash_at(patch, stop_at)
        with pytest.raises(Crash):
            Trash(home.env, Store(home.env), clock).move("two", "doc", [a, b], only_copy=True)
    again = Trash(home.env, Store(home.env), clock)
    said = again.recover()
    assert (a.read_text(), b.read_text()) == ("1", "2")
    assert again.entries() == [] and left(home) == [] and len(said) == 1 and "two" in said[0]
    assert again.recover() == []


def test_undoing_an_interrupted_move_never_overwrites(home, clock):
    a, b = home.write_file("w/a.md", "1"), home.write_file("w/b.md", "2")
    with pytest.MonkeyPatch.context() as patch:
        crash_at(patch, "after_first_rename")
        with pytest.raises(Crash):
            Trash(home.env, Store(home.env), clock).move("two", "doc", [a, b], only_copy=True)
    a.write_text("made since then")
    Trash(home.env, Store(home.env), clock).recover()
    assert (a.read_text(), a.with_name("a (restored).md").read_text(), b.read_text()) == ("made since then", "1", "2")


@pytest.mark.parametrize("count", [1, 2])
def test_interrupted_restore_loses_nothing(home, clock, count):
    a, b = home.write_file("w/a.md", "1"), home.write_file("w/b.md", "2")
    trash = Trash(home.env, Store(home.env), clock)
    e = trash.move("two", "doc", [a, b], only_copy=True)
    with pytest.MonkeyPatch.context() as patch:
        crash_at(patch, "after_first_rename" if count == 1 else "after_last_rename")
        with pytest.raises(Crash):
            trash.restore(e.id)
    again = Trash(home.env, Store(home.env), clock)
    again.recover()
    assert a.read_text() == "1"
    assert [[i.src for i in e.items] for e in again.entries()] == ([[b]] if count == 1 else [])
    for entry in again.entries():
        again.restore(entry.id)
    assert b.read_text() == "2"


def test_interrupted_delete_is_finished(home, clock, monkeypatch):
    trash = Trash(home.env, Store(home.env), clock)
    e = trash.move("x", "cache", [home.write_file("w/a.md")], only_copy=False)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(module.shutil, "rmtree", lambda *a, **k: (_ for _ in ()).throw(Crash))
        with pytest.raises(Crash):
            trash.delete(e.id)
    again = Trash(home.env, Store(home.env), clock)
    assert again.entries()[0].state == "deleting"
    again.recover()
    assert left(home) == []


def test_a_move_that_fails_halfway_puts_everything_back(home, trash):
    a, b = home.write_file("w/a.md", "1"), home.write_file("w/locked/b.md", "2")
    b.parent.chmod(0o500)
    try:
        with pytest.raises(Refused, match="ermission"):
            trash.move("two", "doc", [a, b], only_copy=True)
    finally:
        b.parent.chmod(0o700)
    assert (a.read_text(), b.read_text()) == ("1", "2") and left(home) == []


def test_full_disk_while_writing_the_record_moves_nothing(home, trash, monkeypatch):
    p = home.write_file("w/a.md", "1")

    def full(*args):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(module, "write_private", full)
    with pytest.raises(Refused, match="No space left"):
        trash.move("x", "doc", [p], only_copy=True)
    assert p.read_text() == "1" and left(home) == []


def test_full_disk_at_the_end_puts_everything_back(home, trash, monkeypatch):
    p, write, calls = home.write_file("w/a.md", "1"), module.write_private, []

    def full(path, data):
        calls.append(path)
        if len(calls) > 1:
            raise OSError(errno.ENOSPC, "No space left on device")
        write(path, data)

    monkeypatch.setattr(module, "write_private", full)
    with pytest.raises(Refused):
        trash.move("x", "doc", [p], only_copy=True)
    assert p.read_text() == "1" and left(home) == []


def test_other_disk_is_refused_and_nothing_is_copied(home, trash, monkeypatch):
    p = home.write_file("w/a.md", "1")
    monkeypatch.setattr(module, "disk_of", lambda path: 1 if ".cc-attic" in str(path) else 2)
    with pytest.raises(Refused, match="different disk"):
        trash.move("x", "doc", [p], only_copy=True)
    assert p.read_text() == "1" and left(home) == []


def test_a_broken_record_is_reported_and_its_files_stay(home, trash):
    e = trash.move("x", "cache", [home.write_file("w/a.md", "1")], only_copy=False)
    folder = home.at(".cc-attic/trash") / e.id
    (folder / "entry.json").write_text("{half")
    assert trash.entries() == [] and trash.due() == []
    said = trash.recover()
    assert len(said) == 1 and e.id in said[0]
    assert home.binned()["a.md"].read_text() == "1"


@pytest.mark.parametrize(
    "change",
    [
        *({"stored": s} for s in ("../../../w/precious", "/etc/hosts", "files/../../x", "files/0", "", "bin/x")),
        *({"place": n} for n in ("../w/precious", "..", ".", "", "/etc/hosts", "/x/.Trash/../y", "/.Trash", 5)),
        *({"ino": n} for n in ("5", True, 1.5)),
    ],
)
def test_a_record_that_points_elsewhere_is_not_followed(home, trash, change):
    home.write_file("w/precious")
    e = trash.move("x", "cache", [home.write_file("w/a.md", "1")], only_copy=False)
    record = home.at(".cc-attic/trash") / e.id / "entry.json"
    data = json.loads(record.read_text())
    data["items"][0] |= change
    record.write_text(json.dumps(data))
    assert trash.entries() == []
    assert home.at("w/precious").exists()


# deleting


def test_delete_frees_space_and_removes_only_that_entry(home, trash):
    a = trash.move("a", "cache", [home.write_file("w/a.md", "x" * 9000)], only_copy=False)
    b = trash.move("b", "doc", [home.write_file("w/b.md")], only_copy=True)
    assert trash.delete(a.id) >= 9000
    assert left(home) == [b.id]


@pytest.mark.parametrize("name", ["..", ".", "", "../../w", "/", "nothing"])
def test_only_a_folder_in_the_trash_can_be_deleted(home, trash, name):
    home.write_file("w/a.md")
    entry = trash.move("b", "doc", [home.write_file("w/b.md")], only_copy=True)
    for change in (trash.delete, trash.restore, trash.forget):
        with pytest.raises(Refused):
            change(name)
    assert home.at("w/a.md").exists() and left(home) == [entry.id]


def test_an_entry_that_is_a_link_is_never_followed(home, trash):
    """Even when everything in it looks right."""
    e = trash.move("x", "cache", [home.write_file("w/a.md")], only_copy=False)
    folder = as_before(home, e)
    folder.rename(home.at("w/elsewhere"))
    folder.symlink_to(home.at("w/elsewhere"))
    assert trash.entries() == []
    for change in (trash.delete, trash.restore):
        with pytest.raises(Refused, match="no longer in the"):
            change(e.id)
    trash.recover()
    assert home.at("w/elsewhere/files/0/a.md").exists() and folder.is_symlink()


def test_read_only_folders_can_be_deleted(home, trash):
    folder = home.write_file("w/out/sub/a.json").parent
    folder.chmod(0o500)
    e = trash.move("out", "output", [home.at("w/out")], only_copy=False)
    trash.delete(e.id)
    assert left(home) == [] and home.binned() == {}


def test_links_inside_a_deleted_folder_are_not_followed(home, trash):
    precious = home.write_file("w/precious/a.md")
    home.write_file("w/out/x")
    home.link("w/out/link", precious.parent)
    trash.delete(trash.move("out", "output", [home.at("w/out")], only_copy=False).id)
    assert precious.exists()


def test_another_disk_inside_an_entry_is_not_deleted(home, trash, monkeypatch):
    home.write_file("w/out/mounted/a.md")
    e = trash.move("out", "output", [home.at("w/out")], only_copy=False)
    real = module.disk_of
    monkeypatch.setattr(module, "disk_of", lambda p: 99 if "mounted" in str(p) else real(p))
    with pytest.raises(Refused, match="different disk"):
        trash.delete(e.id)
    assert (home.binned()["out"] / "mounted/a.md").exists()
    assert trash.entries()[0].state == "done"


def test_a_delete_that_fails_can_be_tried_again(home, trash, monkeypatch):
    e = trash.move("x", "cache", [home.write_file("w/a.md")], only_copy=False)

    def fails(*args, **kwargs):
        raise PermissionError(errno.EACCES, "Permission denied")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(module.shutil, "rmtree", fails)
        with pytest.raises(Refused, match="Permission denied"):
            trash.delete(e.id)
    assert trash.entries()[0].state == "deleting"
    with pytest.raises(Refused, match="partly deleted"):
        trash.restore(e.id)
    trash.delete(e.id)
    assert left(home) == []


# time


def test_the_settings_of_a_server_are_forgotten_in_time(home, trash, clock):
    a, b = server(trash, "a"), server(trash, "b")
    trash.mark(b.id, "done", only_copy=True)  # it came back without all of its settings
    home.session(home.at("w/x"), when=NOW + timedelta(days=28))  # so the time in between really passed
    clock.add(days=29)
    assert trash.due() == []
    clock.add(days=2)
    assert [e.id for e in trash.due()] == [a.id]


def test_zero_days_never_expires(home, trash, clock):
    early = server(trash, "a")
    trash.store.set("trash_days", 0)
    assert server(trash, "b").expires is None
    clock.add(days=900)
    assert early.expires and trash.due() == []  # turned off means off, also for what was already there


def test_the_computer_keeps_the_time_for_files(home, trash, clock):
    """Whatever cc-attic's own period is, and even when they may be the only copy."""
    home.finder_empties()
    trash = Trash(home.env, trash.store, clock)
    trash.store.set("trash_days", 5)
    e = trash.move("a", "doc", [home.write_file("w/a")], only_copy=False)
    assert e.expires == trash.get(e.id).expires == (NOW + timedelta(days=30) if home.mac else None)
    home.session(home.at("w/x"), when=NOW + timedelta(days=40))
    clock.add(days=50)
    assert trash.due() == [] and trash.get(e.id).items


# what may never move


def protected(home):
    c = home.claude
    files = [
        ".claude.json", ".claude.json.backup", ".claude/settings.json", ".claude/settings.local.json",
        ".claude/CLAUDE.md",
        ".claude/history.jsonl", ".claude/keybindings.json", ".claude/hooks/x.sh", ".claude/.credentials.json",
        ".claude/projects/-w/memory/MEMORY.md", ".claude/skills/synced/a/b/SKILL.md", ".claude/jobs/pins.json",
        ".claude/plugins/installed_plugins.json", ".claude/plugins/cache/m/p/1/x", ".claude/unknown-thing/x",
        ".agents/.skill-lock.json", "w/app/.mcp.json", "w/app/CLAUDE.md", "w/app/CLAUDE.local.md",
        "w/app/.claude/settings.json", "w/app/.claude/hooks/x", "w/app/.claude/worktrees/x/y", "w/app/.git/config",
        ".managed-claude-code/CLAUDE.md", "loose.md", "Documents/x",
    ]  # fmt: skip
    for name in files:
        home.write_file(name)
    home.versions("1.0.0", current="1.0.0")
    Store(home.env).set("trash_days", 5)
    folders = [
        home.root, home.root.parent, c, c / "projects", c / "projects/-w", c / "projects/-w/memory", c / "skills",
        c / "skills/synced", c / "hooks", c / "plugins", c / "plugins/cache", home.at(".cc-attic"),
        home.at(".cc-attic/settings.json"), home.at("w/app/.claude"), home.at("w/app/.git"), home.at("w/app"),
        home.env.versions_dir, home.env.versions_dir / "1.0.0", home.env.claude_link, home.at("Documents"),
        home.at(".agents"), home.env.managed_dir,
    ]  # fmt: skip
    return [*map(home.at, files), *folders]


def test_protected_paths_are_refused(home, trash):
    for p in protected(home):
        before = tree_state(home.root)
        with pytest.raises(Refused):
            trash.move("x", "doc", [p], only_copy=False)
        assert tree_state(home.root) == before, p


def test_some_of_them_are_refused_as_a_whole_project_too(home, trash):
    protected(home)
    for p in (
        home.root,
        home.root.parent,
        home.claude,
        home.claude / "skills",
        home.at(".cc-attic"),
        home.at("Documents"),
    ):
        with pytest.raises(Refused):
            trash.move("x", "project", [p], only_copy=False, whole_project=p)
        assert p.exists()


def test_protected_paths_are_refused_by_another_spelling(home, trash):
    home.write_file(".claude/settings.json")
    around = home.at("w")
    around.mkdir()
    (around / "door").symlink_to(home.claude)
    for p in (around / "door/settings.json", around / ".." / ".claude/settings.json", home.root / "w/.."):
        with pytest.raises(Refused):
            trash.move("x", "doc", [p], only_copy=False)
    if home.at(".CLAUDE").exists():  # a disk that ignores upper and lower case
        with pytest.raises(Refused):
            trash.move("x", "doc", [home.at(".CLAUDE/SETTINGS.json")], only_copy=False)
    assert home.at(".claude/settings.json").exists()


def test_a_whole_project_does_not_open_the_door_for_others(home, trash):
    app = home.repo("w/app")
    other = home.repo("w/other")
    with pytest.raises(Refused):
        trash.move("x", "project", [app, other], only_copy=False, whole_project=app)
    assert app.exists() and other.exists()


def test_what_may_move(home):
    c = home.claude
    allowed = [
        ".claude/skills/x/SKILL.md", ".claude/agents/deep/x.md", ".claude/commands/x.md",
        ".claude/projects/-w/s1.jsonl",
        ".claude/projects/-w/s1/subagents/a.jsonl", ".claude/file-history/s1/x", ".claude/jobs/j1/state.json",
        ".claude/shell-snapshots/a.sh", ".claude/telemetry/a", ".claude/paste-cache/a.txt", ".claude/plugins/data/p/x",
        "w/app/specs/x.md", "w/app/graphify-out/g", "w/app/.claude/skills/s/SKILL.md", "w/app/.claude/rules/r.md",
    ]  # fmt: skip
    for name in allowed:
        home.write_file(name)
    home.versions("1.0.0", "1.0.1", current="1.0.1")
    app = home.repo("w/whole")
    for path in (
        c / "skills/x", c / "agents/deep/x.md", c / "commands/x.md", c / "projects/-w/s1.jsonl", c / "projects/-w/s1",
        c / "file-history/s1", c / "jobs/j1", c / "shell-snapshots/a.sh", c / "telemetry/a", c / "paste-cache/a.txt",
        c / "plugins/data/p", home.at("w/app/specs/x.md"), home.at("w/app/graphify-out"),
        home.at("w/app/.claude/skills/s"), home.at("w/app/.claude/rules/r.md"), home.env.versions_dir / "1.0.0",
    ):  # fmt: skip
        guard(path, home.env, None)
    guard(app, home.env, app)


# the log and the second window


def test_log_has_no_secrets(home, trash):
    action = {"do": "mcp", "name": "db", "scope": "user", "config": {"env": {"K": SECRET}}}
    e = trash.move("db", "mcp", [home.write_file("w/a.md")], only_copy=False, action=action)
    trash.delete(e.id)
    log = home.at(".cc-attic/log.jsonl").read_text()
    assert SECRET not in log
    assert [json.loads(line)["action"] for line in log.splitlines()] == ["move", "delete"]


def test_second_window_cannot_change_anything(home):
    with single_instance(home.env) as first, single_instance(home.env) as second:
        assert (first, second) == (True, False)
    with single_instance(home.env) as again:
        assert again


# every refusal has a reason of its own


def full_disk(monkeypatch):
    def full(*args):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(module, "write_private", full)


def test_reasons_for_places_that_hold_everything(home):
    for path in (home.root, home.root.parent):
        with pytest.raises(Refused, match="home folder"):
            guard(path, home.env, path)
    with pytest.raises(Refused, match="isn't a file or folder"):
        guard(home.root / "w/..", home.env, None)


def test_a_file_is_not_a_whole_project(home):
    path = home.write_file("w/file")
    with pytest.raises(Refused, match="isn't a folder"):
        guard(path, home.env, path)


def test_a_trash_that_cannot_be_written_to(home, trash):
    trash.move("x", "doc", [home.write_file("w/a.md")], only_copy=True)
    p = home.write_file("w/b.md")
    home.at(".cc-attic/trash").chmod(0o500)
    try:
        with pytest.raises(Refused, match="Permission denied"):
            trash.move("y", "doc", [p], only_copy=True)
    finally:
        home.at(".cc-attic/trash").chmod(0o700)
    assert p.exists()


def test_when_putting_back_fails_too_the_next_start_does_it(home, clock):
    a, b = home.write_file("w/a.md", "1"), home.write_file("w/b.md", "2")
    trash, rename, calls = Trash(home.env, Store(home.env), clock), os.rename, []

    def failing(src, dst):
        if str(src).endswith((".md", "/a.md")):
            calls.append(src)
            if len(calls) > 1:
                raise OSError(errno.EIO, "Input/output error")
        rename(src, dst)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(module.os, "rename", failing)
        with pytest.raises(Refused, match="next time cc-attic starts"):
            trash.move("two", "doc", [a, b], only_copy=True)
    assert not a.exists() and b.exists()
    trash.recover()
    assert (a.read_text(), b.read_text()) == ("1", "2") and left(home) == []


def test_a_full_disk_changes_nothing_in_the_trash(home, trash, monkeypatch):
    p = home.write_file("w/a.md")
    e = trash.move("x", "doc", [p], only_copy=True)
    before = tree_state(home.at(".cc-attic/trash"))
    full_disk(monkeypatch)
    for change in (trash.restore, lambda entry_id: trash.mark(entry_id, "restoring")):
        with pytest.raises(Refused, match="No space left"):
            change(e.id)
    assert tree_state(home.at(".cc-attic/trash")) == before and not p.exists()


def test_a_broken_record_can_be_neither_restored_nor_deleted(home, trash):
    e = trash.move("x", "cache", [home.write_file("w/a.md")], only_copy=False)
    (home.at(".cc-attic/trash") / e.id / "entry.json").write_text("{half")
    for change in (trash.restore, trash.delete):
        with pytest.raises(Refused, match="record can't be read"):
            change(e.id)
    assert home.binned()["a.md"].exists()


def test_an_entry_with_files_is_not_forgotten(home, trash):
    e = trash.move("x", "plugin", [home.write_file("w/a.md")], only_copy=False, action=PLUGIN)
    with pytest.raises(Refused, match="still holds files"):
        trash.forget(e.id)
    assert trash.entries()[0].items


# found by the independent review


def test_a_log_that_cannot_be_written_does_not_hide_a_move(home, trash):
    home.at(".cc-attic/log.jsonl").mkdir(parents=True)
    e = trash.move("x", "doc", [home.write_file("w/x.md")], only_copy=True)
    assert [i.id for i in trash.entries()] == [e.id]
    assert trash.restore(e.id) == [home.at("w/x.md")]


def test_a_longer_time_counts_for_what_is_already_there(home, trash):
    a = server(trash)
    trash.store.set("trash_days", 365)
    assert trash.get(a.id).expires == NOW + timedelta(days=365)
    trash.store.set("trash_days", 7)  # it was promised 30 days, and less time is only for what comes later
    assert trash.get(a.id).expires == NOW + timedelta(days=30)


# clocks that are wrong


def test_nothing_is_forgotten_unless_the_time_really_passed(home, trash, clock):
    a = server(trash)
    clock.add(365)  # wrong for one start: nothing else on this computer is that new
    assert trash.due() == []
    home.session(home.at("w/x"), when=clock())  # Claude Code runs with the same wrong clock
    assert trash.due() == []
    home.session(home.at("w/y"), when=NOW + timedelta(days=5))  # and it was used for some days before that
    assert trash.due() == []
    home.session(home.at("w/z"), when=NOW + timedelta(days=29))
    assert [e.id for e in trash.due()] == [a.id]


def test_what_was_removed_with_a_wrong_clock_stays(home, trash, clock):
    home.session(home.at("w/x"), when=NOW - timedelta(days=25))  # the newest chat, but nobody knows how old that is
    clock.add(-3000)
    server(trash)
    clock.add(3000 + 7)
    home.session(home.at("w/y"), when=NOW + timedelta(days=4))
    assert trash.due() == []


@pytest.mark.parametrize("text", ['{"trash_days": 0,}', '{"trash_days": "never"}', "[]"])
def test_nothing_is_forgotten_while_the_period_is_unknown(home, trash, clock, text):
    a = server(trash)
    home.session(home.at("w/x"), when=NOW + timedelta(days=29))
    clock.add(40)
    settings = home.write_file(".cc-attic/settings.json", text)
    again = Trash(home.env, Store(home.env), clock)
    assert again.due() == [] and settings.read_text() == text
    settings.unlink()
    assert [e.id for e in again.due()] == [a.id]


def test_a_period_set_in_another_window_counts(home, trash, clock):
    server(trash)
    home.session(home.at("w/x"), when=NOW + timedelta(days=29))
    clock.add(40)
    Store(home.env).set("trash_days", 365)
    assert trash.due() == []


def test_a_move_while_the_clock_is_behind_counts_from_the_newest_file(home, trash, clock):
    home.session(home.at("w/x"), when=NOW - timedelta(hours=1))
    clock.add(-3000)
    a = server(trash)
    assert a.removed == NOW - timedelta(hours=1)
    assert trash.get(a.id).expires == NOW - timedelta(hours=1) + timedelta(days=30)


# records and leftovers


@pytest.mark.parametrize(
    "change",
    [
        {"removed": "2026-12-31T12:00:00"}, {"expires": "2027-12-31T12:00:00"}, {"action": {"do": "later"}},
        {"action": {}}, {"action": {"do": "mcp", "name": 1}}, {"action": "x"},
    ],
)  # fmt: skip
def test_a_record_with_an_unknown_part_is_left_alone(home, trash, change):
    e = trash.move("a", "doc", [home.write_file("w/a")], only_copy=False)
    record = home.at(".cc-attic/trash") / e.id / "entry.json"
    record.write_text(json.dumps(json.loads(record.read_text()) | change))
    assert trash.entries() == [] and trash.due() == []
    assert len(trash.recover()) == 1 and home.binned()["a"].exists()


def test_files_that_finder_leaves_do_not_get_in_the_way(home, trash):
    e = trash.move("a", "doc", [home.write_file("w/a"), home.write_file("w/b")], only_copy=False)
    folder = as_before(home, e)
    for place in ("", "files", "files/0", "files/1"):
        home.write_file(folder / place / ".DS_Store")
    assert len(trash.restore(e.id)) == 2 and left(home) == []


def test_restoring_a_half_moved_entry_only_looks_at_what_is_there(home, trash, monkeypatch):
    paths = [home.write_file("w/a"), home.write_file("w/b")]
    real, calls = os.rename, []

    def fails(src, dst):
        calls.append(src)
        if len(calls) > 1:  # the second file can't be moved, and the first can't be put back
            raise OSError(errno.EIO, "I/O error")
        real(src, dst)

    monkeypatch.setattr(module.os, "rename", fails)
    with pytest.raises(Refused):
        trash.move("two", "doc", paths, only_copy=False)
    monkeypatch.setattr(module.os, "rename", real)
    (entry,) = trash.entries()
    trash.restore(entry.id)
    assert paths[0].exists() and paths[1].exists() and trash.entries() == [] and left(home) == []


def test_a_document_waits_for_its_project(home, trash):
    doc = trash.move("note", "doc", [home.write_file("w/app/docs/note.md")], only_copy=True)
    app = trash.move("app", "project", [home.at("w/app")], only_copy=True, whole_project=home.at("w/app"))
    with pytest.raises(Refused, match="restore app first, because this belongs in it"):
        trash.restore(doc.id)
    assert not home.at("w/app").exists() and trash.get(doc.id).state == "done"
    trash.restore(app.id), trash.restore(doc.id)
    assert home.at("w/app/docs/note.md").exists() and trash.entries() == []


def test_a_document_does_not_wait_for_a_project_that_is_partly_deleted(home, trash):
    doc = trash.move("note", "doc", [home.write_file("w/app/docs/note.md")], only_copy=True)
    app = trash.move("app", "project", [home.at("w/app")], only_copy=True, whole_project=home.at("w/app"))
    trash.mark(app.id, "deleting")  # and it can't be finished, because a file in it is locked
    trash.restore(doc.id)
    assert home.at("w/app/docs/note.md").exists() and [e.id for e in trash.entries()] == [app.id]


def test_a_record_that_was_half_written_does_not_get_in_the_way(home, trash):
    e = trash.move("a", "doc", [home.write_file("w/a")], only_copy=False)
    home.write_file(home.at(".cc-attic/trash") / e.id / ".entry.json.x1y2", "{")  # left by a crash
    trash.restore(e.id)
    assert left(home) == [] and home.at("w/a").exists()


def test_a_full_disk_can_be_emptied(home, trash, monkeypatch):
    e = trash.move("a", "doc", [home.write_file("w/a")], only_copy=False)
    full_disk(monkeypatch)
    trash.delete(e.id)
    assert left(home) == []


# what others do in the computer's Trash


def test_when_the_trash_was_emptied_nothing_is_listed(home, trash, clock):
    e = trash.move("two", "doc", [home.write_file("w/a.md"), home.write_file("w/b.md")], only_copy=True)
    for place in home.binned().values():
        place.unlink()
    assert trash.entries() == []
    for change in (trash.restore, trash.delete):
        with pytest.raises(Refused, match="no longer in the (Mac )?Trash"):
            change(e.id)
    assert trash.recover() == [] and left(home) == [e.id]
    clock.add(91)  # by then it isn't coming back
    assert trash.recover() == [] and left(home) == []


def test_what_shows_up_again_is_listed_again(home, trash):
    """It may only have been out of sight, for example in a folder that somebody made in the Trash."""
    p = home.write_file("w/a.md", "1")
    e = trash.move("a", "doc", [p], only_copy=True)
    place, away = home.binned()["a.md"], home.at("w/away")
    place.rename(away)
    assert trash.entries() == [] and trash.recover() == []
    away.rename(place)
    assert [i.id for i in trash.entries()] == [e.id] and trash.restore(e.id) == [p] and p.read_text() == "1"


def test_what_was_renamed_in_the_mac_trash_is_found(home, trash):
    if not home.mac:
        pytest.skip("a number on the disk says too little on Linux")
    p = home.write_file("w/a.md", "1")
    e = trash.move("a", "doc", [p], only_copy=True)
    home.binned()["a.md"].rename(home.env.trash_dir / "better name.md")
    assert trash.recover() == [] and trash.restore(e.id) == [p] and p.read_text() == "1"


def test_another_trash_folder_later_changes_nothing(home, trash, clock):
    """Such as a terminal with another XDG_DATA_HOME."""
    p = home.write_file("w/a.md", "1")
    e = trash.move("a", "doc", [p], only_copy=True)
    folder = home.at("other/.Trash" if home.mac else "other/Trash/files")
    other = Trash(replace(home.env, trash_dir=folder), Store(home.env), clock)
    assert other.recover() == [] and [i.id for i in other.entries()] == [e.id]
    assert other.restore(e.id) == [p] and home.binned() == {} and left(home) == []


def test_where_the_computer_puts_it_is_what_counts(home, trash, monkeypatch):
    """The Mac has more than one Trash folder, for example in iCloud Drive."""
    first, second = home.write_file("w/a.md", "1"), home.write_file("w/b.md", "2")
    folder = home.at("cloud/.Trash" if home.mac else "cloud/Trash/files")
    folder.mkdir(parents=True)

    def elsewhere(path, planned):
        os.rename(path, folder / path.name)
        return folder / path.name

    monkeypatch.setattr(trash.bin, "put", elsewhere)
    a, b = (trash.move(p.name, "doc", [p], only_copy=True) for p in (first, second))
    assert len(trash.entries()) == 2 and trash.restore(a.id) == [first] and first.read_text() == "1"
    trash.delete(b.id)
    assert list(folder.iterdir()) == [] and trash.entries() == []


def test_what_is_still_there_can_be_restored(home, trash):
    a, b = home.write_file("w/a.md", "1"), home.write_file("w/b.md", "2")
    e = trash.move("two", "doc", [a, b], only_copy=True)
    home.binned()["a.md"].unlink()
    (entry,) = trash.entries()
    assert [i.src for i in entry.items] == [b] and entry.gone == [a]
    assert trash.recover() == [] and trash.restore(e.id) == [b] and b.read_text() == "2" and left(home) == []


def test_what_finder_put_back_is_no_longer_listed(home, trash):
    p = home.write_file("w/a.md", "1")
    trash.move("a", "doc", [p], only_copy=True)
    home.binned()["a.md"].rename(p)
    assert trash.entries() == [] and trash.recover() == [] and left(home) == [] and p.read_text() == "1"


def test_something_else_with_the_same_name_is_left_alone(home, trash):
    e = trash.move("a", "doc", [home.write_file("w/a.md", "1")], only_copy=True)
    place = home.binned()["a.md"]
    place.rename(home.at("w/taken-out.md"))
    place.write_text("somebody else's")
    for change in (trash.restore, trash.delete):
        with pytest.raises(Refused):
            change(e.id)
    trash.recover()
    assert place.read_text() == "somebody else's" and not home.at("w/a.md").exists()


def test_deleting_leaves_everything_else_in_the_trash(home, trash):
    other = home.write_file(home.env.trash_dir / "holiday.jpg")
    e = trash.move("app", "project", [home.repo("w/app")], only_copy=False, whole_project=home.at("w/app"))
    assert trash.delete(e.id) > 0
    assert list(home.env.trash_dir.iterdir()) == [other] and left(home) == []


def hide(monkeypatch, home):
    """As in a terminal without access to the Mac's Trash: it can't be listed."""
    listing = os.scandir

    def hidden(path):
        if str(path) == str(home.env.trash_dir):
            raise PermissionError(errno.EPERM, "Operation not permitted")
        return listing(path)

    monkeypatch.setattr(system_trash.os, "scandir", hidden)


def test_without_access_to_the_trash_it_all_works(home, trash, monkeypatch):
    a, b = home.write_file("w/a.md", "1"), home.write_file("w/b.md", "2")
    first, second = (trash.move(p.name, "doc", [p], only_copy=True) for p in (a, b))
    hide(monkeypatch, home)
    assert trash.restore(first.id) == [a] and a.read_text() == "1"
    trash.delete(second.id)
    monkeypatch.undo()
    assert trash.entries() == [] and home.binned() == {} and left(home) == []


def test_interrupted_where_the_trash_cannot_be_looked_into(home, clock):
    """The computer stopped right after a move, before the name in the Trash was written down."""
    a, b = home.write_file("w/a.md", "1"), home.write_file("w/b.md", "2")
    if not home.mac:
        pytest.skip("on Linux the name is always known before")
    with pytest.MonkeyPatch.context() as patch:
        crash_at(patch, "after_first_rename")
        patch.setattr(system_trash.SystemTrash, "plan", lambda self, path, taken=(): None)  # only macOS knows it
        patch.setattr(
            system_trash.SystemTrash, "put", lambda self, path, plan: os.rename(path, self.folder / path.name)
        )
        home.env.trash_dir.mkdir()
        with pytest.raises(Crash):
            Trash(home.env, Store(home.env), clock).move("two", "doc", [a, b], only_copy=True)
    again = Trash(home.env, Store(home.env), clock)
    with pytest.MonkeyPatch.context() as patch:
        hide(patch, home)
        (said,) = again.recover()
        assert "a.md" in said and "Put Back" in said and b.exists() and left(home)
        assert [[i.src for i in e.items] for e in again.entries()] == [[a]]
    # the user puts it back, as the message says
    home.binned()["a.md"].rename(a)
    with pytest.MonkeyPatch.context() as patch:
        hide(patch, home)
        again.recover()
    assert left(home) == [] and (a.read_text(), b.read_text()) == ("1", "2")


def test_the_trash_itself_stays(home, trash):
    inside = home.write_file(home.env.trash_dir / "x/a.md")
    for path in (inside, inside.parent, home.env.trash_dir):
        with pytest.raises(Refused, match="in the (Mac )?Trash|holds the (Mac )?Trash"):
            trash.move("x", "project", [path], only_copy=False, whole_project=path)
    assert inside.exists()


# what an older version kept itself


def test_what_an_older_version_kept_stays_until_the_user_decides(home, trash, clock):
    a, b = home.write_file("w/a.md", "1"), home.write_file("w/b.md", "2")
    e = trash.move("two", "doc", [a, b], only_copy=False)
    as_before(home, e)
    home.session(home.at("w/x"), when=NOW + timedelta(days=40))
    clock.add(days=50)
    assert trash.due() == [] and trash.get(e.id).expires is None and trash.recover() == []
    trash.restore(e.id, ["files/0/a.md"])
    assert a.read_text() == "1" and [i.src for i in trash.get(e.id).items] == [b]
    trash.delete(e.id)
    assert left(home) == [] and not b.exists()


def test_files_that_were_deleted_by_hand_do_not_stop_the_others(home, trash):
    a, b = home.write_file("w/a.md", "1"), home.write_file("w/b.md", "2")
    e = trash.move("two", "doc", [a, b], only_copy=False)
    (as_before(home, e) / "files/0/a.md").unlink()
    assert trash.restore(e.id) == [b] and left(home) == [] and trash.entries() == []


# in words


def test_it_says_how_long_things_can_be_restored(home):
    def back(kind):
        return Trash(home.env, Store(home.env), lambda: NOW).way_back(kind)

    name = "the Mac Trash" if home.mac else "the Trash"
    assert back(Kind.DOC) == f"You can restore it until {name} is emptied."
    assert back(Kind.MCP) == "You can restore it for 30 days."
    home.finder_empties()
    Store(home.env).set("trash_days", 0)
    assert back(Kind.MCP) == "You can restore it at any time."
    if home.mac:
        assert back(Kind.DOC) == "You can restore it for 30 days. Then your Mac deletes it."


# found by the second independent review


def test_saved_data_in_the_trash_is_never_deleted_by_itself(home, trash, clock):
    home.finder_empties()
    trash = Trash(home.env, trash.store, clock)
    data = home.write_file(".claude/plugins/data/p-m/state.json", "saved").parent
    e = trash.move("p", "plugin", [data], only_copy=False, action=PLUGIN)
    home.session(home.at("w/x"), when=NOW + timedelta(days=29))
    clock.add(40)
    assert trash.due() == []
    place = home.binned()["p-m"]
    place.rename(home.at("deleted-by-the-computer"))
    assert [i.id for i in trash.due()] == [e.id]  # the computer deleted the data, so only the settings are left


def test_a_file_that_is_saved_again_during_the_move_is_not_lost(home, trash, monkeypatch):
    """Editors replace the file, so it has another number from then on."""
    a, b = home.write_file("w/a.md", "1"), home.write_file("w/b.md", "2")
    put = trash.bin.put

    def slowly(path, planned):
        if path == a:
            home.write_file("w/new", "newer").rename(b)
        return put(path, planned)

    monkeypatch.setattr(trash.bin, "put", slowly)
    e = trash.move("two", "doc", [a, b], only_copy=True)
    assert len(trash.get(e.id).items) == 2 and trash.restore(e.id) == [a, b] and b.read_text() == "newer"


def test_recovering_says_what_is_no_longer_there(home, clock):
    a, b = home.write_file("w/a.md", "1"), home.write_file("w/b.md", "2")
    with pytest.MonkeyPatch.context() as patch:
        crash_at(patch, "after_last_rename")
        with pytest.raises(Crash):
            Trash(home.env, Store(home.env), clock).move("two", "doc", [a, b], only_copy=True)
    home.binned()["a.md"].unlink()
    (said,) = Trash(home.env, Store(home.env), clock).recover()
    assert "a.md was no longer in" in said and "b.md" not in said and b.read_text() == "2"


def test_a_full_disk_while_deleting_loses_track_of_nothing(home, trash, monkeypatch):
    p = home.write_file("w/a.md", "1")
    e = trash.move("a", "doc", [p], only_copy=True)
    with pytest.MonkeyPatch.context() as patch:
        full_disk(patch)
        patch.setattr(module.shutil, "rmtree", lambda *a, **k: (_ for _ in ()).throw(Crash))
        with pytest.raises(Crash):
            trash.delete(e.id)
    (entry,) = trash.entries()
    assert home.binned() == {} and entry.id == e.id and entry.kept and entry.expires is None
    trash.recover()
    assert trash.restore(e.id) == [p] and p.read_text() == "1" and left(home) == []


def test_a_delete_that_did_not_start_changes_nothing(home, trash, monkeypatch):
    p = home.write_file("w/a.md", "1")
    e = trash.move("a", "doc", [p], only_copy=True)

    def fails(*args):
        raise PermissionError(errno.EACCES, "Permission denied")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(module.os, "rename", fails)
        with pytest.raises(Refused, match="Permission denied"):
            trash.delete(e.id)
    assert trash.get(e.id).state == "done" and trash.recover() == []
    assert trash.restore(e.id) == [p] and p.read_text() == "1"


def test_moving_many_files_writes_the_note_only_twice(home, trash, monkeypatch):
    write, calls = module.write_private, []
    monkeypatch.setattr(module, "write_private", lambda *args: (calls.append(1), write(*args)))
    trash.move("many", "doc", [home.write_file(f"w/{n}.md") for n in range(20)], only_copy=False)
    assert len(calls) == 2


def test_recovering_a_finished_restore_does_not_say_that_something_is_left(home, clock):
    p = home.write_file("w/a.md", "1")
    trash = Trash(home.env, Store(home.env), clock)
    e = trash.move("a", "doc", [p], only_copy=True)
    with pytest.MonkeyPatch.context() as patch:
        crash_at(patch, "after_first_rename")
        with pytest.raises(Crash):
            trash.restore(e.id)
    (said,) = trash.recover()
    assert "still in the Trash" not in said and p.exists() and left(home) == []


def test_an_interrupted_move_of_an_older_version_leaves_no_note(home, trash):
    p = home.write_file("w/a.md", "1")
    folder = as_before(home, trash.move("a", "doc", [p], only_copy=True))
    record = json.loads((folder / "entry.json").read_text())
    (folder / "entry.json").write_text(json.dumps(record | {"state": "moving"}))
    (folder / "files/0/a.md").rename(p)  # it was stopped right after putting it back
    (said,) = trash.recover()
    assert "no longer" not in said and left(home) == [] and p.read_text() == "1"


def test_a_file_that_is_saved_again_is_known_before_it_goes(home, clock):
    a, b = home.write_file("w/a.md", "1"), home.write_file("w/b.md", "2")
    trash = Trash(home.env, Store(home.env), clock)
    put = trash.bin.put

    def slowly(path, planned):
        if path == a:
            home.write_file("w/new", "newer").rename(b)
        place = put(path, planned)
        if path == b:
            raise Crash
        return place

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(trash.bin, "put", slowly)
        with pytest.raises(Crash):
            trash.move("two", "doc", [a, b], only_copy=True)
    (said,) = Trash(home.env, Store(home.env), clock).recover()
    assert "no longer" not in said and (a.read_text(), b.read_text()) == ("1", "newer")


def test_what_is_out_of_sight_stays_in_the_note(home, trash):
    paths = [home.write_file(f"w/{n}.md", n) for n in "abc"]
    e = trash.move("three", "doc", paths, only_copy=True)
    place, away = home.binned()["a.md"], home.at("w/away")
    place.rename(away)
    trash.restore(e.id, ["bin/1"])
    away.rename(place)
    assert [i.src.name for i in trash.get(e.id).items] == ["c.md", "a.md"]


def test_a_note_never_leads_to_something_outside_the_trash(home, trash):
    precious = home.write_file("w/precious.md", "mine")
    e = trash.move("a", "doc", [home.write_file("w/a.md")], only_copy=False)
    path = home.at(".cc-attic/trash") / e.id / "entry.json"
    record = json.loads(path.read_text())
    record["items"][0] |= {"place": str(precious), "ino": os.lstat(precious).st_ino}
    path.write_text(json.dumps(record))
    for change in (trash.delete, trash.restore):
        with pytest.raises(Refused, match="can't be read"):
            change(e.id)
    trash.recover()
    assert precious.read_text() == "mine"
