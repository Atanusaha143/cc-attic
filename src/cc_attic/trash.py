"""Moves things to cc-attic's own Trash, and back. Only this, removal.py and plugin_ops.py change anything.

Things are only ever renamed, never copied. What is going to happen is written down first, so that a move that was
interrupted can be put right at the next start."""

from __future__ import annotations

import errno
import fcntl
import os
import re
import secrets
import shutil
import stat
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from cc_attic.env import Env
from cc_attic.files import Unreadable, clean, disk_size, identity, read_dict, walk
from cc_attic.scan.projects import STANDARD
from cc_attic.store import Store, private_folder, write_private

_RECORD = "entry.json"
_ID = re.compile(r"\d{8}T\d{6}-[0-9a-f]{4}")
_STORED = re.compile(r"files/\d+/[^/]+", re.DOTALL)
_STATES = ("moving", "done", "restoring", "deleting")
_ACTIONS = {"plugin": ("id", "scope"), "mcp": ("name", "scope"), "marketplace": ("name",)}  # with what each needs
_FULL = (errno.ENOSPC, errno.EDQUOT)
_NEVER = ("claude.md", "claude.local.md", ".mcp.json", ".git")


UNFINISHED = "the claude command is still working on it. Open cc-attic again in a moment"


class Refused(Exception):
    """It wasn't done. The text tells the user why."""


class Unsure(Refused):
    """Nobody can tell whether it was done. What is written down stays, so that the next start can find out."""


@dataclass
class Moved:
    src: Path
    stored: str  # where it is now, inside the entry's folder
    size: int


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

    @property
    def size(self) -> int:
        return sum(i.size for i in self.items)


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
    if any(disk_of(p) != disk or disk_of(p.parent.resolve()) != disk for p in paths):
        raise Refused("it is on a different disk from the Trash")


# one window at a time


@contextmanager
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


def _reason(error: OSError) -> str:
    return error.strerror or type(error).__name__


def _free_place(path: Path) -> Path:
    """The path itself, or one next to it when something is there by now."""
    if not os.path.lexists(path):
        return path
    stem, suffix = (path.stem, path.suffix) if path.stem else (path.name, "")
    number = 1
    while os.path.lexists(place := path.with_name(f"{stem} (restored{f' {number}' if number > 1 else ''}){suffix}")):
        number += 1
    return place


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

    # records

    def _folder(self, entry_id: str) -> Path:
        """The entry's folder, when it really is one inside the Trash."""
        folder = self._dir / entry_id
        if not _ID.fullmatch(entry_id) or folder.is_symlink() or not folder.is_dir():
            raise Refused("it is no longer in the Trash")
        return folder

    def _write(self, entry: Entry) -> None:
        record = {
            "format": 1,
            "title": entry.title,
            "kind": entry.kind,
            "removed": entry.removed.isoformat(),
            "expires": entry.expires.isoformat() if entry.expires else None,
            "only_copy": entry.only_copy,
            "items": [{"src": str(i.src), "stored": i.stored, "size": i.size} for i in entry.items],
            "action": entry.action,
            "state": entry.state,
        }
        write_private(self._dir / entry.id / _RECORD, record)

    def _read(self, entry_id: str) -> Entry:
        """Raises Unreadable when any part of the record isn't what this app writes."""
        row = read_dict(self._folder(entry_id) / _RECORD)
        try:
            items = [Moved(Path(i["src"]), i["stored"], int(i["size"])) for i in row["items"]]
            good = all(_STORED.fullmatch(i.stored) and Path(i.stored).name not in (".", "..") for i in items)
            if (
                row["format"] != 1
                or row["state"] not in _STATES
                or not good
                or not all(i.src.is_absolute() for i in items)
            ):
                raise ValueError
            removed = datetime.fromisoformat(row["removed"])
            expires = datetime.fromisoformat(row["expires"]) if row["expires"] else None
            action, days = row["action"], self.store.settings["trash_days"]
            if removed.tzinfo is None or (expires and expires.tzinfo is None):
                raise ValueError
            if action is not None and not _is_action(action):
                raise ValueError
            if expires and days:  # more time counts for everything, less time only for what comes later
                expires = max(expires, removed + timedelta(days=days))
            only_copy = row["only_copy"] is not False  # anything unclear is asked about
            return Entry(
                entry_id, str(row["title"]), str(row["kind"]), removed, expires, only_copy, items, action, row["state"]
            )
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise Unreadable(f"{entry_id}: {type(error).__name__}") from error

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
                found.append(self._read(entry_id))
            except (Unreadable, Refused):
                continue
        return found

    def get(self, entry_id: str) -> Entry:
        try:
            return self._read(entry_id)
        except Unreadable as error:
            raise Refused("its record can't be read") from error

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
        only_copy |= removed - self._now() > timedelta(days=1)  # the day is a guess, so it's asked about
        entry = Entry(
            f"{removed:%Y%m%dT%H%M%S}-{secrets.token_hex(2)}", clean(title), kind, removed,
            removed + timedelta(days=days) if days else None, only_copy, action=action, state="moving",
        )  # fmt: skip
        folder = self._dir / entry.id
        try:
            examine(chosen, self.env, whole_project)
            entry.items = [Moved(p, f"files/{n}/{p.name}", disk_size(p) or 0) for n, p in enumerate(chosen)]
            folder.mkdir(mode=0o700)
        except OSError as error:
            raise Refused(_reason(error)) from error
        done: list[Moved] = []
        try:
            self._write(entry)
            for item in entry.items:
                (folder / item.stored).parent.mkdir(mode=0o700, parents=True)
                os.rename(item.src, folder / item.stored)
                done.append(item)
            if then:
                then()
        except Unsure:
            raise
        except (Refused, OSError) as error:
            self._undo(folder, done)
            raise error if isinstance(error, Refused) else Refused(_reason(error)) from error
        entry.state = "done"
        try:
            self._write(entry)
        except OSError as error:
            if not then:  # what `then` did stays done, and the next start sees that
                self._undo(folder, done)
                raise Refused(_reason(error)) from error
        self.store.log("move", id=entry.id, kind=kind, title=entry.title, files=len(done), size=entry.size)
        return entry

    def _undo(self, folder: Path, done: list[Moved]) -> None:
        try:
            for item in reversed(done):
                os.rename(folder / item.stored, _free_place(item.src))
            self._clear(folder)
        except OSError as error:  # the record still says "moving", so the next start tries again
            raise Refused(
                f"{_reason(error)}. What was moved already is put back the next time cc-attic starts"
            ) from error

    # putting back

    def _put_back(self, entry: Entry, items: Sequence[Moved]) -> list[Path]:
        """Restores what it can. Raises Refused for the first one that fails, and keeps that and the rest."""
        folder, back = self._folder(entry.id), []
        failed = ""
        for item in items:
            try:
                item.src.parent.mkdir(parents=True, exist_ok=True)
                place = _free_place(item.src)
                os.rename(folder / item.stored, place)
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
        if entry.state != "done":  # something was interrupted, so part of it may be back already
            entry = self._present(entry_id)
        chosen = [i for i in entry.items if stored is None or i.stored in stored]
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

    def _present(self, entry_id: str) -> Entry:
        """The entry with only those files that really are in it."""
        entry, folder = self.get(entry_id), self._folder(entry_id)
        entry.items = [i for i in entry.items if os.path.lexists(folder / i.stored)]
        return entry

    def finish(self, entry_id: str) -> Entry:
        """Ends an interrupted move of something with an action: it did happen."""
        entry = self._present(entry_id)
        entry.state = "done"
        self._write(entry)
        return entry

    def cancel(self, entry_id: str) -> None:
        """Ends an interrupted move of something with an action: it didn't happen, so the files go back."""
        entry = self._present(entry_id)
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
        files = folder / "files"
        try:
            disk = disk_of(self._dir)
            inside = [Path(e.path) for e in walk(files) if e.is_dir(follow_symlinks=False)] if files.is_dir() else []
            if files.is_symlink() or any(disk_of(p) != disk for p in inside):
                raise Refused("a folder in it is on a different disk")
            entry.state = "deleting"
            try:
                self._write(entry)
            except OSError as error:
                if error.errno not in _FULL:  # deleting is what makes room again
                    raise
            for place in inside:  # a folder that can't be written to can't be emptied either
                os.chmod(place, stat.S_IMODE(os.lstat(place).st_mode) | stat.S_IRWXU)
            if files.is_dir():
                shutil.rmtree(files)
            self._clear(folder)
        except OSError as error:
            raise Refused(f"couldn't delete all of it: {_reason(error)}") from error
        self.store.log("delete", id=entry_id, kind=entry.kind, title=entry.title, size=entry.size)
        return entry.size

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

    def extend(self, entry_id: str, days: int = 30) -> None:
        entry = self.get(entry_id)
        if entry.expires is None:
            return
        entry.expires = max(entry.expires, self._now()) + timedelta(days=days)
        try:
            self._write(entry)
        except OSError as error:
            raise Refused(_reason(error)) from error
        self.store.log("extend", id=entry_id, days=days)

    def due(self) -> tuple[list[Entry], list[Entry]]:
        """What has expired: those to delete now, and those to ask about, because they may be the only copy or because
        nothing shows that the time really passed."""
        self.store.refresh_settings()
        if self.store.period_unknown or not self.store.settings["trash_days"]:
            return [], []
        over = [e for e in self.entries() if e.state == "done" and e.expires and e.expires <= self._now()]
        sure = [e for e in over if not e.only_copy and self._passed(e)]
        return sure, [e for e in over if e not in sure]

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
            if entry.state == "done" or (entry.action is not None and entry.state != "deleting"):
                continue
            try:
                said.append(self._recover(entry))
            except (Refused, OSError) as error:
                said.append(f"{entry.title}: {_reason(error) if isinstance(error, OSError) else error}")
        return said

    def _recover(self, entry: Entry) -> str:
        was = entry.state
        if was == "deleting":
            self.delete(entry.id)
            return f"Finished deleting {entry.title}, which was interrupted"
        entry = self._present(entry.id)
        if was == "restoring":
            self._settle(entry)
            return f"Restoring {entry.title} was interrupted. What is left is still in the Trash"
        self._put_back(entry, list(entry.items))
        return f"Put {entry.title} back, because moving it was interrupted"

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
