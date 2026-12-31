"""Reading other people's files safely: they may be half written, broken, huge or hostile."""

from __future__ import annotations

import json
import os
import re
import stat
import time
import unicodedata
from collections.abc import Callable, Container, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_ESCAPES = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|\x1b\[[0-?]*[ -/]*[@-~]|\x1b.?", re.DOTALL)
_MOUNTS = tuple(Path(p) for p in ("/Volumes", "/media", "/mnt", "/run/media"))
_JOINER = "\u200d"  # holds emoji together
TOOL_OUTPUT = ("graphify-out", ".playwright-mcp", ".gstack")
REBUILDABLE = frozenset(
    ("node_modules", ".venv", "venv", "__pycache__", "dist", "build", "target", ".next", ".tox", ".gradle", "Pods")
)


class Unreadable(Exception):
    """The file exists but can't be understood."""


def read_json(path: Path) -> Any:
    """The file's content, or {} when there is no such file. Claude Code may be saving it, so try twice."""
    for attempt in (1, 2):
        try:
            return json.loads(path.read_bytes())
        except FileNotFoundError:
            return {}
        except (ValueError, OSError) as error:
            if attempt == 2:
                raise Unreadable(f"{path.name}: {type(error).__name__}") from error
            time.sleep(0.2)


def read_dict(path: Path) -> dict[str, Any]:
    """Like read_json, for files that must hold an object."""
    data = read_json(path)
    if not isinstance(data, dict):
        raise Unreadable(f"{path.name}: not an object")
    return data


def dict_or_empty(path: Path) -> dict[str, Any]:
    try:
        return read_dict(path)
    except Unreadable:
        return {}


def read_jsonl(path: Path, want: Callable[[bytes], bool]) -> Iterator[dict[str, Any]]:
    """The objects on the lines that `want` accepts. Bad lines are skipped."""
    with path.open("rb") as file:
        for line in file:
            if want(line):
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    yield row


def read_text(path: Path, limit: int = 200_000) -> str:
    """The start of a text file, or "" when it can't be read."""
    try:
        with path.open("rb") as file:
            return file.read(limit).decode("utf-8", "replace")
    except OSError:
        return ""


def parse_time(value: Any) -> datetime | None:
    try:
        when = datetime.fromisoformat(value) if isinstance(value, str) else datetime.fromtimestamp(value / 1000, UTC)
    except (ValueError, TypeError, OverflowError, OSError):
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def printable(text: str) -> str:
    """Text without anything that could control the terminal. Line breaks and tabs stay."""

    def keep(char: str) -> str:
        kind = unicodedata.category(char)
        if kind == "Cs":  # a byte in a file name that isn't valid UTF-8
            return "?"
        return "" if kind in ("Cc", "Cf") and char not in ("\n", "\t", _JOINER) else char

    return "".join(map(keep, _ESCAPES.sub("", text.replace("\r\n", "\n"))))


def clean(text: str, limit: int = 200) -> str:
    """One printable line, shortened to `limit` characters."""
    line = " ".join(printable(text[: limit * 20]).split())
    return line if len(line) <= limit else line[: limit - 1].rstrip() + "…"


def identity(path: Path) -> tuple[int, int] | None:
    """A file or folder as the disk knows it, however its path is written. Links are not followed."""
    try:
        st = os.lstat(path)
    except (OSError, ValueError):
        return None
    return st.st_dev, st.st_ino


def is_within(path: Path, folder: Path) -> bool:
    """Whether a path is a folder or something in it, whatever links or upper and lower case it's written with."""
    here = identity(Path(os.path.realpath(folder)))
    real = Path(os.path.realpath(path))
    return here is not None and any(identity(p) == here for p in (real, *real.parents))


def walk(folder: Path, skip: Container[str] = (), strict: bool = False) -> Iterator[os.DirEntry[str]]:
    """Everything in a folder, at any depth, except what is inside folders called one of `skip`.

    Links are not followed. `strict` raises an OSError when a part can't be read."""
    waiting = [str(folder)]
    while waiting:
        try:
            with os.scandir(waiting.pop()) as found:
                entries = list(found)
        except FileNotFoundError:
            continue  # removed while we were looking
        except OSError:
            if strict:
                raise
            continue
        for entry in entries:
            if entry.name not in skip and entry.is_dir(follow_symlinks=False):
                waiting.append(entry.path)
            yield entry


def disk_size(path: Path, stop: Callable[[], bool] = lambda: False) -> int | None:
    """Bytes used on disk, or None when part of it can't be read. Links are not followed."""
    seen: set[tuple[int, int]] = set()
    try:
        first = os.lstat(path)
        total = first.st_blocks * 512
        if not stat.S_ISDIR(first.st_mode):
            return total
        for entry in walk(path, strict=True):
            if stop():
                return None
            try:
                st = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            if st.st_nlink == 1 or (st.st_dev, st.st_ino) not in seen:
                seen.add((st.st_dev, st.st_ino))
                total += st.st_blocks * 512
    except OSError:
        return None
    return total


def is_missing(path: Path) -> bool | None:
    """True when it's gone, False when it's there, None when that can't be told."""
    for mount in _MOUNTS:
        if path.is_relative_to(mount) and path != mount and not (mount / path.relative_to(mount).parts[0]).exists():
            return None
    try:
        os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return None
    return False
