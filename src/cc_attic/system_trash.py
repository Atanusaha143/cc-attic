"""The computer's own Trash: the Mac's, or the one that Linux desktops share.

What is in it is recognised by its place and its number on the disk, because something else may get its name later. The
folder may be impossible to list, as in a terminal without Full Disk Access. A known name works all the same."""

from __future__ import annotations

import contextlib
import errno
import os
import plistlib
import secrets
import subprocess
from collections.abc import Collection
from datetime import datetime
from functools import cached_property
from pathlib import Path
from urllib.parse import quote

from cc_attic.env import Env
from cc_attic.store import private_folder

_LONGEST = 240  # bytes in a name, with room for what Linux adds to it


def number(path: Path) -> int:
    return os.lstat(path).st_ino


def is_trashed(place: Path) -> bool:
    """Whether a path is directly in a folder that a computer uses as Trash. A Mac has more than one of them."""
    folder = place.parent
    if not place.is_absolute() or ".." in place.parts or len(folder.parts) < 3:
        return False
    return ".Trash" == folder.name or ".Trashes" == folder.parent.name or folder.parts[-2:] == ("Trash", "files")


class SystemTrash:
    def __init__(self, env: Env) -> None:
        self.folder, self.mac, self._command = env.trash_dir, env.mac, env.trash_cmd
        self.name = "the Mac Trash" if env.mac else "the Trash"
        self._finder = env.home / "Library/Preferences/com.apple.finder.plist"

    @cached_property
    def days(self) -> int | None:
        """After how many days the computer deletes what is in it. None when only the user does that."""
        if not self.mac:
            return None
        try:
            return 30 if plistlib.loads(self._finder.read_bytes()).get("FXRemoveOldTrashItems") is True else None
        except Exception:  # whatever is wrong with the file, nobody can tell
            return None

    # moving there

    def plan(self, path: Path, taken: Collection[Path] = ()) -> Path | None:
        """Where it will be, or None when only the Mac's command can tell. `taken` is what others will get."""
        name, long = Path(path.name), len(os.fsencode(path.name)) > _LONGEST
        place = self.folder / name
        if self.mac and not long and place not in taken and not os.path.lexists(place):
            return place
        if self._command:
            return None
        code = secrets.token_hex(2)  # on Linux always, since a number on the disk may be used again there
        return self.folder / (code if long else f"{name.stem} {code}{name.suffix}")

    def put(self, path: Path, planned: Path | None) -> Path | None:
        """Moves it there and says where it is, or None when nobody can tell. Raises OSError when it didn't go."""
        private_folder(self.folder)
        return self._by_command(path, planned) if self._command else self._by_renaming(path, planned)

    def _by_command(self, path: Path, planned: Path | None) -> Path | None:
        """With the command, Finder knows where it came from and can put it back too."""
        ino, said = number(path), ""
        try:
            args = [str(self._command), "-v", str(path)]
            ran = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
            said = os.fsdecode(ran.stdout)
        except subprocess.TimeoutExpired:
            pass  # what counts is where it is now
        start, end = f'# Moved "{path}" to "', '"\n'
        if said.startswith(start) and said.endswith(end):
            place = Path(said[len(start) : -len(end)])
            if is_trashed(place) and os.path.lexists(place):
                return place
        if os.path.lexists(path) and number(path) == ino:
            raise OSError(errno.EPERM, "macOS couldn't move it there")
        try:
            return (planned and self.where(planned, ino)) or self.where(None, ino)
        except OSError:
            return None

    def _by_renaming(self, path: Path, planned: Path | None) -> Path:
        place = planned if planned and not os.path.lexists(planned) else self.plan(path) or self.folder / path.name
        if note := self._note(place):
            private_folder(note.parent)
            when = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
            with open(note, "x", encoding="ascii") as file:
                file.write(f"[Trash Info]\nPath={quote(os.fsencode(path))}\nDeletionDate={when}\n")
        try:
            os.rename(path, place)
        except BaseException:
            self._forget(place)
            raise
        return place

    # what is there

    def where(self, place: Path | None, ino: int) -> Path | None:
        """Where it is, or None when it's no longer there. Raises OSError when nobody can tell.

        On a Mac it's also found under another name, because numbers aren't used twice there."""
        try:
            if place is not None and number(place) == ino:
                return place
        except (FileNotFoundError, NotADirectoryError):
            pass
        if not self.mac:
            return None
        try:
            with os.scandir(place.parent if place else self.folder) as found:
                return next((Path(entry.path) for entry in found if entry.inode() == ino), None)
        except (FileNotFoundError, NotADirectoryError):
            return None
        except PermissionError:
            if place is None:
                raise
            return None

    def take(self, place: Path, to: Path) -> None:
        """Moves something out of it again."""
        os.rename(place, to)
        self._forget(place)

    def _note(self, place: Path) -> Path | None:
        """What Linux desktops write down about each thing in the Trash."""
        return None if self.mac else place.parent.parent / "info" / f"{place.name}.trashinfo"

    def _forget(self, place: Path) -> None:
        if note := self._note(place):
            with contextlib.suppress(OSError):
                note.unlink()
