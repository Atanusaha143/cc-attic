"""What cc-attic remembers itself: settings, marks, notes, when things were last used, and a log."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Container
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cc_attic.env import Env
from cc_attic.files import Unreadable, is_missing, read_dict
from cc_attic.settings import DEFAULTS, SETTINGS


def private_folder(path: Path) -> Path:
    """Makes the folder, and the ones above it that are missing, for the user only."""
    if not path.parent.exists():
        private_folder(path.parent)
    path.mkdir(mode=0o700, exist_ok=True)
    return path


def write_private(path: Path, data: Any) -> None:
    """Replace the file in one step, readable only by the user."""
    private_folder(path.parent)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "w") as file:
            json.dump(data, file, indent=1)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise


_RULES = 2  # change it when something stops counting as a use


class Store:
    def __init__(self, env: Env) -> None:
        self._dir = env.attic_dir
        self.settings: dict[str, Any] = dict(DEFAULTS)
        self._odd: dict[str, Any] = {}  # values that make no sense. They stay in the file until they're changed
        self.settings_unreadable = False
        self.refresh_settings()
        self._marks: dict[str, Any] = {}
        self.marks_unreadable = False
        self.refresh()
        self._seen = self._load("seen.json")

    def _load(self, name: str) -> dict[str, Any]:
        path = self._dir / name
        try:
            return read_dict(path)
        except Unreadable:
            os.replace(path, path.with_name(name + ".broken"))
            return {}

    # settings

    def refresh_settings(self) -> None:
        """Reads them again, because another window may have changed them. A file that can't be read stays as it is."""
        try:
            saved = read_dict(self._dir / "settings.json")
        except Unreadable:
            self.settings_unreadable = True
            return
        known = {s.key: (saved[s.key], s.valid(saved[s.key])) for s in SETTINGS if s.key in saved}
        self._odd = {key: value for key, (value, good) in known.items() if not good}
        self.settings.update({**DEFAULTS, **{key: value for key, (value, good) in known.items() if good}})
        self.settings_unreadable = False

    @property
    def period_unknown(self) -> bool:
        """Whether nobody can tell how long the user wants things to stay in the Trash."""
        return self.settings_unreadable or "trash_days" in self._odd

    def set(self, key: str, value: Any) -> None:
        """Raises Unreadable or an OSError when it can't be saved."""
        self.refresh_settings()
        if self.settings_unreadable:
            raise Unreadable("settings.json")
        self.settings[key] = value
        self._odd.pop(key, None)
        changed = {k: v for k, v in self.settings.items() if v != DEFAULTS[k]}
        write_private(self._dir / "settings.json", {**changed, **self._odd})

    # marks and notes

    def refresh(self) -> None:
        """Reads the marks again, because another window may have changed them.

        A file that can't be read stays as it is. Until it's repaired nobody knows what the user wants to keep."""
        try:
            marks = read_dict(self._dir / "marks.json")
            if not all(isinstance(mark, dict) for mark in marks.values()):
                raise Unreadable("marks.json: unknown format")
        except Unreadable:
            self.marks_unreadable = True
        else:
            self._marks, self.marks_unreadable = marks, False

    def _moved(self, identity: str | None) -> list[dict[str, Any]]:
        """Marks of projects that aren't where they were. A second clone has the same identity, but its own marks."""
        same = [(k, m) for k, m in list(self._marks.items()) if identity and m.get("identity") == identity]
        return [m for key, m in same if is_missing(Path(key.partition(":")[2])) is True]

    def _change(self, item_id: str, identity: str | None, **change: Any) -> None:
        """Raises Unreadable or an OSError when it can't be saved."""
        self.refresh()
        if self.marks_unreadable:
            raise Unreadable("marks.json")
        self._marks.setdefault(item_id, {})["identity"] = identity
        for mark in (self._marks[item_id], *self._moved(identity)):
            mark.update(change)
        write_private(self._dir / "marks.json", self._marks)

    def keep(self, item_id: str, on: bool, identity: str | None = None) -> None:
        self._change(item_id, identity, kept=on)

    def note(self, item_id: str, text: str, identity: str | None = None) -> None:
        self._change(item_id, identity, note=text)

    def mark_for(self, item_id: str, identity: str | None = None) -> tuple[bool, str]:
        """Whether it's kept, and its note. `identity` finds a project that has moved."""
        mark = self._marks.get(item_id)
        if mark is None:
            mark = next(iter(self._moved(identity)), None)
        return (bool(mark.get("kept")), str(mark.get("note") or "")) if mark else (False, "")

    def kept_inside(self, project: Path, chats: Container[str] = ()) -> list[str]:
        """The names of kept files, skills and chats of a project. They stop it from going as a whole."""
        kept = [key for key, mark in list(self._marks.items()) if mark.get("kept")]
        inside = [k for k in kept if f"{project}/" in k or f":{project}:" in k]
        return [Path(k.rpartition(":")[2]).name for k in inside] + [
            "a chat" for k in kept if k.removeprefix("chat:") in chats
        ]

    # what was seen. Kept in memory until save_seen()

    def _seen_time(self, item_id: str, key: str) -> datetime | None:
        stamp = self._seen.get(item_id, {}).get(key)
        return datetime.fromtimestamp(stamp, UTC) if stamp is not None else None

    def saw_use(self, item_id: str, last: datetime | None, since: datetime | None = None) -> datetime | None:
        """Remember a use, and return the latest one ever seen. `since` is how far back the records go: what older
        rules took for a use, and today's don't find in the same records, was none."""
        known, row = self._seen_time(item_id, "used"), self._seen.get(item_id, {})
        if known and since and known >= since and row.get("rules") != _RULES:
            known = None
            del row["used"]
        if last and (known is None or last >= known):
            self._seen.setdefault(item_id, {}).update(used=last.timestamp(), rules=_RULES)
            return last
        return known

    def first_seen(self, item_id: str, now: datetime) -> datetime:
        known = self._seen_time(item_id, "first")
        if known is None:
            self._seen.setdefault(item_id, {})["first"] = now.timestamp()
        return known or now

    def save_seen(self) -> None:
        write_private(self._dir / "seen.json", self._seen)

    # log

    def log(self, action: str, **facts: str | int) -> None:
        """Writes down what was done. It was done either way, so a log that can't be written stops nothing."""
        row = {"at": datetime.now(UTC).isoformat(timespec="seconds"), "action": action, **facts}
        try:
            private_folder(self._dir)
            handle = os.open(self._dir / "log.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            with os.fdopen(handle, "a") as file:
                file.write(json.dumps(row) + "\n")
        except OSError:
            pass
