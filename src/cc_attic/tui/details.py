"""The panel that tells everything about the row the cursor is on."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from rich.console import Group, RenderableType
from rich.table import Table
from rich.text import Text

from cc_attic.env import Env
from cc_attic.facts import EVERYWHERE, if_removed, only_copy, plural, sentence, tokens_text, type_name, why_locked
from cc_attic.inventory import HAS_USE
from cc_attic.model import Item, Kind
from cc_attic.tui.look import Palette
from cc_attic.words import day, size_text, span

_CHANGED = (Kind.JOB, Kind.CACHE, Kind.MEMORY)
_FILES = (Kind.DOC, Kind.OUTPUT, Kind.SETUP, Kind.MEMORY)


def _ago(when: datetime | None, now: datetime) -> str:
    text = span(when, now)
    return text if text in ("", "today", "yesterday") else f"{text} ago"


def can_be_used(item: Item) -> bool:
    return item.kind in HAS_USE and not item.extra.get("missing_folders")


def _facts(item: Item, env: Env, now: datetime) -> list[tuple[str, str]]:
    last = item.use.last if item.use else None
    used = _ago(last, now) or ("no use seen" if can_be_used(item) else "")
    chats = len(item.extra.get("sessions", ())) if item.kind in (Kind.PROJECT, Kind.ORPHAN_CHATS) else 0
    where = "every session" if item.scope in EVERYWHERE else "each session where it's on"
    cost = f"{item.cost:,} in {where}" if item.cost else item.cost_note if item.cost_note == "unknown" else ""
    return [
        ("Changed" if item.kind in _CHANGED else "Last used", used),
        ("Size", "only a link" if item.extra.get("is_link") else size_text(item.size)),
        ("Tokens", cost),
        ("Chats", str(chats or "")),
        ("Turned", item.state),
        ("Where", env.short(item.path) if item.path else ""),
        (
            "Project",
            env.short(item.project) if item.project and item.project != item.path and item.kind not in _FILES else "",
        ),
        ("From", item.source or ""),
        ("Changed" if item.kind in _FILES else "Added", "" if item.kind is Kind.DOC else _ago(item.added, now)),
    ]


def _signs(item: Item, palette: Palette, now: datetime) -> Table:
    """Everything that could show it's in use, newest first, also where nothing was found."""
    table = Table.grid(padding=(0, 2))
    table.add_column(style=palette.fg, no_wrap=True)
    table.add_column(style=palette.dim, overflow="fold")
    uses = item.use.count if item.use and item.kind in HAS_USE else 0
    for sign in sorted(item.signs, key=lambda s: -s.last.timestamp() if s.last else 0):
        nothing = f"not since {day(sign.since, now)}" if sign.since else "no record"
        counted = sign is item.signs[0] and sign.last  # only the first sign is. A pack has the uses of its skills
        count = f", {uses} times" if uses > 1 and counted else ""
        table.add_row(Text(_ago(sign.last, now) or nothing), Text(sign.what + count))
    return table


def about_item(item: Item, env: Env, palette: Palette, now: datetime, back: str) -> RenderableType:
    p, parts = palette, []

    def part(title: str, lines: Sequence[str], colour: str = "") -> None:
        if lines:
            parts.append(Text(f"\n{title}", f"bold {colour or p.dim}"))
            parts.extend(Text(line, p.fg) for line in lines)

    parts += [Text(item.name, f"bold {p.fg}"), Text(type_name(item), p.dim)]
    if item.what and item.what != item.name:
        parts.append(Text("\n" + (item.what if item.kind in _FILES else sentence(item.what)), p.fg))
    table = Table.grid(padding=(0, 2))
    table.add_column(style=p.dim, no_wrap=True)
    table.add_column(style=p.fg, overflow="fold")
    for name, value in _facts(item, env, now):
        if value:
            table.add_row(name, Text(value))
    if table.row_count:
        parts += [Text(), table]
    if item.kept:
        part("Kept by you", ["It's never suggested, and it can't be picked."], p.good)
    elif item.lock:
        part("Locked", [why_locked(item)], p.cool)
    if item.reason and not item.kept and (item.suggested or not item.lock):
        part(
            "Why it's here" if item.suggested else "Status", [sentence(item.reason)], p.accent if item.suggested else ""
        )
    if item.signs:
        parts += [Text("\nSigns of use", f"bold {p.dim}"), _signs(item, p, now)]
    part("Good to know", [sentence(label) for label in item.labels])
    part("Other copies", [sentence(copy) for copy in item.extra.get("copies_say", ())])
    if not item.lock:
        part("If you remove it", if_removed(item, back))
        if why := only_copy(item):
            parts.append(Text(f"! This may be the only copy: {', '.join(why)}.", p.risk))
    return Group(*parts)


def about_group(name: str, members: Sequence[Item], palette: Palette) -> RenderableType:
    size, tokens = sum(i.size or 0 for i in members), tokens_text(members)
    said = [plural(len(members), "item"), f"{sum(i.suggested for i in members)} suggested"]
    said += [f"{size_text(size)} on disk"] if size else []
    said += [tokens] if tokens else []
    return Group(
        Text(name, f"bold {palette.fg}"),
        *(Text(line, palette.dim) for line in said),
        Text("\nspace picks everything here that you didn't mark to keep and that isn't locked.", palette.fg),
    )
