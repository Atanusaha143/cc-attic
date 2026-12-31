"""One project, opened: choose single chats, documents and folders in it."""

from __future__ import annotations

from collections.abc import Iterable

from rich.console import Group as Stack
from rich.console import RenderableType
from rich.text import Text
from textual import work
from textual.binding import Binding
from textual.widgets import Static
from textual.worker import get_current_worker

from cc_attic.facts import plural
from cc_attic.files import clean
from cc_attic.inventory import Inventory, apply_marks
from cc_attic.model import Item, Kind
from cc_attic.preview import preview
from cc_attic.scan.parts import Group, project_parts
from cc_attic.tui.browser import Browser, Keys, Row
from cc_attic.tui.details import about_item
from cc_attic.tui.dialogs import TextDialog
from cc_attic.tui.look import Card, HeaderBar, KeyBar, PickedBar
from cc_attic.words import day, size_text

SORTS = ["date", "size", "name"]
WHOLE = "Whole project folder"
PEEK = 14  # lines of a file next to the list
KEYS: Keys = [
    ("↑ ↓", "move", ("down", "up")),
    ("space", "pick or unpick. On a group: everything in it", ("space",)),
    ("enter", "open or fold", ("enter",)),
    ("a", "pick everything the list shows, such as what a search found", ("a",)),
    ("p", "read it", ("p",)),
    ("i", "all details", ("i",)),
    ("k", "keep it. Again: stop keeping it", ("k",)),
    ("s", "sort by date, size or name", ("s",)),
    ("/", "search in this project", ("slash",)),
    ("?", "this help", ("question_mark",)),
    ("esc", "back to the list. What you picked stays picked", ("escape",)),
    ("q", "quit", ("q",)),
]
ABOUT = {
    "chats": "Your chats with Claude in this project. Their subagents' chats and file history belong to them.",
    "specs": "Markdown files in folders called specs or plans, and in docs/superpowers.",
    "docs": "Other Markdown files that Claude made here, according to the chats.",
    "output": "Folders that tools wrote. Only those marked so can be made again.",
    "setup": "Skills, agents, commands and rules of this project. Its settings are never removed.",
    "memory": "What Claude remembers about this project. It's never removed.",
}


class ProjectScreen(Browser[set[str]]):
    KEYS = KEYS
    PLACEHOLDER = "Search in this project. enter: go to the list, esc: clear"
    BINDINGS = [
        Binding("a", "pick_shown", show=False),
        Binding("p", "preview", show=False),
        Binding("k", "keep", show=False),
        Binding("s", "sort", show=False),
    ]

    def __init__(self, project: Item, inv: Inventory, picked: set[str]) -> None:
        super().__init__()
        self.project, self._inv = project, inv
        self.selected = set(picked)
        self.groups: list[Group] = []
        self.sort_by = SORTS[0]
        self._opened: set[str] = set()
        self._looking = True

    def on_mount(self) -> None:
        self._look_inside()

    @work(thread=True)
    def _look_inside(self) -> None:
        worker = get_current_worker()
        groups = project_parts(self.app.env, self._inv.usage, self.project, self.app.store)
        if not worker.is_cancelled:
            self.app.call_from_thread(self._show_groups, groups)

    def _show_groups(self, groups: list[Group]) -> None:
        self.groups, self._looking = [g for g in groups if g.items], False
        self.selected &= {self.project.id, *(i.id for g in groups for i in g.items if not i.lock and not i.kept)}
        self.rebuild(to_top=True)

    def picked_items(self) -> list[Item]:
        every = [self.project, *(i for g in self.groups for i in g.items)]
        return [i for i in every if i.id in self.selected]

    # the list

    def _sorted(self, items: Iterable[Item]) -> list[Item]:
        def date(item: Item) -> float:
            when = item.use.last if item.use else item.added
            return -when.timestamp() if when else 0

        key = {"date": date, "size": lambda i: -(i.size or 0), "name": lambda i: i.name.lower()}[self.sort_by]
        return sorted(items, key=key)

    def make_rows(self) -> list[Row]:
        rows = []
        for group in self.groups:
            shown = [i for i in group.items if not self.search or self.matches(i.name, i.what, self._place(i))]
            if shown:
                rows.append(Row(f"group:{group.key}", group.label, members=shown))
                if self.search or group.key in self._opened:
                    rows += [Row(i.id, i.name, i) for i in self._sorted(shown)]
                    rows[-1].last = True
        if not self.search and not self._looking:
            rows.append(Row(self.project.id, WHOLE, self.project))
        return rows

    def _place(self, item: Item) -> str:
        """Where in the project it is."""
        root = self.project.path
        return str(item.path.relative_to(root)) if item.path and root and item.path.is_relative_to(root) else ""

    def nothing(self) -> str:
        return "Looking inside..." if self._looking else f'Nothing found for "{self.search}".'

    def card(self, row: Row) -> Card:
        p, sign, item = self.palette, self.sign(self.mark(row)), row.item
        if item is None:
            key = row.id.partition(":")[2]
            fold = "▾" if self.search or key in self._opened else "▸"
            picked = sum(i.id in self.selected for i in row.members)
            size = sum(i.size or 0 for i in row.members)
            left = Text.assemble(sign, (f"{fold} {row.name}", f"bold {p.fg}"), (f"  {len(row.members)}", p.dim))
            more = Text(
                f"{picked} picked" if picked else "protected" if key == "memory" else "", p.accent if picked else p.dim
            )
            return Card([(left, Text.assemble(more, (f"{size_text(size):>10}", p.dim))), *self.gap()])
        if item is self.project:
            left = Text.assemble(sign, (row.name, f"bold {p.fg}"))
            return Card([(left, Text.assemble(("includes your code", p.risk), (f"{size_text(item.size):>10}", p.dim)))])
        when = item.use.last if item.use else item.added
        date = day(when, self.app.now()) if when else ""
        title = item.what if item.what and item.what != item.name and item.kind is not Kind.CHAT else ""
        name = (clean(item.name), p.dim if item.lock else p.fg)
        left = Text.assemble("  ", sign, name, (f"  {clean(title)}" if title else "", p.dim))
        why = "kept" if item.kept else item.lock or ", ".join(item.labels[:1])
        right = Text.assemble(
            (clean(why, 24), p.good if item.kept else p.dim), (f"{date:>14}{size_text(item.size):>9}", p.dim)
        )
        return Card([(left, right), *(self.gap() if row.last else [])])

    # around the list

    def show_around(self) -> None:
        p = self.palette
        self.query_one(HeaderBar).title(p, self.project.name, Text(f"{self.app.env.short(self.project.path)} ", p.dim))
        found = sum(len(r.members) for r in self.rows)
        if self.search:
            say = Text.assemble((f"{found} found", f"bold {p.fg}"), (f'\nfor "{self.search}"', p.dim))
        else:
            what = clean(self.project.what) if self.project.what else ""
            say = Text.assemble((clean(self.project.name), f"bold {p.fg}"), (f"\n{what}" if what else "", p.dim))
        say.append(f", by {self.sort_by}" if self.sort_by != SORTS[0] else "", p.dim)
        self.query_one("#say", Static).update(say)
        super().show_around()

    def show_bars(self) -> None:
        p, picked = self.palette, self.picked_items()
        size = sum(i.size or 0 for i in picked)
        text = Text.assemble((f"{len(picked)} picked", "bold"), f" in {self.project.name}")
        text.append(f"     {size_text(size)} to free" if size else "")
        self.query_one(PickedBar).add_up(p, text if picked else None)
        keys = [("↑↓", "move"), ("space", "pick"), ("enter", "open"), ("p", "read"), ("k", "keep"), ("/", "search")]
        keys += [("a", "pick what's shown"), ("s", "sort"), ("?", "all keys"), ("esc", "back")]
        self.query_one(KeyBar).show(p, keys)

    def details(self) -> RenderableType:
        p, row = self.palette, self.current
        if row is None:
            return Text()
        if row.item is None:
            about = ABOUT[row.id.partition(":")[2]]
            title = Text(row.name, f"bold {p.fg}")
            return Stack(title, Text(plural(len(row.members), "item"), p.dim), Text(f"\n{about}", p.fg))
        trash_days = self._inv.settings["trash_days"]
        about = about_item(row.item, self.app.env, p, self.app.now(), trash_days)
        if row.item is self.project or row.item.kind is Kind.CHAT:
            return about
        lines = preview(row.item).splitlines()
        text = "\n".join(line[:300] for line in lines[:PEEK]) + ("\n..." if len(lines) > PEEK else "")
        return Stack(about, Text("\nHow it starts", f"bold {p.dim}"), Text(text, p.dim))

    # picking

    def pick(self, ids: set[str], off: bool) -> None:
        if not off:  # the whole folder already holds everything else
            self.selected = set() if self.project.id in ids else self.selected - {self.project.id}
        super().pick(ids, off)

    def why_not(self, row: Row) -> tuple[str, str]:
        if row.id == "group:memory":
            return "Protected", "Memory is never removed."
        return super().why_not(row)

    def marks_changed(self, items: Iterable[Item]) -> None:
        for item in items:
            apply_marks(self.app.store, item)
        apply_marks(self.app.store, self.project)
        if self.project.extra.get("kept_inside"):
            self.selected.discard(self.project.id)
        self.selected -= {i.id for i in items if i.kept}
        self.rebuild()

    # keys

    def action_open(self) -> None:
        row = self.current
        if row is None:
            return
        if row.item is None:
            self._opened ^= {row.id.partition(":")[2]}
            self.rebuild()
        elif row.item is not self.project:
            self.action_preview()

    def action_pick_shown(self) -> None:
        shown = {
            r.id for r in self.rows if r.item and r.item is not self.project and not r.item.lock and not r.item.kept
        }
        if shown:
            self.pick(shown, off=False)
            self.show_marks()
        else:
            self.notify("Open a group with enter, or search first.", title="Nothing to pick")

    def action_preview(self) -> None:
        row = self.current
        if row is None or row.item is None or row.item is self.project:
            self.notify("Go to one file or chat to read it.", title="Nothing to read")
            return
        p = self.palette
        title = Text(f"{clean(self._place(row.item) or row.name)}\n", f"bold {p.fg}")
        self.app.push_screen(TextDialog(Stack(title, Text(preview(row.item), p.fg)), tall=True))

    def action_keep(self) -> None:
        row = self.current
        if row is None or row.item is self.project:
            return
        items = [row.item] if row.item else list(row.members)
        on = not all(i.kept for i in items)
        for item in items:
            self.app.store.keep(item.id, on)
        self.marks_changed(items)

    def action_sort(self) -> None:
        self.sort_by = SORTS[(SORTS.index(self.sort_by) + 1) % len(SORTS)]
        self.rebuild()

    def action_back(self) -> None:
        if self.searching:
            super().action_back()
        else:
            self.dismiss(self.selected)
