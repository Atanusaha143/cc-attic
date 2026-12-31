"""The text of a file or a chat, to look at before removing it."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from cc_attic.files import printable, read_text
from cc_attic.model import Item, Kind

LINES, MESSAGES = 200, 20
_TAIL = 4_000_000
_SPEAKERS = {"user": "You", "assistant": "Claude"}
HIDDEN = "Not shown here, because settings can hold passwords."


def _said(row: Any) -> str:
    """What was said in one line of a chat, or "" for tools and for notes of Claude Code itself."""
    if not isinstance(row, dict) or row.get("type") not in _SPEAKERS or row.get("isMeta") or row.get("isSidechain"):
        return ""
    message = row.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return content.strip()
    blocks = (
        [b for b in content if isinstance(b, dict) and b.get("type") == "text"] if isinstance(content, list) else []
    )
    return "\n".join(str(b.get("text") or "") for b in blocks).strip()


def _chat(path: Path, first: str) -> str:
    with path.open("rb") as file:
        file.seek(max(0, path.stat().st_size - _TAIL))  # a chat can be hundreds of megabytes
        lines = file.read().splitlines()
    messages: list[str] = []
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if text := _said(row):
            messages.append(f"{_SPEAKERS[row['type']]}: {text}")
        if len(messages) == MESSAGES:
            break
    return "\n\n".join([f"First request\n{first}", f"The last {len(messages)} messages", *reversed(messages)])


def _folder(path: Path) -> str:
    names = sorted(p.name + ("/" if p.is_dir() else "") for p in path.iterdir())
    more = [f"and {len(names) - LINES} more"] if len(names) > LINES else []
    return "\n".join([f"{len(names)} items in this folder", "", *names[:LINES], *more])


def _file(path: Path) -> str:
    with path.open("rb"):
        pass  # read_text gives "" for a file that can't be read, which would look like an empty one
    lines = read_text(path).splitlines()
    more = [f"\n... {len(lines) - LINES:,} more lines"] if len(lines) > LINES else []
    return "\n".join(lines[:LINES] + more)


def preview(item: Item) -> str:
    path = item.path
    if path is None:
        return ""
    if item.kind is Kind.SETUP and path.suffix.lower() != ".md":
        return HIDDEN
    try:
        if item.kind is Kind.CHAT:
            text = _chat(path, item.extra["session"].prompt)
        elif path.is_dir():
            text = _file(path / "SKILL.md") if item.kind is Kind.SKILL else _folder(path)
        else:
            text = _file(path)
    except OSError:
        return "This can't be read."
    return printable(text)
