"""Moves things to the computer's own Trash, and back. Only this, removal.py and plugin_ops.py change anything.

For each move there is an entry in ~/.cc-attic/trash that says what went and where it came from. It also holds what
isn't a file, such as the settings of a server, and the files that older versions kept there themselves. Things are
only ever renamed, never copied. What is going to happen is written down first, so that a move that was interrupted can
be put right at the next start."""

from __future__ import annotations

import contextlib
import errno
import fcntl
import os
import re
import secrets
import shutil
import stat
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from cc_attic.env import Env
from cc_attic.facts import plural
from cc_attic.files import Unreadable, clean, disk_size, identity, read_dict, walk
from cc_attic.model import BY_COMMAND
from cc_attic.scan.projects import STANDARD
from cc_attic.store import Store, private_folder, write_private
from cc_attic.system_trash import SystemTrash, is_trashed, number

_RECORD = "entry.json"
_ID = re.compile(r"\d{8}T\d{6}-[0-9a-f]{4}")
_STORED = re.compile(r"files/\d+/[^/]+", re.DOTALL)  # kept by cc-attic itself
_OUT = re.compile(r"bin/\d+")  # in the computer's Trash
_STATES = ("moving", "done", "restoring", "deleting")
_ACTIONS = {"plugin": ("id", "scope"), "mcp": ("name", "scope"), "marketplace": ("name",)}  # with what each needs
_FULL = (errno.ENOSPC, errno.EDQUOT)
_KEEP = timedelta(days=90)  # how long to remember what is no longer in the Trash. It may only be out of sight
_NEVER = ("claude.md", "claude.local.md", ".mcp.json", ".git")


UNFINISHED = "the claude command is still working on it. Open cc-attic again in a moment"


class Refused(Exception):
    """It wasn't done. The text tells the user why."""


class Unsure(Refused):
    """Nobody can tell whether it was done. What is written down stays, so that the next start can find out."""


@dataclass
class Moved:
    src: Path
    stored: str  # where it is inside the entry's folder, or bin/0, bin/1 and so on for what is in the computer's Trash
    size: int
    place: Path | None = None  # where the computer's Trash has it, when that is known
    ino: int | None = None  # its number on the disk, by which it's recognised there

    @property
    def at_home(self) -> bool:
        """Whether it is where it came from: it never left, or somebody put it back."""
        return self.ino is not None and (identity(self.src) or (0, 0))[1] == self.ino


@dataclass
class Entry:
    id: str
    title: str
    kind: str
    removed: datetime
    expires: datetime | None
    only_copy: bool
    items: list[Moved] = field(default_factory=list)
    action: dict[str, Any] | None = None  # how to put back what isn't a file, such as a plugin
    state: str = "done"
    missing: list[Moved] = field(default_factory=list)  # what is no longer in the Trash
    kept: bool = False  # whether cc-attic holds any of the files itself

    @property
    def size(self) -> int:
        return sum(i.size for i in self.items)

    @property
    def gone(self) -> list[Path]:
        return [i.src for i in self.missing]

    @property
    def lost(self) -> list[Path]:
        """What is neither in the Trash nor back in its place, for example because the Trash was emptied."""
        return [i.src for i in self.missing if i.ino is not None and not i.at_home]


def _moved(row: dict[str, Any]) -> Moved:
    """Raises ValueError unless it is in the entry's folder or directly in a Trash of the computer."""
    place = None if row.get("place") is None else Path(row["place"])
    item = Moved(Path(row["src"]), row["stored"], int(row["size"]), place, row.get("ino"))
    if item.ino is None:
        good = _STORED.fullmatch(item.stored) and Path(item.stored).name not in (".", "..") and place is None
    else:
        good = _OUT.fullmatch(item.stored) and type(item.ino) is int and (place is None or is_trashed(place))
    if not good or not item.src.is_absolute():
        raise ValueError
    return item


# what may be moved


def disk_of(path: Path) -> int:
    return os.lstat(path).st_dev


def _in_claude(parts: tuple[str, ...]) -> bool:
    """What Claude Code can do without. Everything it isn't known to do without stays."""
    match parts:
        case ("skills", name):
            return name != "synced" and not name.startswith(".")
        case ("agents" | "commands", _, *_):
            return True
        case ("projects", _, name):
            return name != "memory" and not name.startswith(".")
        case ("file-history" | "jobs" | "shell-snapshots" | "telemetry" | "paste-cache", name):
            return name != "pins.json" and not name.startswith(".")
        case ("plugins", "data", _):
            return True
    return False


def _in_project_setup(parts: tuple[str, ...]) -> bool:
    return len(parts) > 1 and parts[0] in ("skills", "agents", "commands", "rules")


def guard(path: Path, env: Env, whole_project: Path | None) -> None:
    """Raises Refused for anything that must stay where it is. Folders are compared as the disk knows them, so another
    spelling or a link makes no difference."""
    if path.name in ("", ".", ".."):
        raise Refused(f"{path} isn't a file or folder")
    real = Path(os.path.realpath(path.parent)) / path.name
    here = identity(real)
    if here is None:
        raise Refused(f"{path.name} is no longer there")
    above = {identity(p): p for p in real.parents}

    def holds(place: Path) -> bool:
        there = Path(os.path.realpath(place))
        return here in {identity(p) for p in (there, *there.parents)} or there.is_relative_to(real)

    def inside(place: Path) -> tuple[str, ...] | None:
        found = above.get(identity(Path(os.path.realpath(place))) or (0, 0))
        return tuple(part.lower() for part in real.relative_to(found).parts) if found else None

    if holds(env.home):
        raise Refused("it holds your home folder")
    if holds(env.attic_dir) or inside(env.attic_dir) is not None:
        raise Refused("it belongs to cc-attic itself")
    if inside(env.trash_dir) is not None:
        raise Refused("it's in the Trash already")
    if holds(env.trash_dir):
        raise Refused("it holds the Trash")
    for place in (env.claude_dir, env.agents_dir, env.managed_dir, env.versions_dir):
        if holds(place):
            raise Refused("Claude Code needs it")
    if inside(env.agents_dir) is not None or inside(env.managed_dir) is not None:
        raise Refused("Claude Code needs it")
    in_versions = inside(env.versions_dir)
    if (
        here == identity(env.claude_link)
        or holds(env.claude_link)
        or (in_versions is not None and len(in_versions) != 1)
    ):
        raise Refused("Claude Code needs it")
    in_claude = inside(env.claude_dir)
    home = Path(os.path.realpath(env.home))
    standard = {identity(home / name) for name in STANDARD}
    if whole_project is not None and path == whole_project:
        if in_claude is not None or in_versions is not None:
            raise Refused("Claude Code needs it")
        if here in standard:
            raise Refused("it's one of your standard folders")
        if not stat.S_ISDIR(os.lstat(real).st_mode):
            raise Refused("it isn't a folder")
        return
    if in_claude is not None:
        if not _in_claude(in_claude):
            raise Refused("it's protected")
        return
    if in_versions is not None:
        return
    lower = [part.lower() for part in real.parts]
    if lower[-1] in _NEVER or lower[-1].startswith(".claude.json") or ".git" in lower:
        raise Refused("it's protected")
    if ".claude" in lower:
        after = tuple(lower[len(lower) - lower[::-1].index(".claude") :])
        if not _in_project_setup(after):
            raise Refused("it's protected")
    if (real / ".git").exists() and not real.is_symlink():
        raise Refused("it's a whole project")
    if identity(real.parent) in standard | {identity(home)}:
        raise Refused("it isn't part of a project")


def examine(paths: Sequence[Path], env: Env, whole_project: Path | None = None) -> None:
    """Raises Refused when any of these can't go to the Trash."""
    for path in paths:
        guard(path, env, whole_project)
    disk = disk_of(private_folder(env.attic_dir / "trash"))
    there = next(p for p in (env.trash_dir, *env.trash_dir.parents) if p.exists())
    if any(disk_of(p) != disk or disk_of(p.parent.resolve()) != disk for p in (*paths, there)):
        raise Refused("it is on a different disk from the Trash")


# one window at a time


@contextlib.contextmanager
def single_instance(env: Env) -> Iterator[bool]:
    """Holds the right to change things. False when another window has it. The system lets go of it after a crash."""
    private_folder(env.attic_dir)
    handle = os.open(env.attic_dir / "lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
        else:
            yield True
    finally:
        os.close(handle)


def _reason(error: OSError | Refused) -> str:
    return str(error) if isinstance(error, Refused) else error.strerror or type(error).__name__


def _free_place(path: Path) -> Path:
    """The path itself, or one next to it when something is there by now."""
    if not os.path.lexists(path):
        return path
    stem, suffix = (path.stem, path.suffix) if path.stem else (path.name, "")
    number = 1
    while os.path.lexists(place := path.with_name(f"{stem} (restored{f' {number}' if number > 1 else ''}){suffix}")):
        number += 1
    return place


def _folders(top: Path) -> list[Path]:
    """The folder and all folders in it, without following links."""
    if top.is_symlink() or not top.is_dir():
        return []
    return [top, *(Path(e.path) for e in walk(top) if e.is_dir(follow_symlinks=False))]


def _remove_empty(folder: Path) -> None:
    """Fails when anything is in it, apart from what Finder leaves behind when somebody looks into a folder."""
    (folder / ".DS_Store").unlink(missing_ok=True)
    folder.rmdir()


def _is_action(value: Any) -> bool:
    return isinstance(value, dict) and all(isinstance(value.get(k), str) for k in _ACTIONS[value["do"]])


class Trash:
    def __init__(self, env: Env, store: Store, now: Callable[[], datetime]) -> None:
        self.env, self.store, self._now = env, store, now
        self._dir = env.attic_dir / "trash"
        self.bin = SystemTrash(env)

    def way_back(self, kind: str) -> str:
        """How long something of this kind can be restored."""
        if kind in BY_COMMAND:
            days = self.store.settings["trash_days"]
            return f"You can restore it for {plural(days, 'day')}." if days else "You can restore it at any time."
        if self.bin.days:
            return f"You can restore it for {self.bin.days} days. Then your Mac deletes it."
        return f"You can restore it until {self.bin.name} is emptied."

    @property
    def _no_longer(self) -> str:
        return f"it is no longer in {self.bin.name}"

    def no_longer(self, paths: Sequence[Path]) -> str:
        """Names what can't be restored any more."""
        names = ", ".join(clean(p.name) for p in paths[:3])
        more = f" and {len(paths) - 3} more" if len(paths) > 3 else ""
        return f"{names}{more} {'was' if len(paths) == 1 else 'were'} no longer in {self.bin.name}" if paths else ""

    # records

    def _folder(self, entry_id: str) -> Path:
        """The entry's folder, when it really is one inside the Trash."""
        folder = self._dir / entry_id
        if not _ID.fullmatch(entry_id) or folder.is_symlink() or not folder.is_dir():
            raise Refused(self._no_longer)
        return folder

    def _write(self, entry: Entry) -> None:
        record = {
            "format": 2,
            "title": entry.title,
            "kind": entry.kind,
            "removed": entry.removed.isoformat(),
            "expires": entry.expires.isoformat() if entry.expires else None,
            "only_copy": entry.only_copy,
            "items": [
                {"src": str(i.src), "stored": i.stored, "size": i.size}
                | ({} if i.ino is None else {"place": str(i.place) if i.place else None, "ino": i.ino})
                for i in (*entry.items, *entry.missing)
            ],
            "action": entry.action,
            "state": entry.state,
        }
        write_private(self._dir / entry.id / _RECORD, record)

    def _read(self, entry_id: str) -> Entry:
        """Raises Unreadable when any part of the record isn't what this app writes."""
        row = read_dict(self._folder(entry_id) / _RECORD)
        try:
            items = [_moved(i) for i in row["items"]]
            if row["format"] not in (1, 2) or row["state"] not in _STATES:
                raise ValueError
            removed = datetime.fromisoformat(row["removed"])
            expires = datetime.fromisoformat(row["expires"]) if row["expires"] else None
            action = row["action"]
            if removed.tzinfo is None or (expires and expires.tzinfo is None):
                raise ValueError
            if action is not None and not _is_action(action):
                raise ValueError
            only_copy = row["only_copy"] is not False  # anything unclear is never deleted by itself
            entry = Entry(
                entry_id, str(row["title"]), str(row["kind"]), removed, expires, only_copy, items, action, row["state"]
            )
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise Unreadable(f"{entry_id}: {type(error).__name__}") from error
        entry.items = []
        for item in items:
            try:
                place = self._where(entry_id, item)
            except (Refused, OSError):  # nobody can tell, so it counts as there
                place = item.place or item.src
            (entry.items if place else entry.missing).append(item)
            entry.kept |= place is not None and place.is_relative_to(self._dir)
        entry.expires = self._ends(entry)
        return entry

    def _ends(self, entry: Entry) -> datetime | None:
        """When it's deleted. The computer does that for files, and cc-attic for the settings that it keeps."""
        if entry.kept:  # by an older version, or because deleting it failed: it stays until the user decides
            return None
        by_itself = entry.removed + timedelta(days=self.bin.days) if self.bin.days else None
        if entry.action is None:
            return by_itself
        if entry.items and entry.expires:  # the settings of a plugin stay as long as its saved data is there
            return max(entry.expires, by_itself) if by_itself else None
        days = self.store.settings["trash_days"]  # more time counts for everything, less only for what comes later
        return max(entry.expires, entry.removed + timedelta(days=days)) if entry.expires and days else entry.expires

    def _where(self, entry_id: str, item: Moved) -> Path | None:
        """Where it is now, or None when it's no longer in the Trash. Raises Refused or OSError when nobody can tell."""
        if item.ino is None:
            place = self._folder(entry_id) / item.stored
            return place if os.path.lexists(place) else None
        inside = self._inside(entry_id, item)
        if (identity(inside) or (0, 0))[1] == item.ino:
            return inside  # deleting it was interrupted
        if item.at_home:
            return None
        try:
            return self.bin.where(item.place, item.ino)
        except PermissionError as error:
            raise Refused(
                f"{clean(item.src.name)} is in {self.bin.name}, but this terminal may not look into it. Open it in "
                "Finder, and choose Put Back"
            ) from error

    def _inside(self, entry_id: str, item: Moved) -> Path:
        """Where something goes in the entry's own folder before it's deleted."""
        return self._dir / entry_id / "files" / item.stored.removeprefix("bin/") / item.src.name

    def _take(self, entry_id: str, item: Moved, to: Path) -> None:
        """Moves it out of the Trash."""
        place = self._where(entry_id, item)
        if place is None:
            raise FileNotFoundError(errno.ENOENT, self._no_longer)
        if place.is_relative_to(self._dir):
            os.rename(place, to)
        else:
            self.bin.take(place, to)

    def _ids(self) -> list[str]:
        try:
            names = sorted(os.listdir(self._dir), reverse=True)
        except OSError:
            return []
        return [n for n in names if _ID.fullmatch(n) and not (self._dir / n).is_symlink() and (self._dir / n).is_dir()]

    def entries(self) -> list[Entry]:
        """Everything in the Trash, newest first. What can't be read is left out, and stays."""
        found = []
        for entry_id in self._ids():
            try:
                entry = self._read(entry_id)
            except (Unreadable, Refused):
                continue
            if not self._is_over(entry):
                found.append(entry)
        return found

    def _is_over(self, entry: Entry) -> bool:
        """Whether nothing is left of it, because the computer's Trash was emptied or somebody put it back."""
        return entry.state == "done" and not entry.items and entry.action is None

    def get(self, entry_id: str) -> Entry:
        try:
            entry = self._read(entry_id)
        except Unreadable as error:
            raise Refused("its record can't be read") from error
        if self._is_over(entry):
            raise Refused(self._no_longer)
        return entry

    def _clear(self, folder: Path) -> None:
        """Takes away an entry that holds nothing any more. Only empty folders go, so a mistake here can't delete."""
        files = folder / "files"
        if files.is_dir():
            for place in [p for p in files.iterdir() if p.is_dir() and not p.is_symlink()]:
                _remove_empty(place)
            _remove_empty(files)
        for record in (folder / _RECORD, *folder.glob(f".{_RECORD}.*")):  # the others were left by a crash
            record.unlink(missing_ok=True)
        _remove_empty(folder)

    # moving

    def _outermost(self, paths: Sequence[Path]) -> list[Path]:
        """Each path once, without those that go along inside another one."""
        chosen = list(dict.fromkeys(paths))
        return [p for p in chosen if not any(p != q and p.is_relative_to(q) for q in chosen)]

    def move(
        self,
        title: str,
        kind: str,
        paths: Sequence[Path],
        *,
        only_copy: bool,
        whole_project: Path | None = None,
        action: dict[str, Any] | None = None,
        then: Callable[[], None] | None = None,
    ) -> Entry:
        """Moves all of them, or none. `then` does what can't be done by moving files, and raises Refused when it
        fails. Raises Refused."""
        chosen = self._outermost(paths)
        if not chosen and action is None:
            raise Refused("there is nothing to move")
        removed, days = self._today(), self.store.settings["trash_days"]
        if action:  # when the day is a guess, it's never deleted by itself
            only_copy |= removed - self._now() > timedelta(days=1)
        entry = Entry(
            f"{removed:%Y%m%dT%H%M%S}-{secrets.token_hex(2)}", clean(title), kind, removed,
            removed + timedelta(days=days) if days and action else None, only_copy, action=action, state="moving",
        )  # fmt: skip
        folder = self._dir / entry.id
        try:
            examine(chosen, self.env, whole_project)
            taken: set[Path] = set()
            for n, path in enumerate(chosen):
                place = self.bin.plan(path, taken)
                taken |= {place} if place else set()
                entry.items.append(Moved(path, f"bin/{n}", disk_size(path) or 0, place, number(path)))
            folder.mkdir(mode=0o700)
        except OSError as error:
            raise Refused(_reason(error)) from error
        done: list[Moved] = []
        try:
            self._write(entry)
            for item in entry.items:
                if number(item.src) != item.ino:  # an editor saved it again, as a new file
                    guard(item.src, self.env, whole_project)
                    item.ino = number(item.src)
                    self._write(entry)
                place = self.bin.put(item.src, item.place)
                done.append(item)
                ino = number(place) if place else item.ino
                if (place, ino) != (item.place, item.ino):
                    item.place, item.ino = place, ino
                    self._write(entry)
            if then:
                then()
        except Unsure:
            raise
        except (Refused, OSError) as error:
            self._undo(entry.id, done)
            raise error if isinstance(error, Refused) else Refused(_reason(error)) from error
        entry.state = "done"
        try:
            self._write(entry)
        except OSError as error:
            if not then:  # what `then` did stays done, and the next start sees that
                self._undo(entry.id, done)
                raise Refused(_reason(error)) from error
        entry.expires = self._ends(entry)
        self.store.log("move", id=entry.id, kind=kind, title=entry.title, files=len(done), size=entry.size)
        return entry

    def _undo(self, entry_id: str, done: list[Moved]) -> None:
        try:
            for item in reversed(done):
                self._take(entry_id, item, _free_place(item.src))
            self._clear(self._dir / entry_id)
        except (Refused, OSError) as error:  # the record still says "moving", so the next start tries again
            raise Refused(
                f"{_reason(error)}. What was moved already is put back the next time cc-attic starts"
            ) from error

    # putting back

    def _put_back(self, entry: Entry, items: Sequence[Moved]) -> list[Path]:
        """Restores what it can. Raises Refused for the first one that fails, and keeps that and the rest."""
        back, failed = [], ""
        for item in items:
            try:
                item.src.parent.mkdir(parents=True, exist_ok=True)
                place = _free_place(item.src)
                self._take(entry.id, item, place)
            except Refused as error:  # it says itself which one it's about
                failed = str(error)
                break
            except OSError as error:
                failed = f"couldn't restore {clean(item.src.name)}: {_reason(error)}"
                break
            back.append(place)
            entry.items = [i for i in entry.items if i is not item]
        try:
            self._settle(entry)
        except OSError as error:
            failed = failed or _reason(error)
        if failed:
            raise Refused(failed)
        return back

    def _place_first(self, entry: Entry, items: Sequence[Moved]) -> None:
        """What was in a folder that is in the Trash too has to wait. Else that folder couldn't go back to its place."""
        for src in [i.src for i in items if not i.src.parent.exists()]:
            for other in self.entries():
                if other.id == entry.id or other.state == "deleting":  # that one never comes back
                    continue
                if any(src != i.src and src.is_relative_to(i.src) for i in other.items):
                    raise Refused(f"restore {other.title} first, because this belongs in it")

    def _settle(self, entry: Entry) -> None:
        """After things left it: the entry goes when it holds nothing."""
        if entry.items or entry.action is not None:
            entry.state = "done"
            self._write(entry)
        else:
            self._clear(self._folder(entry.id))

    def restore(self, entry_id: str, stored: Sequence[str] | None = None) -> list[Path]:
        """Puts everything back, or only some of it. Never overwrites. Returns where each thing is now."""
        entry = self.get(entry_id)
        if entry.state == "deleting":
            raise Refused("it is partly deleted already")
        chosen = [i for i in entry.items if stored is None or i.stored in stored]
        if not chosen:
            raise Refused(self._no_longer)
        self._place_first(entry, chosen)
        entry.state = "restoring"
        try:
            self._write(entry)
        except OSError as error:
            raise Refused(_reason(error)) from error
        back = self._put_back(entry, chosen)
        self.store.log("restore", id=entry_id, kind=entry.kind, title=entry.title, files=len(back))
        return back

    def mark(self, entry_id: str, state: str, only_copy: bool | None = None) -> None:
        entry = self.get(entry_id)
        entry.state = state
        entry.only_copy = entry.only_copy if only_copy is None else only_copy
        try:
            self._write(entry)
        except OSError as error:
            raise Refused(_reason(error)) from error

    def finish(self, entry_id: str) -> Entry:
        """Ends an interrupted move of something with an action: it did happen."""
        entry = self.get(entry_id)
        entry.state = "done"
        self._write(entry)
        return entry

    def cancel(self, entry_id: str) -> None:
        """Ends an interrupted move of something with an action: it didn't happen, so the files go back."""
        entry = self.get(entry_id)
        entry.action = None
        self._put_back(entry, list(entry.items))

    def forget(self, entry_id: str) -> None:
        """Ends an entry whose action was undone. Its files must be back already."""
        entry = self.get(entry_id)
        if entry.items:
            raise Refused("it still holds files")
        entry.action = None
        self._settle(entry)

    # deleting

    def delete(self, entry_id: str) -> int:
        """Deletes it for good. Returns how many bytes that freed."""
        folder, entry = self._folder(entry_id), self.get(entry_id)
        if entry.action is not None and entry.state in ("moving", "restoring"):
            raise Refused(UNFINISHED)
        files, size, was, started = folder / "files", entry.size, entry.state, False
        try:
            places = [self._where(entry_id, i) for i in entry.items]
            if files.is_symlink() or any(self._holds_a_disk(p) for p in (files, *places) if p):
                raise Refused("a folder in it is on a different disk")
            entry.state = "deleting"
            self._write_if_room(entry)
            for item in entry.items:  # into the entry's own folder first, so that only that is emptied
                inside = self._inside(entry_id, item)
                if item.ino is not None and self._where(entry_id, item) != inside:
                    inside.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    self._take(entry_id, item, inside)
            if files.is_dir():
                for place in _folders(files):  # one that can't be written to can't be emptied either
                    os.chmod(place, stat.S_IMODE(os.lstat(place).st_mode) | stat.S_IRWXU)
                started = True
                shutil.rmtree(files)
            self._clear(folder)
        except (Refused, OSError) as error:
            if started:
                raise Refused(f"couldn't delete all of it: {_reason(error)}") from error
            entry.state = was  # all of it is still there, so it can still be restored
            with contextlib.suppress(OSError):
                self._write(entry)
            raise error if isinstance(error, Refused) else Refused(f"couldn't delete it: {_reason(error)}") from error
        self.store.log("delete", id=entry_id, kind=entry.kind, title=entry.title, size=size)
        return size

    def _holds_a_disk(self, place: Path) -> bool:
        disk = disk_of(self._dir)
        return any(disk_of(p) != disk for p in _folders(place))

    def _write_if_room(self, entry: Entry) -> None:
        """Deleting is what makes room again, so a full disk doesn't stop it."""
        try:
            self._write(entry)
        except OSError as error:
            if error.errno not in _FULL:
                raise

    # time

    def _chats(self) -> Iterator[datetime]:
        """When each of Claude Code's chats last went on. That shows how the time went by when the clock is wrong."""
        for path in (self.env.claude_dir / "projects").glob("*/*.jsonl"):
            try:
                yield datetime.fromtimestamp(path.lstat().st_mtime, UTC)
            except (OSError, ValueError, OverflowError):
                continue

    def _today(self) -> datetime:
        """The time, or that of the newest chat when the clock is behind it."""
        now, newest = self._now(), max(self._chats(), default=None)
        return newest if newest and newest - now > timedelta(days=1) else now

    def _passed(self, entry: Entry) -> bool:
        """Whether something happened shortly before it expired, or since. If not, the clock may have jumped."""
        day = timedelta(days=1)
        since = max(entry.removed + day, (entry.expires or entry.removed) - 3 * day)
        return any(since < when < self._now() - day for when in self._chats())

    def due(self) -> list[Entry]:
        """The settings of plugins and servers whose time is over. They stay unless something shows that it passed, and
        as long as the saved data of a plugin is there: only the computer or the user deletes that."""
        self.store.refresh_settings()
        if self.store.period_unknown or not self.store.settings["trash_days"]:
            return []
        kept = [e for e in self.entries() if e.action is not None and e.state == "done" and not e.only_copy]
        return [e for e in kept if not e.items and e.expires and e.expires <= self._now() and self._passed(e)]

    # after an interruption

    def recover(self) -> list[str]:
        """Puts right what was interrupted, and says what it did. Interrupted actions are left to PluginOps."""
        said = []
        for entry_id in self._ids():
            try:
                entry = self._read(entry_id)
            except Unreadable:
                if text := self._without_record(entry_id):
                    said.append(text)
                continue
            except Refused:
                continue
            if self._is_over(entry):
                if entry.lost and self._now() - entry.removed <= _KEEP:
                    continue
                with contextlib.suppress(OSError):
                    self._clear(self._dir / entry_id)
                    self.store.log("gone", id=entry_id, kind=entry.kind, title=entry.title)
                continue
            if entry.state == "done" or (entry.action is not None and entry.state != "deleting"):
                continue
            try:
                said.append(self._recover(entry))
            except (Refused, OSError) as error:
                said.append(f"{entry.title}: {_reason(error)}")
        return said

    def _recover(self, entry: Entry) -> str:
        was = entry.state
        if was == "deleting":
            self.delete(entry.id)
            return f"Finished deleting {entry.title}, which was interrupted"
        lost = f". {self.no_longer(entry.lost)}" if entry.lost else ""
        if was == "restoring":
            left = bool(entry.items)
            self._settle(entry)
            if left:
                return f"Restoring {entry.title} was interrupted. What is left is still in the Trash{lost}"
            return f"Restoring {entry.title} was interrupted{lost}" if lost else f"{entry.title} is back"
        if entry.items:
            self._put_back(entry, list(entry.items))
            return f"Put {entry.title} back, because moving it was interrupted{lost}"
        if not lost:
            self._settle(entry)
            return f"{entry.title} stays, because moving it was interrupted"
        entry.state = "done"
        self._write(entry)
        return f"Moving {entry.title} was interrupted{lost}"

    def _without_record(self, entry_id: str) -> str:
        """An entry without a usable record: gone when it's empty, else left alone."""
        try:
            self._clear_if_empty(self._dir / entry_id)
        except OSError:
            return f"The record of {entry_id} in the Trash can't be read. Its files stay in {self._dir / entry_id}"
        return ""

    def _clear_if_empty(self, folder: Path) -> None:
        if (folder / _RECORD).exists():
            raise OSError
        for name in os.listdir(folder):
            if name.startswith(f".{_RECORD}."):  # a record that was being written
                (folder / name).unlink()
        self._clear(folder)
