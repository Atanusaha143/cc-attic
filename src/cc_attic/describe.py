"""Works out what a project was, for someone who no longer remembers."""

from __future__ import annotations

import re
import tomllib
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from cc_attic.files import Unreadable, clean, read_dict, read_text
from cc_attic.usage import Session

_LATEST = datetime.max.replace(tzinfo=UTC)
_BLOCKS = re.compile(r"\A\ufeff?---\n.*?\n---\n|<!--.*?-->|^(```|~~~).*?^\1[^\n]*$", re.DOTALL | re.MULTILINE)
_TITLE = re.compile(r"^#{1,6}[ \t].*$|^[^\n]+\n(?:=+|-{2,})[ \t]*$", re.MULTILINE)
_IMAGE = re.compile(r"\[!\[[^\]]*\]\([^)]*\)\]\([^)]*\)|!\[[^\]]*\](?:\([^)]*\)|\[[^\]]*\])")
_LINK = re.compile(r"\[([^\]]+)\](?:\([^)]*\)|\[[^\]]*\])")
_TAG = re.compile(r"</?[A-Za-z][^>]{0,2000}>")
_PARAGRAPHS = re.compile(r"\n[ \t]*\n|\n(?=[ \t]*(?:[-*+]|\d+[.)])[ \t])")
_MENTION = re.compile(r"(?<!\S)@\S*/\S*")
_START = re.compile(r"^[ \t]*(?:>[ \t]?|[-*+][ \t]+|\d+[.)][ \t]+)+", re.MULTILINE)
_MARKS = re.compile(r"\*\*|__|`|(?<!\w)[*_]|[*_](?!\w)")
_TEMPLATE = re.compile(r"bootstrapped with|this template (provides|should help)|generated (with|by|using) \[?\w", re.I)


def readme_sentence(text: str) -> str:
    """The first real sentence, without headings, badges, HTML and code."""
    text = _BLOCKS.sub("", text.replace("\r\n", "\n"))
    text = _TITLE.sub("\n", _TAG.sub("", _IMAGE.sub("", text)))
    for paragraph in _PARAGRAPHS.split(text):
        line = " ".join(_MARKS.sub("", _LINK.sub(r"\1", _START.sub("", paragraph))).split())
        wordy = len(line.split()) >= 3 or sum(ord(c) > 0x2E7F for c in line) >= 8  # some scripts have no spaces
        if wordy and " | " not in line and " • " not in line:
            return "" if _TEMPLATE.search(line) else re.split(r"(?<=[.!?])\s|(?<=。)", line)[0]
    return ""


def heading(text: str) -> str:
    """A document's title: its first heading."""
    found = re.search(r"^#{1,6}[ \t]+(.+?)[ \t#]*$", _BLOCKS.sub("", text.replace("\r\n", "\n")), re.MULTILINE)
    return clean(_MARKS.sub("", _LINK.sub(r"\1", found[1]))) if found else ""


def _from_readme(path: Path) -> str:
    names = sorted(p for p in path.iterdir() if p.name.lower() in ("readme.md", "readme", "readme.txt", "readme.rst"))
    return next((s for p in names if (s := readme_sentence(read_text(p, 50_000)))), "")


def _from_manifest(path: Path) -> str:
    found = []
    try:
        found.append(read_dict(path / "package.json").get("description"))
    except Unreadable:
        pass
    try:
        found.append(tomllib.loads(read_text(path / "pyproject.toml")).get("project", {}).get("description"))
    except (tomllib.TOMLDecodeError, AttributeError):
        pass
    return next((d for d in found if isinstance(d, str) and d.strip()), "")


def _main_files(path: Path) -> str:
    shown = sorted((p.is_dir(), p.name) for p in path.iterdir() if not p.name.startswith("."))
    names = ", ".join(name for _, name in shown[:4])
    return f"{names}. Press n to add a note" if names else "An empty folder"


def describe_chats(sessions: Sequence[Session]) -> str:
    """The first thing the user asked, without the files they mentioned."""
    in_order = sorted(sessions, key=lambda s: s.first or _LATEST)
    return next((asked for s in in_order if (asked := clean(_MENTION.sub("", s.prompt)))), "")


def describe_project(path: Path, sessions: Sequence[Session]) -> tuple[str, bool]:
    """What it was, and whether that is only the first thing the user asked there."""
    try:
        if text := clean(_from_readme(path) or _from_manifest(path)):
            return text, False
        if asked := describe_chats(sessions):
            return asked, True
        return clean(_main_files(path)), False
    except OSError:
        return "This folder can't be read", False
