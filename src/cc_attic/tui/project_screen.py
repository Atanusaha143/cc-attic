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
from cc_attic.inventory import Inventory, apply_marks, judge_files, look_inside
from cc_attic.model import Item, Kind
from cc_attic.preview import preview
from cc_attic.scan.parts import Group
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
    ("t", "move what you picked to the Trash. It asks first", ("t",)),
    ("u", "undo the last move", ("u",)),
    ("a", "pick everything the list shows, such as what a search found", ("a",)),
    ("o", "show only what looks unused. Again: show everything", ("o",)),
    ("p", "read it", ("p",)),
    ("i", "all details", ("i",)),
    ("k", "keep it. Again: stop keeping it", ("k",)),
    ("s", "sort by date, size or name", ("s",)),
    ("/", "search in this project", ("slash",)),
    ("?", "this help", ("question_mark",)),
    ("esc", "back to the list. What you picked stays picked", ("escape",)),
    ("q", "quit", ("q",)),
]
SETTINGS = "Settings and instructions"
ABOUT = {
    "chats": "Your chats with Claude in this project. Their subagents' chats and file history belong to them.",
    "specs": "Markdown files in folders for specs, plans or designs, or named like one.",
    "docs": "Other Markdown files that Claude made here, according to the chats.",
    "other": "Markdown files that git doesn't have. They may be your own notes, so they are never suggested.",
    "output": "Folders that tools wrote. Only those marked so can be made again.",
    "setup": "Skills, agents, commands and rules of this project. Its settings are never removed.",
    "memory": "What Claude remembers about this project. It's never removed.",
}


class ProjectScreen(Browser[set[str]]):
    KEYS = KEYS
    PLACEHOLDER = "Search in this project. enter: go to the list, esc: clear"
    BINDINGS = [
        Binding("a", "pick_shown", show=False),
        Binding("o", "only_unused", show=False),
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
        self._nested: set[str] = set()  # what is below a kind in Claude's setup
        self._looking = True
        self.only_unused = False

    def on_mount(self) -> None:
        self._look_inside()

    @work(thread=True)
    def _look_inside(self) -> None:
        worker = get_current_worker()
        groups = look_inside(self._inv, self.app.env, self.project, self.app.store)
        if not worker.is_cancelled:
            self.app.call_from_thread(self._show_groups, groups)

    def _show_groups(self, groups: list[Group]) -> None:
        first, self._looking = self._looking, False
        self.groups = [g for g in groups if g.items]
        self.selected &= {self.project.id, *(i.id for g in groups for i in g.items if not i.lock and not i.kept)}
        self.rebuild(to_top=first)

    def picked_things(self) -> list[Item]:
        return self.picked_items()

    def after_moving(self) -> None:
        if self.project.path and not self.project.path.exists():
            self.dismiss(set())
        else:
            self._look_inside()

    def picked_items(self) -> list[Item]:
        every = [self.project, *(i for g in self.groups for i in g.items)]
        return [i for i in every if i.id in self.selected]

    def unused(self) -> list[Item]:
        return [i for g in self.groups for i in g.items if i.suggested]

    # the list

    def _sorted(self, items: Iterable[Item]) -> list[Item]:
        def date(item: Item) -> float:
            when = item.use.last if item.use else item.added
            return -when.timestamp() if when else 0

        key = {"date": date, "size": lambda i: -(i.size or 0), "name": lambda i: i.name.lower()}[self.sort_by]
        return sorted(items, key=key)

    def make_rows(self) -> list[Row]:
        rows: list[Row] = []
        self._nested = set()
        for group in self.groups:
            shown = [i for i in group.items if i.suggested or not self.only_unused]
            shown = [i for i in shown if not self.search or self.matches(i.name, i.what, self._place(i))]
            if shown:
                rows.append(Row(f"group:{group.key}", group.label, members=shown))
                if self._all_open or group.key in self._opened:
                    kinds = self._by_kind(shown) if group.key == "setup" else {}
                    for kind, members in kinds.items() if len(kinds) > 1 else [("", shown)]:
                        if kind:
                            rows.append(Row(f"group:setup/{kind}", kind, members=members))
                            self._nested |= {i.id for i in members}
                        rows += [Row(i.id, i.name, i) for i in self._sorted(members)]
                    rows[-1].last = True
        if not self._all_open and not self._looking:
            rows.append(Row(self.project.id, WHOLE, self.project))
        return rows

    @staticmethod
    def _by_kind(items: Iterable[Item]) -> dict[str, list[Item]]:
        """Claude's setup in a project holds several kinds of things, which are easier to read apart."""
        names = {Kind.SKILL: "Skills", Kind.AGENT: "Agents", Kind.COMMAND: "Commands"}
        found: dict[str, list[Item]] = {name: [] for name in (*names.values(), "Rules", SETTINGS)}
        for item in items:
            found[names.get(item.kind) or ("Rules" if item.name.startswith("rules/") else SETTINGS)].append(item)
        return {name: members for name, members in found.items() if members}

    @property
    def _all_open(self) -> bool:
        return bool(self.search) or self.only_unused

    def _place(self, item: Item) -> str:
        """Where in the project it is."""
        root = self.project.path
        return str(item.path.relative_to(root)) if item.path and root and item.path.is_relative_to(root) else ""

    def nothing(self) -> str:
        if self._looking:
            return "Looking inside..."
        return (
            f'Nothing found for "{self.search}".' if self.search else "Nothing here looks unused. esc: show everything"
        )

    def card(self, row: Row) -> Card:
        p, sign, item = self.palette, self.sign(self.mark(row)), row.item
        if item is None:
            key = row.id.partition(":")[2]
            if "/" in key:  # a kind inside Claude's setup, which is always open
                left = Text.assemble("  ", sign, (row.name, f"bold {p.fg}"), (f"  {len(row.members)}", p.dim))
                first = row.id == next(r.id for r in self.rows if r.id.startswith("group:setup/"))
                return Card([*([] if first else self.gap()), (left, Text())])
            fold = "▾" if self._all_open or key in self._opened else "▸"
            picked = sum(i.id in self.selected for i in row.members)
            size = sum(i.size or 0 for i in row.members)
            left = Text.assemble(sign, (f"{fold} {row.name}", f"bold {p.fg}"), (f"  {len(row.members)}", p.dim))
            unused = sum(i.suggested for i in row.members)
            text = f"{unused} unused" if unused else "protected" if key == "memory" else ""
            more = Text(f"{picked} picked" if picked else text, p.accent if picked or unused else p.dim)
            return Card([(left, Text.assemble(more, (f"{size_text(size):>10}", p.dim))), *self.gap()])
        if item is self.project:
            left = Text.assemble(sign, (row.name, f"bold {p.fg}"))
            return Card([(left, Text.assemble(("includes your code", p.risk), (f"{size_text(item.size):>10}", p.dim)))])
        when = item.use.last if item.use else item.added
        date = day(when, self.app.now()) if when else ""
        title = item.what if item.what and item.what != item.name and item.kind is not Kind.CHAT else ""
        name = (clean(item.name), p.dim if item.lock else p.fg)
        indent = "    " if item.id in self._nested else "  "
        left = Text.assemble(indent, sign, name, (f"  {clean(title)}" if title else "", p.dim))
        why = "kept" if item.kept else item.lock or ("unused" if item.suggested else ", ".join(item.labels[:1]))
        colour = p.good if item.kept else p.accent if item.suggested else p.dim
        right = Text.assemble((clean(why, 24), colour), (f"{date:>14}{size_text(item.size):>9}", p.dim))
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
        if unused := self.unused():
            size = size_text(sum(i.size or 0 for i in unused))
            looks = "file looks" if len(unused) == 1 else "files look"
            say.append(f"\n{len(unused)} {looks} unused, {size}", p.accent)
            say.append(". o: show everything" if self.only_unused else ". o: show only those", p.dim)
        say.append(f", by {self.sort_by}" if self.sort_by != SORTS[0] else "", p.dim)
        self.query_one("#say", Static).update(say)
        super().show_around()

    def show_bars(self) -> None:
        p, picked = self.palette, self.picked_items()
        size = sum(i.size or 0 for i in picked)
        text = Text.assemble((f"{len(picked)} picked", "bold"), f" in {self.project.name}")
        text.append(f"     {size_text(size)} to free" if size else "")
        self.query_one(PickedBar).add_up(p, text if picked else None, "t  move to Trash")
        keys = [("space", "pick"), ("t", "move to Trash")]
        keys += [("u", "undo")] if self.app.mover.can_undo else []
        keys += [("enter", "open"), ("p", "read"), ("/", "search"), ("k", "keep"), ("a", "pick what's shown")]
        keys += [("?", "all keys"), ("s", "sort"), ("esc", "back")]
        self.query_one(KeyBar).show(p, keys)

    def details(self) -> RenderableType:
        p, row = self.palette, self.current
        if row is None:
            return Text()
        if row.item is None:
            about = ABOUT[row.id.partition(":")[2].partition("/")[0]]
            title = Text(row.name, f"bold {p.fg}")
            return Stack(title, Text(plural(len(row.members), "item"), p.dim), Text(f"\n{about}", p.fg))
        back = self.app.mover.trash.way_back(row.item.kind)
        about = about_item(row.item, self.app.env, p, self.app.now(), back)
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
        judge_files(self._inv, self.project, items)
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
            self._opened ^= {row.id.partition(":")[2].partition("/")[0]}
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
        if self.saved(lambda: [self.app.store.keep(i.id, on) for i in items]):
            self.marks_changed(items)

    def action_only_unused(self) -> None:
        self.only_unused = not self.only_unused
        self.rebuild(to_top=True)

    def action_sort(self) -> None:
        self.sort_by = SORTS[(SORTS.index(self.sort_by) + 1) % len(SORTS)]
        self.rebuild()

    def action_back(self) -> None:
        if self.searching:
            super().action_back()
        elif self.only_unused:
            self.action_only_unused()
        else:
            self.dismiss(self.selected)
