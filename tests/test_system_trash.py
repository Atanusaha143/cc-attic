import errno
import os
import pwd
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from cc_attic import system_trash as module
from cc_attic.env import Env
from cc_attic.system_trash import SystemTrash

# Does what macOS's `trash -v` does, with its messages
COMMAND = """#!{python}
import os, sys
source = sys.argv[2]
if {fails}:
    sys.exit("# Error attempting to move " + source + " to the trash folder")
name = os.path.basename(source)
while os.path.lexists(os.path.join({folder!r}, name)):
    name += " 18-00-02-379"
os.rename(source, os.path.join({folder!r}, name))
if not {silent}:
    print('# Moved "' + source + '" to "' + os.path.join({folder!r}, name) + '"')
"""


@pytest.fixture(params=["mac", "linux"])
def home(home, request):
    home.mac = request.param == "mac"
    return home


@pytest.fixture
def mac(home):
    if not home.mac:
        pytest.skip("only on a Mac")
    return home


@pytest.fixture
def linux(home):
    if home.mac:
        pytest.skip("only on Linux")
    return home


def with_command(home, fails=False, silent=False, folder=None):
    folder = folder or home.env.trash_dir
    folder.mkdir(exist_ok=True)
    script = home.root.parent / "bin/trash"
    script.write_text(COMMAND.format(python=sys.executable, folder=str(folder), fails=fails, silent=silent))
    script.chmod(0o755)
    return SystemTrash(replace(home.env, trash_cmd=str(script)))


def ino(path):
    return os.lstat(path).st_ino


def put(trash, path):
    return trash.put(path, trash.plan(path))


def test_there_and_back(home):
    trash, p = SystemTrash(home.env), home.write_file("w/x.md", "hello")
    number = ino(p)
    place = put(trash, p)
    assert trash.where(place, number) == place
    assert not p.exists() and place.parent == home.env.trash_dir and place.read_text() == "hello"
    trash.take(place, p)
    assert p.read_text() == "hello" and home.binned() == {} and trash.where(place, number) is None


def test_two_things_with_the_same_name(home):
    trash = SystemTrash(home.env)
    places = [put(trash, home.write_file("w/x.md", text)) for text in ("1", "2")]
    assert [p.read_text() for p in places] == ["1", "2"]


def test_a_link_goes_and_its_target_stays(home):
    trash, target = SystemTrash(home.env), home.write_file("w/real/SKILL.md")
    link = home.link("w/link", target.parent)
    place = put(trash, link)
    assert target.exists() and not link.is_symlink() and place.is_symlink()


def test_something_else_with_that_name_is_not_ours(home):
    trash, p = SystemTrash(home.env), home.write_file("w/x.md")
    number = ino(p)
    place = put(trash, p)
    place.rename(home.at("w/taken-out"))
    place.write_text("somebody else's")
    assert trash.where(place, number) is None


def test_it_is_found_without_its_name(mac):
    home = mac
    trash, p = SystemTrash(home.env), home.write_file("w/x.md", "hello")
    number = ino(p)
    put(trash, p)
    assert trash.where(None, number).read_text() == "hello" and trash.where(None, 1) is None


def test_without_a_trash_folder_nothing_is_in_it(home):
    assert (
        SystemTrash(home.env).where(None, 1) is None
        and SystemTrash(home.env).where(home.env.trash_dir / "x", 1) is None
    )


def test_a_trash_that_may_not_be_listed(home, monkeypatch):
    """That's how it is in a terminal without Full Disk Access. What has a known name can still be reached."""
    trash, p = SystemTrash(home.env), home.write_file("w/x.md", "hello")
    number = ino(p)
    place = put(trash, p)

    def hidden(path):
        raise PermissionError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(module.os, "scandir", hidden)
    assert trash.where(place, number).read_text() == "hello" and trash.where(place.with_name("gone"), number) is None
    if home.mac:
        with pytest.raises(PermissionError):
            trash.where(None, number)


@pytest.mark.parametrize(
    "name", ["naïve 🎉.md", "-rf", "new\nline.md", " spaces ", "a" * 250, ".hidden", 'a "b" to "c"']
)
def test_odd_names(home, name):
    trash, p = SystemTrash(home.env), home.write_file("w/x")
    odd = p.rename(p.with_name(name))
    number = ino(odd)
    trash.take(trash.where(put(trash, odd), number), odd)
    assert odd.exists() and home.binned() == {}


def test_a_failed_move_leaves_it_where_it_was(home, monkeypatch):
    trash, p = SystemTrash(home.env), home.write_file("w/x.md")

    def fails(*args):
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(module.os, "rename", fails)
    with pytest.raises(OSError, match="Input/output"):
        put(trash, p)
    assert p.exists() and home.binned() == {}
    assert list(home.env.trash_dir.parent.glob("info/*")) == []


# the Mac's own command


@pytest.mark.parametrize("name", ["x.md", 'a "b" to "c".md', "new\nline.md", "naïve 🎉"])
def test_the_command_moves_it(mac, name):
    trash, p = with_command(mac), mac.write_file("w/x")
    odd = p.rename(p.with_name(name))
    mac.write_file(f".Trash/{name}", "was there before")
    number = ino(odd)
    assert trash.plan(odd) is None  # only the command knows which name it gets
    found = put(trash, odd)
    assert found.name != name and trash.where(found, number) and not odd.exists()


def test_when_the_command_does_not_say_where_it_is_looked_up(mac):
    trash, p = with_command(mac, silent=True), mac.write_file("w/x.md")
    number = ino(p)
    assert put(trash, p) == mac.env.trash_dir / "x.md" and trash.where(mac.env.trash_dir / "x.md", number)


def test_when_nobody_can_tell_the_name(mac, monkeypatch):
    trash, p = with_command(mac, silent=True), mac.write_file("w/x.md")

    def hidden(path):
        raise PermissionError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(module.os, "scandir", hidden)
    mac.write_file(".Trash/x.md", "was there before")
    assert put(trash, p) is None and not p.exists()


def test_the_command_may_use_another_trash_folder(mac):
    folder = mac.at("Library/Mobile Documents/.Trash")
    folder.mkdir(parents=True)
    trash, p = with_command(mac, folder=folder), mac.write_file("w/x.md", "hello")
    number = ino(p)
    place = put(trash, p)
    assert place == folder / "x.md" and trash.where(place, number) == place
    place.rename(folder / "renamed.md")
    assert trash.where(place, number) == folder / "renamed.md"


def test_the_command_fails(mac):
    trash, p = with_command(mac, fails=True), mac.write_file("w/x.md")
    with pytest.raises(OSError, match="macOS couldn't move it there"):
        put(trash, p)
    assert p.exists()


def test_the_command_hangs(mac, monkeypatch):
    trash, p = with_command(mac), mac.write_file("w/x.md")

    def hangs(args, **kwargs):
        raise module.subprocess.TimeoutExpired(args, 60)

    monkeypatch.setattr(module.subprocess, "run", hangs)
    with pytest.raises(OSError, match="macOS couldn't move it there"):
        put(trash, p)
    assert p.exists()


# how long things stay there


def test_the_days_come_from_finder(mac):
    assert SystemTrash(mac.env).days is None
    mac.finder_empties()
    assert SystemTrash(mac.env).days == 30
    mac.finder_empties(False)
    assert SystemTrash(mac.env).days is None
    mac.write_file("Library/Preferences/com.apple.finder.plist", "nonsense")
    assert SystemTrash(mac.env).days is None


def test_linux_has_no_days(linux):
    linux.finder_empties()
    assert SystemTrash(linux.env).days is None


# what other programs expect on Linux


def test_the_note_that_file_managers_read(linux):
    trash, p = SystemTrash(linux.env), linux.write_file("w/100% naïve.md")
    place = put(trash, p)
    note = linux.at(f".local/share/Trash/info/{place.name}.trashinfo")
    lines = note.read_text().splitlines()
    assert lines[0] == "[Trash Info]" and lines[1] == f"Path={linux.root}/w/100%25%20na%C3%AFve.md"
    assert lines[2].startswith("DeletionDate=20") and len(lines[2]) == len("DeletionDate=2026-12-31T12:00:00")
    trash.take(place, p)
    assert not note.exists()


# where it is


def test_where_the_trash_is(tmp_path, monkeypatch):
    own = Path(pwd.getpwuid(os.getuid()).pw_dir)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr("cc_attic.env.os.access", lambda path, mode: path == "/usr/bin/trash")
    real = Env.detect(environ={"HOME": str(own)})
    assert real.mac and real.trash_dir == own / ".Trash" and real.trash_cmd == "/usr/bin/trash"
    other = Env.detect(environ={"HOME": str(tmp_path)})  # the command would use the user's real Trash
    assert other.trash_dir == tmp_path / ".Trash" and other.trash_cmd is None
    assert Env.detect(home=own).trash_cmd is None
    monkeypatch.setattr(sys, "platform", "linux")
    linux = Env.detect(environ={"HOME": str(tmp_path)})
    assert not linux.mac and linux.trash_dir == tmp_path / ".local/share/Trash/files" and linux.trash_cmd is None
    moved = Env.detect(environ={"HOME": str(tmp_path), "XDG_DATA_HOME": "/data"})
    assert moved.trash_dir == Path("/data/Trash/files")


def test_on_linux_a_number_alone_proves_nothing(linux):
    """It may belong to something else by now, because Linux uses the numbers of deleted files again."""
    trash, p = SystemTrash(linux.env), linux.write_file("w/x.md")
    number = ino(p)
    place = put(trash, p)
    place.rename(place.with_name("somebody else's.md"))
    assert trash.where(place, number) is None and trash.where(None, number) is None


def test_two_planned_at_once_get_different_names(home):
    trash, paths = SystemTrash(home.env), [home.write_file(f"w/{n}/x.md") for n in (1, 2)]
    first = trash.plan(paths[0])
    assert first and trash.plan(paths[1], {first}) != first


def test_what_took_the_planned_name_meanwhile_is_not_overwritten(home):
    trash, p = SystemTrash(home.env), home.write_file("w/x.md", "1")
    planned = trash.plan(p)
    home.write_file(planned, "somebody else's")
    place = trash.put(p, planned)
    assert planned.read_text() == "somebody else's" and place != planned and place.read_text() == "1"
