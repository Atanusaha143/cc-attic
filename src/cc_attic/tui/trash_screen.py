"""The Trash: what is in it, how long it stays, and the way back."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import ClassVar

from rich.console import Group as Stack
from rich.console import RenderableType
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Static
from textual.widgets.option_list import Option

from cc_attic.facts import plural
from cc_attic.files import clean
from cc_attic.model import Kind
from cc_attic.trash import Entry, Moved
from cc_attic.tui.browser import Browser, Keys, Row
from cc_attic.tui.look import Card, HeaderBar, ItemList, KeyBar, PickedBar
from cc_attic.words import day, days_left, size_text

SOON = 7  # days
KEYS: Keys = [
    ("↑ ↓", "move", ("down", "up")),
    ("r", "restore it. On one file of several: only that file", ("r",)),
    ("enter", "show the files in it", ("enter",)),
    ("x", "delete it now. It asks first", ("x",)),
    ("e", "empty the Trash. It asks first", ("e",)),
    ("+", "keep it 30 days longer", ("plus",)),
    ("i", "all details", ("i",)),
    ("/", "search in the Trash", ("slash",)),
    ("?", "this help", ("question_mark",)),
    ("esc", "back to the list", ("escape",)),
    ("q", "quit", ("q",)),
]
WHAT = {
    Kind.PLUGIN: "Restoring installs it again, which may bring a newer version.",
    Kind.MCP: "Restoring sets it up again. You may need to sign in to it again.",
    Kind.MARKETPLACE: "Restoring adds it again from where it came from.",
}


@dataclass
class TrashRow(Row):
    entry: Entry | None = None
    moved: Moved | None = None  # one of several files in an entry


class TrashScreen(Browser[None]):
    KEYS = KEYS
    PLACEHOLDER = "Search in the Trash. enter: go to the list, esc: clear"
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("r", "restore", show=False),
        Binding("x", "delete", show=False),
        Binding("e", "empty", show=False),
        Binding("plus", "more_time", show=False),
        Binding("z", "back", show=False),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.entries: list[Entry] = []
        self._opened: set[str] = set()

    def on_mount(self) -> None:
        self.after_moving()

    def after_moving(self) -> None:
        self.entries = self.app.mover.trash.entries()
        self.rebuild()

    @property
    def here(self) -> TrashRow | None:
        row = self.current
        return row if isinstance(row, TrashRow) else None

    # the list

    def make_rows(self) -> list[Row]:
        rows: list[Row] = []
        for entry in self.entries:
            if self.search and not self.matches(entry.title, *(str(i.src) for i in entry.items)):
                continue
            rows.append(TrashRow(entry.id, entry.title, entry=entry))
            if entry.id in self._opened:
                files = [TrashRow(f"{entry.id}:{i.stored}", i.src.name, entry=entry, moved=i) for i in entry.items]
                rows += files
        return rows

    def nothing(self) -> str:
        return f'Nothing found for "{self.search}".' if self.search else "The Trash is empty."

    def _left(self, entry: Entry) -> tuple[str, bool]:
        """How long it stays, and whether that needs attention."""
        if entry.state == "deleting":
            return "partly deleted", True
        if entry.expires is None or not self.app.store.settings["trash_days"]:
            return "stays", False
        days = days_left(entry.expires, self.app.now())
        if days <= 0:
            return "expired, asks" if entry.only_copy else "expired", True
        return f"{plural(days, 'day')} left", days <= SOON

    def _from(self, entry: Entry) -> str:
        short = self.app.env.short
        if not entry.items:
            return f"was {WHAT_IT_WAS.get(entry.kind, entry.kind)}"
        if len(entry.items) > 1:
            many = plural(len(entry.items), "thing" if entry.kind == Kind.PROJECT else "file")
            folders = {i.src.parent for i in entry.items}
            return f"{many} in {short(folders.pop())}" if len(folders) == 1 else f"{many}, {short(entry.items[0].src)}"
        return short(entry.items[0].src)

    def card(self, row: Row) -> Card:
        p = self.palette
        if not isinstance(row, TrashRow) or row.entry is None:
            return Card([(Text(row.name), Text())])
        entry = row.entry
        if row.moved:
            left = Text.assemble(
                "    ", (clean(row.name), p.fg), (f"  {self.app.env.short(row.moved.src.parent)}", p.dim)
            )
            last = row.moved is entry.items[-1]
            return Card([(left, Text(f"{size_text(row.moved.size):>10}", p.dim)), *(self.gap() if last else [])])
        text, stress = self._left(entry)
        opens = "▾ " if entry.id in self._opened else "▸ " if len(entry.items) > 1 else "  "
        left = Text.assemble((opens, p.dim), (clean(entry.title), f"bold {p.fg}"))
        size = size_text(entry.size) if entry.items else ""
        right = Text.assemble((text, p.accent if stress else p.dim), (f"{size:>10}", p.dim))
        note = Text("may be the only copy", p.risk) if entry.only_copy else Text()
        gap = [] if entry.id in self._opened else self.gap()
        return Card([(left, right), (Text(f"  {clean(self._from(entry))}", p.dim), note), *gap])

    # around the list

    def show_around(self) -> None:
        p, days = self.palette, self.app.store.settings["trash_days"]
        when = f"deleted {days} days after they were moved" if days else "never deleted by itself"
        self.query_one(HeaderBar).title(p, "Trash", Text(f"{when} ", p.dim) if self.app.size.width >= 84 else None)
        size = sum(e.size for e in self.entries)
        say = Text.assemble((f"{plural(len(self.entries), 'thing')}, {size_text(size)}", f"bold {p.fg}"))
        say.append("\nDeleting them frees the space. r puts one back." if self.entries else "\n", p.dim)
        self.query_one("#say", Static).update(say if self.entries else Text("Trash", f"bold {p.fg}"))
        super().show_around()

    def show_bars(self) -> None:
        self.query_one(PickedBar).display = False
        keys = [("↑↓", "move"), ("r", "restore"), ("x", "delete now"), ("e", "empty"), ("+", "30 more days")]
        self.query_one(KeyBar).show(self.palette, [*keys, ("enter", "files"), ("?", "all keys"), ("esc", "back")])

    def details(self) -> RenderableType:
        p, row = self.palette, self.here
        if row is None or row.entry is None:
            return Text()
        entry = row.entry
        kind = WHAT_IT_WAS.get(entry.kind, "")
        parts = [Text(clean(entry.title), f"bold {p.fg}"), Text(kind[2:].capitalize() if kind else "", p.dim)]
        parts.append(Text(f"\nMoved here {day(entry.removed, self.app.now())}", p.fg))
        parts.append(Text(self._left(entry)[0].capitalize(), p.fg))
        if entry.only_copy:
            parts.append(Text("\n! This may be the only copy. It's never deleted without asking you.", p.risk))
        if entry.kind in WHAT:
            parts.append(Text(f"\n{WHAT[Kind(entry.kind)]}", p.fg))
        if entry.items:
            parts.append(Text("\nIt came from", f"bold {p.dim}"))
            parts += [Text(clean(self.app.env.short(i.src), 200), p.dim) for i in entry.items[:12]]
            parts += [Text(f"and {len(entry.items) - 12} more", p.dim)] if len(entry.items) > 12 else []
        return Stack(*parts)

    # keys

    def toggle(self) -> bool:
        return False  # nothing is picked here: every key works on the row with the cursor

    def action_trash(self) -> None:
        self.notify("Press x to delete it now.", title="It's in the Trash already")

    def action_open(self) -> None:
        row = self.here
        if row and row.entry and len(row.entry.items) > 1:
            self._opened ^= {row.entry.id}
            self.rebuild()

    def action_restore(self) -> None:
        row = self.here
        if self.app.mover.allowed() and row and row.entry:
            self.app.mover.restore(row.entry, [row.moved.stored] if row.moved else None, self.after_moving)

    def action_delete(self) -> None:
        row = self.here
        if not self.app.mover.allowed() or row is None or row.entry is None:
            return
        if row.moved and len(row.entry.items) > 1:
            self.notify("Restore what you want to keep, then delete the rest.", title="Files go together")
            return
        self.app.mover.ask_delete([row.entry], f"Delete {row.entry.title} for good?", self.after_moving)

    def action_empty(self) -> None:
        if self.app.mover.allowed() and self.entries:
            many = f"all {len(self.entries)} things" if len(self.entries) > 1 else self.entries[0].title
            self.app.mover.ask_delete(self.entries, f"Delete {many} for good?", self.after_moving)

    def action_more_time(self) -> None:
        row = self.here
        if self.app.mover.allowed() and row and row.entry:
            self.app.mover.extend(row.entry, self.after_moving)

    def action_back(self) -> None:
        if self.searching:
            super().action_back()
        else:
            self.dismiss()


WHAT_IT_WAS = {
    "skill": "a skill", "agent": "an agent", "command": "a command", "plugin": "a plugin", "mcp": "an MCP server",
    "marketplace": "a plugin marketplace", "project": "a project", "chat": "a chat", "doc": "a document",
    "output": "a folder that a tool wrote", "setup": "part of a project's setup", "several": "several things",
    "job": "a background job",
}  # fmt: skip


# what expired and may be the only copy

LATER, KEEP, RESTORE, DELETE = "later", "keep", "restore", "delete"
ANSWERS = {LATER: "decide later", KEEP: "keep 30 more days", RESTORE: "restore", DELETE: "delete for good"}


class ExpiredDialog(ModalScreen[dict[str, str]]):
    """Asks what to do with each possible only copy that has expired. Until the user says otherwise, it stays."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "later"),
        Binding("left", "change(-1)", priority=True),
        Binding("right,space", "change(1)", priority=True),
        Binding("enter", "decide", priority=True),
    ]

    def __init__(self, entries: Sequence[Entry], card: Callable[[Entry], tuple[Text, Text]]) -> None:
        super().__init__()
        self.entries, self._card = entries, card
        self.answers = {e.id: LATER for e in entries}

    def compose(self) -> ComposeResult:
        with Vertical(classes="box wide"):
            yield Static(id="expired-title")
            yield ItemList()
            yield Static("←→ change the answer   enter done   esc decide later", classes="gap hint")

    @property
    def list(self) -> ItemList:
        return self.query_one(ItemList)

    def on_mount(self) -> None:
        self.list.focus()
        self.redraw()

    def redraw(self) -> None:
        p, at = self.app.current_theme.variables, self.list.highlighted or 0
        one = len(self.entries) == 1
        title = f"{plural(len(self.entries), 'thing')} in the Trash {'has' if one else 'have'} expired\n"
        about = f"{'It' if one else 'Each'} may be the only copy, so nothing is deleted until you say so."
        if not all(e.only_copy for e in self.entries):
            some = "Some may be the only copy. " if any(e.only_copy for e in self.entries) else ""
            about = f"{some}You haven't used Claude Code since then, so the clock may be wrong. You decide."
        self.query_one("#expired-title", Static).update(
            Text.assemble((title, f"bold {p['attic-fg']}"), (about, p["attic-dim"]))
        )
        options = []
        for entry in self.entries:
            answer = self.answers[entry.id]
            colour = {LATER: p["attic-dim"], DELETE: p["attic-risk"]}.get(answer, p["attic-accent"])
            name, more = self._card(entry)
            options.append(
                Option(Card([(name, Text(f"‹ {ANSWERS[answer]} ›", f"bold {colour}")), (more, Text())]), id=entry.id)
            )
        self.list.styles.max_height = max(4, self.app.size.height * 9 // 10 - 8)
        self.list.set_options(options)
        self.list.highlighted = min(at, len(self.entries) - 1)

    def on_resize(self) -> None:
        if self.is_mounted:
            self.redraw()

    def action_change(self, step: int) -> None:
        at = self.list.highlighted
        if at is not None:
            entry, answers = self.entries[at], [*ANSWERS]
            self.answers[entry.id] = answers[(answers.index(self.answers[entry.id]) + step) % len(answers)]
            self.redraw()

    def on_option_list_option_selected(self) -> None:  # a click
        self.action_change(1)

    def action_decide(self) -> None:
        self.dismiss(self.answers)

    def action_later(self) -> None:
        self.dismiss({})
