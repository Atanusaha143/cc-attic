"""The main screen: shelves on the left, the list in the middle, details on the right."""

from __future__ import annotations

from collections.abc import Iterable

from rich.console import RenderableType
from rich.text import Text
from textual import events
from textual.binding import Binding
from textual.widgets import Static

from cc_attic.facts import EVERYWHERE, full_name, leftover_size, only_copy, plural, sentence, tokens_text
from cc_attic.files import clean
from cc_attic.inventory import HAS_USE, Inventory, apply_marks, drop, judge
from cc_attic.model import Item, Kind, Scope
from cc_attic.report import KINDS, SCOPES
from cc_attic.scan.plugins import sum_up
from cc_attic.tui.browser import Browser, Keys, Row, pickable, units
from cc_attic.tui.details import about_group, about_item, can_be_used
from cc_attic.tui.dialogs import NoteDialog, SettingsDialog
from cc_attic.tui.look import (
    LOCKED,
    NARROW,
    NOT_PICKED,
    PARTLY,
    Card,
    HeaderBar,
    KeyBar,
    PickedBar,
    age_colour,
    headline,
    spread,
)
from cc_attic.tui.project_screen import ProjectScreen
from cc_attic.tui.trash_screen import TrashScreen
from cc_attic.words import size_text, span

SKILL_KINDS = (Kind.SKILL, Kind.AGENT, Kind.COMMAND)
SHELVES: list[tuple[str, tuple[Kind, ...]]] = [
    ("Suggested", ()),
    ("Skills", SKILL_KINDS),
    ("Plugins", (Kind.PLUGIN, Kind.MARKETPLACE)),
    ("MCP servers", (Kind.MCP,)),
    ("Projects", (Kind.PROJECT,)),
    ("Claude data", (Kind.ORPHAN_CHATS, Kind.JOB, Kind.VERSION, Kind.CACHE, Kind.MEMORY)),
    ("Everything", ()),
    ("Trash", ()),
]
SUGGESTED, EVERYTHING, TRASH = 0, len(SHELVES) - 2, len(SHELVES) - 1
SIDE_LINES = [SUGGESTED, None, *range(1, EVERYTHING), None, EVERYTHING, None, TRASH]  # None is an empty line
WORDS = {
    Kind.MARKETPLACE: "marketplace",
    Kind.MCP: "MCP server",
    Kind.ORPHAN_CHATS: "chats",
    Kind.JOB: "background job",
    Kind.VERSION: "Claude Code version",
    Kind.CACHE: "stored data",
    Kind.MEMORY: "memory",
}  # what an item is, where its own kind doesn't say it
AROUND = 77  # columns that the other two boxes, the borders, the cursor and the scrollbar take
SORTS = ["last use", "suggested", "size", "cost", "name"]  # the first is the usual one: longest unused on top
GROUPS = ["scope", "source", "none"]
NO_SOURCE = "No known source"
KEYS: Keys = [
    ("↑ ↓", "move", ("down", "up")),
    ("← →", "go to the shelves, and back to the list. In a small window: previous or next shelf", ("left", "right")),
    ("1 to 7", "go to a shelf", tuple("1234567")),
    ("space", "pick or unpick. On a group: everything in it", ("space",)),
    ("enter", "open a project or a plugin, or fold a group", ("enter",)),
    ("t", "move what you picked to the Trash. It asks first", ("t",)),
    ("u", "undo the last move", ("u",)),
    ("z", "open the Trash", ("z",)),
    ("o", "turn a plugin off, or on again. It asks first", ("o",)),
    ("i", "all details", ("i",)),
    ("k", "keep it, so it's never suggested. Again: stop keeping it", ("k",)),
    ("K", "show only what you keep", ("K",)),
    ("n", "write a note about what it was", ("n",)),
    ("c", "show one scope, then the next", ("c",)),
    ("g", "group by scope, by source, or not at all", ("g",)),
    ("s", "sort by last use, suggested first, size, cost or name", ("s",)),
    ("/", "search everything", ("slash",)),
    ("esc", "clear the search", ("escape",)),
    ("r", "look again", ("r",)),
    (",", "settings", ("comma",)),
    ("?", "this help", ("question_mark",)),
    ("q", "quit", ("q",)),
]


def _inside_project(item: Item) -> bool:
    """Whether its size is already part of its project's size."""
    return bool(item.project and item.path and item.path != item.project and item.path.is_relative_to(item.project))


class Side(Static, can_focus=True):
    """The shelves. The list follows while you move through them."""

    BINDINGS = [
        Binding("up", "screen.next_shelf(-1)", show=False),
        Binding("down", "screen.next_shelf(1)", show=False),
        Binding("enter", "screen.right", show=False),
    ]

    def on_click(self, event: events.Click) -> None:
        at = event.get_content_offset(self)
        shelf = SIDE_LINES[at.y] if at and at.y < len(SIDE_LINES) else None
        if shelf is not None and isinstance(self.screen, ListScreen):
            self.screen.action_shelf(shelf)


class ListScreen(Browser[None]):
    KEYS = KEYS
    SIDE = Side
    PLACEHOLDER = "Search everything. enter: go to the list, esc: clear"
    BINDINGS = [
        *(Binding(str(n + 1), f"shelf({n})", show=False) for n in range(TRASH)),
        Binding("left", "left", show=False),
        Binding("right", "right", show=False),
        Binding("k", "keep", show=False),
        Binding("o", "turn", show=False),
        Binding("z", "open_trash", show=False),
        Binding("K", "only_kept", show=False),
        Binding("n", "note", show=False),
        Binding("comma", "settings", show=False),
        Binding("c", "scope", show=False),
        Binding("g", "group", show=False),
        Binding("s", "sort", show=False),
        Binding("r", "again", show=False),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.inv: Inventory | None = None
        self.shelf = SUGGESTED
        self.scope_filter: Scope | None = None
        self.only_kept = False
        self.group_by, self.sort_by = GROUPS[0], SORTS[0]
        self._folded: set[str] = set()
        self._opened: set[str] = set()
        self.inside: dict[str, list[Item]] = {}  # what is picked inside each project
        self._ready: list[str] = []
        self._busy = "Looking around"

    # parts of the screen

    def on_mount(self) -> None:
        self.set_interval(0.15, self.flush)

    @property
    def kind_filter(self) -> tuple[Kind, ...]:
        return SHELVES[self.shelf][1]

    # what the app hands over

    def say_busy(self, text: str) -> None:
        self._busy = text
        if self.inv is None:
            self.rebuild()
        else:
            self._show_header()

    def show(self, inv: Inventory) -> None:
        self.app.inv = self.inv = inv
        self._ready.clear()
        self._busy = "Working out sizes"
        self.selected &= {u.id for i in inv.items for u in pickable(i)}
        self.inside = {k: parts for k, parts in self.inside.items() if any(i.id == k for i in inv.items)}
        self.rebuild()

    def ready(self, item: Item) -> None:
        """Called from another thread for each item that is complete."""
        self._ready.append(item.id)

    def flush(self) -> None:
        """Shows what came in. A few times a second, not once for each of hundreds of items."""
        if not self._ready or not self.is_mounted:
            return
        done, self._ready = set(self._ready), []
        for index, row in enumerate(self.rows):
            if row.item and (row.parent or row.item).id in done or any(m.id in done for m in row.members):
                self.list.replace_option_prompt_at_index(index, self.card(row))
        self.show_around()

    def finished(self) -> None:
        self._busy = ""
        self._ready.clear()
        self.rebuild(to_top=not self.list.highlighted)  # sizes change the order; follow only a cursor that was moved

    # which items are in the list

    def _on_shelf(self, shelf: int) -> list[Item]:
        items = self.inv.items if self.inv and shelf != TRASH else []
        kinds = SHELVES[shelf][1]
        return [i for i in items if (i.kind in kinds if kinds else shelf == EVERYTHING or i.suggested)]

    def _matches(self, item: Item) -> bool:
        env = self.app.env
        places = [env.short(p) for p in (item.path, item.project) if p]
        text = " ".join([item.name, item.what, item.source or "", *places, *(c.name for c in item.children)])
        return self.matches(text)

    def shown_items(self) -> list[Item]:
        if self.search:
            items = [i for i in (self.inv.items if self.inv else []) if self._matches(i)]
        elif self.only_kept:
            items = [i for i in (self.inv.items if self.inv else []) if any(u.kept for u in (i, *i.children))]
        else:
            items = [i for i in self._on_shelf(self.shelf) if self.scope_filter in (None, i.scope)]
        order = {
            "size": lambda i: -(i.size or 0),
            "last use": lambda i: i.use.last.timestamp() if i.use and i.use.last else 0,
            "cost": lambda i: -(i.cost or 0),
            "name": lambda i: i.name.lower(),
        }.get(self.sort_by)
        return sorted(items, key=order) if order else items

    def _heading(self, item: Item) -> str:
        if self.search or self.only_kept or self.group_by == "none":
            return ""
        if self.group_by == "source" and item.kind in HAS_USE:
            return item.source or NO_SOURCE
        if self.group_by == "source" or SHELVES[self.shelf][0] == "Claude data":
            return KINDS[item.kind]
        return SCOPES[item.scope] if self.kind_filter and item.scope is not Scope.NONE else ""

    def make_rows(self) -> list[Row]:
        groups: dict[str, list[Item]] = {}
        for item in self.shown_items():
            groups.setdefault(self._heading(item), []).append(item)
        last = list(SCOPES.values()) if self.group_by == "scope" else [NO_SOURCE]
        rows = []
        for name in sorted(groups, key=lambda n: last.index(n) if n and n in last else -1):
            if name:
                rows.append(Row(f"group:{name}", name, members=groups[name]))
                if name in self._folded:
                    rows[-1].last = True
                    continue
            for item in groups[name]:
                rows.append(Row(item.id, item.name, item))
                if item.id in self._opened:
                    rows += [Row(c.id, c.name, c, item) for c in item.children]
            rows[-1].last = True
        return rows

    # drawing

    def card(self, row: Row) -> Card:
        p, sign, item, wide = self.palette, self.sign(self.mark(row)), row.item, self.is_wide()
        gap = self.gap() if row.last or not wide else []  # one line each, and space between the groups
        if item is None:
            fold = "▸" if row.name in self._folded else "▾"
            size = sum(i.size or 0 for i in row.members)
            left = Text.assemble(
                sign, (f"{fold} {clean(row.name)}", f"bold {p.cool}"), (f"  {len(row.members)}", p.dim)
            )
            return Card([(left, Text(size_text(size) if size else "", p.dim)), *gap])
        if row.parent:
            left = Text.assemble("  ", sign, (clean(row.name), p.dim if item.lock else p.fg))
            return Card([(left, Text("shared" if item.lock else item.state, p.dim)), *gap])
        number, stress = headline(item)
        more = f"  {word}" if wide and (word := self._word(item)) else ""
        more += f"  in {clean(item.project.name)}" if item.project and item.kind in HAS_USE else ""
        more += f"  {len(item.children)} installs" if len(item.children) > 1 else ""
        more += "  off" if item.state == "off" else ""
        name = Text.assemble(sign, (clean(item.name), p.dim if item.lock else p.fg), (more, p.dim))
        last = span(item.use.last if item.use else None, self.app.now())
        used = last or ("no use seen" if can_be_used(item) else "")
        age = age_colour(p, (self.app.now() - item.use.last).days) if item.use and item.use.last else p.dim
        tokens = number.endswith("tokens")
        style = p.accent if tokens else p.fg if stress else p.dim
        state = Text()
        if inside := self.inside.get(item.id):
            state = Text(f"{len(inside)} picked inside", p.accent)
        elif item.extra.get("only_parts") and (unused := item.extra.get("unused")):
            state = Text(f"{plural(len(unused), 'unused file')} inside, {size_text(leftover_size(item))}", p.accent)
        elif only_copy(item) and not item.lock:
            state = Text("may be the only copy", p.risk)
        right = Text.assemble((used, age), "  ", (f"{number:>12}", style))
        if not wide:  # nothing else shows what it is
            place = self.app.env.short(item.path) if item.path else ""
            what = item.what if item.what and item.what != item.name else place
            return Card([(name, right), (Text(f"  {clean(what)}", p.dim), state), *gap])
        if not state:
            return Card([(name, right), *gap])
        if name.cell_len + 2 + state.cell_len + 2 + right.cell_len <= self.app.size.width - AROUND:
            return Card([(Text.assemble(name, "  ", state), right), *gap])
        return Card([(name, right), (Text.assemble("  ", state), Text()), *gap])

    def _word(self, item: Item) -> str:
        """What it is, in lists where that isn't clear."""
        if item.extra.get("missing_folders") or self._heading(item) == KINDS[item.kind]:
            return ""
        own = self.kind_filter[:1] if not self.search and not self.only_kept else ()
        return "" if item.kind in own and item.kind is not Kind.ORPHAN_CHATS else WORDS.get(item.kind, item.kind)

    def nothing(self) -> str:
        if self.inv is None:
            return f"{self._busy}..."
        if self.search:
            return f'Nothing found for "{self.search}".'
        if self.only_kept:
            return "You haven't marked anything to keep yet. Press k on an item to do that."
        if self.shelf == TRASH:
            return "Press enter to open the Trash."
        return "Nothing here. All tidy." if self.shelf == SUGGESTED else "Nothing here."

    def show_around(self) -> None:
        self._show_header()
        self._show_side()
        self._show_say()
        self.show_bars()
        self.show_details()

    def _show_header(self) -> None:
        p, items = self.palette, self.inv.items if self.inv else []
        right, busy = Text(), sentence(self.app.mover.busy).rstrip(".") if self.app.mover.busy else self._busy
        if busy:
            right.append(f"{busy}... ", p.dim)
        elif self.app.size.width >= NARROW:
            size = sum(i.size or 0 for i in items if not _inside_project(i))
            cost = sum(i.cost or 0 for i in items if i.scope in EVERYWHERE and i.state != "off")
            right = Text.assemble(
                (size_text(size), f"bold {p.fg}"), (" on disk   ", p.dim), (f"{cost:,}", f"bold {p.fg}")
            )
            right.append(" tokens in every session ", p.dim)
        crumb = SHELVES[self.shelf][0] if self.app.size.width < NARROW else ""
        self.query_one(HeaderBar).title(p, crumb, right)

    @property
    def on_shelves(self) -> bool:
        return isinstance(self.focused, Side)

    def _show_side(self) -> None:
        p, lines = self.palette, []
        for shelf in SIDE_LINES:
            if shelf is None:
                lines.append(Text())
                continue
            here = shelf == self.shelf and (self.on_shelves or not self.search and not self.only_kept)
            style = f"bold {p.accent}" if here else p.fg
            many = self.app.mover.count or "" if shelf == TRASH else len(self._on_shelf(shelf)) if self.inv else ""
            name = Text(f"{'❯' if here else ' '} {SHELVES[shelf][0]}", style)
            line = spread(23, name, Text(str(many), style if here else p.dim))
            if here and self.on_shelves:
                line.stylize("reverse" if self.app.no_color else f"on {p.lift}")
            lines.append(line)
        self.query_one("#side", Static).update(Text("\n").join(lines))

    def _show_say(self) -> None:
        p, items = self.palette, self.shown_items()
        left = [i for i in items if i.suggested]
        size, tokens = sum(map(leftover_size, left)), tokens_text(left)
        more = [SCOPES[self.scope_filter]] if self.scope_filter and not self.search else []
        by = "suggested first" if self.sort_by == "suggested" else f"by {self.sort_by}"
        more += [by] if self.sort_by != SORTS[0] else []
        if self.inv is None:
            first, second = "", []
        elif self.search:
            first, second = f"{len(items)} found", [f'for "{self.search}"']
        elif self.only_kept:
            first, second = "Kept by you", ["never suggested, and never picked"]
        elif self.shelf == SUGGESTED:
            first = (
                f"{plural(len(left), 'thing')} {'looks' if len(left) == 1 else 'look'} like leftovers" if left else ""
            )
            second = [f"{size_text(size)} on disk"] if size else []
            second += [tokens] if tokens else []
        elif self.shelf == TRASH:
            first, second = "Trash", [plural(self.app.mover.count, "thing") if self.app.mover.count else "empty"]
        else:
            first = SHELVES[self.shelf][0]
            second = [f"{len(left)} suggested" if left else "nothing suggested"] if items else []
        say = Text.assemble((first, f"bold {p.fg}"), (f"\n{', '.join(second + more)}", p.dim))
        if self.inv and self.inv.errors:
            others = len(self.inv.errors) - 1
            say.append(f"\n! {clean(self.inv.errors[0])}" + (f", and {others} more" if others else ""), p.risk)
        self.query_one("#say", Static).update(say)

    def show_bars(self) -> None:
        p, whole = self.palette, []
        inside = [part for parts in self.inside.values() for part in parts]
        count, size = len(inside), sum(i.size or 0 for i in inside)
        for item in self.inv.items if self.inv else ():
            ids = [u.id for u in units(item)]
            picked = sum(i in self.selected for i in ids)
            count += bool(picked)
            if picked == len(ids):  # while one install is left, a plugin's files stay
                size += item.size or 0
                whole.append(item)
        text = Text.assemble((f"{count} picked", "bold"), f"     {size_text(size)} to free" if size else "")
        text.append(f"     {tokens}" if (tokens := tokens_text(whole, "fewer ")) else "")
        self.query_one(PickedBar).add_up(p, text if count else None, "t  move to Trash")
        undo = [("u", "undo")] if self.app.mover.can_undo else []
        if self.on_shelves:
            keys = [("↑↓", "shelf"), ("→", "open" if self.shelf == TRASH else "list"), ("t", "move to Trash"), *undo]
            keys += [("/", "search"), ("z", "Trash"), ("q", "quit"), (",", "settings"), ("?", "all keys")]
        else:  # the most useful first: a small window drops the others
            keys = [("space", "pick"), ("t", "move to Trash"), *undo, ("enter", "open")]
            keys += [("o", "turn off or on")] if SHELVES[self.shelf][0] == "Plugins" else []
            keys += [("←→", "shelf") if self.app.size.width < NARROW else ("←", "shelves")]
            keys += [("/", "search"), ("k", "keep"), ("z", "Trash"), ("q", "quit")]
            keys += [("i", "details")] if not self.is_wide() else []
            keys += [("n", "note"), ("s", "sort"), (",", "settings"), ("?", "all keys")]
        self.query_one(KeyBar).show(p, keys)

    def details(self) -> RenderableType:
        row = self.current
        if row is None or self.inv is None:
            return Text()
        if row.item is None:
            return about_group(row.name, row.members, self.palette)
        back = self.app.mover.trash.way_back(row.item.kind)
        return about_item(row.item, self.app.env, self.palette, self.app.now(), back)

    def show_details(self) -> None:
        super().show_details()
        places = [n for n, row in enumerate(self.rows) if not row.members and not row.parent]
        at = self.list.highlighted
        self.list.border_subtitle = f"{places.index(at) + 1} of {len(places)}" if at in places else ""

    # moving between the shelves and the list

    def on_descendant_focus(self) -> None:
        self.query_one("#middle").set_class(not self.on_shelves, "here")
        self._show_side()
        self.show_bars()

    def on_resize(self) -> None:
        if self.app.size.width < NARROW and (self.on_shelves or self.shelf == TRASH):  # they are hidden now
            self.list.focus()
            self.shelf = SUGGESTED if self.shelf == TRASH else self.shelf
        super().on_resize()

    def action_shelf(self, shelf: int) -> None:
        self.shelf, self.scope_filter, self.only_kept = shelf, None, False
        self.close_search()
        self.rebuild(to_top=True)

    def action_next_shelf(self, step: int) -> None:
        self.action_shelf((self.shelf + step) % len(SHELVES))

    def action_left(self) -> None:
        if self.app.size.width < NARROW:
            self.action_shelf((self.shelf - 1) % TRASH)
        else:
            self.query_one("#side").focus()

    def action_right(self) -> None:
        if self.app.size.width < NARROW:
            self.action_shelf((self.shelf + 1) % TRASH)
        elif self.shelf == TRASH:
            self.action_open_trash()
        else:
            self.list.focus()

    def _in_list(self) -> bool:
        """Keys for one thing only work in the list, where the cursor shows which one it is."""
        if self.on_shelves:
            self.notify("Press → first.", title="That works in the list")
        return not self.on_shelves

    def action_pick(self) -> None:
        if self._in_list():
            super().action_pick()

    def action_scope(self) -> None:
        here = {i.scope for i in self._on_shelf(self.shelf)} - {Scope.NONE}
        choices = [None, *(s for s in SCOPES if s in here)]
        at = choices.index(self.scope_filter) if self.scope_filter in choices else 0
        self.scope_filter = choices[(at + 1) % len(choices)]
        self.rebuild(to_top=True)

    def action_group(self) -> None:
        self.group_by = GROUPS[(GROUPS.index(self.group_by) + 1) % len(GROUPS)]
        self.rebuild()

    def action_sort(self) -> None:
        self.sort_by = SORTS[(SORTS.index(self.sort_by) + 1) % len(SORTS)]
        self.rebuild(to_top=True)

    def action_open(self) -> None:
        row = self.current
        if row is None:
            return
        if row.item is None:
            self._folded ^= {row.name}
            self.rebuild()
        elif len(row.item.children) > 1 or row.item.extra.get("missing_folders"):
            self._opened ^= {row.id}
            self.rebuild()
        elif row.item.kind is Kind.PROJECT and self.inv:
            self._open_project(row.item, self.inv)
        elif not self.is_wide():
            self.action_details()

    def _open_project(self, project: Item, inv: Inventory) -> None:
        picked = {i.id for i in self.inside.get(project.id, ())} | ({project.id} & self.selected)
        screen = ProjectScreen(project, inv, picked)

        def closed(chosen: set[str] | None) -> None:
            project = next((i for i in self.inv.items if i.id == screen.project.id), None) if self.inv else None
            if project is None:  # it went to the Trash from there
                self.rebuild()
                return
            self.selected = self.selected - {project.id} | ({project.id} & (chosen or set()))
            self.inside[project.id] = [i for i in screen.picked_items() if i.id != project.id]
            if screen.groups:
                project.extra["unused"] = screen.unused()
            self.marks_changed([project])

        self.app.push_screen(screen, closed)

    # moving to the Trash, and turning plugins off

    def picked_things(self) -> list[Item]:
        whole = [u for i in (self.inv.items if self.inv else ()) for u in units(i) if u.id in self.selected]
        return whole + [part for parts in self.inside.values() for part in parts]

    def drop(self, gone: set[str]) -> None:
        """Takes away what was moved."""
        if self.inv:
            drop(self.inv, gone)
            there = {i.id for i in self.inv.items}
            self.inside = {k: [i for i in v if i.id not in gone] for k, v in self.inside.items() if k in there}
        self.selected -= gone
        self.rebuild()

    def say_moving(self) -> None:
        self._show_header()
        self._show_side()

    def action_open_trash(self) -> None:
        self.app.push_screen(TrashScreen(), lambda _: self.rebuild())

    def turned(self, install: Item, state: str) -> None:
        """A plugin was turned on or off."""
        for item in self.inv.items if self.inv else ():
            if install in item.children and self.inv:
                install.state = state
                sum_up(item)
                judge(self.inv, item)
        self.rebuild()

    def action_turn(self) -> None:
        if not self._in_list():
            return
        row = self.current
        item = row.item if row else None
        if self.app.read_only:
            self.app.mover.allowed()  # says why
            return
        if item is None or item.kind is not Kind.PLUGIN or item.extra.get("missing_folders"):
            skill = item is not None and item.kind is Kind.SKILL
            how = "Type /skills in Claude Code to turn a skill off or on." if skill else "Go to a plugin first."
            self.notify(how, title="Only plugins can be turned off here")
            return
        if len(item.children) > 1:
            self.notify("Open it with enter and choose one.", title=f"It has {len(item.children)} installs")
            return
        install = item.children[0] if item.children else item
        if install.scope is Scope.CLAUDE_AI or install.extra.get("stale"):
            self.notify("It isn't installed on this computer.", title="It can't be turned off here")
            return
        self.app.mover.turn(install, clean(full_name(install)).replace("  ", " "))

    def toggle(self) -> bool:
        changed, row = super().toggle(), self.current
        if changed and row and row.id in self.selected and row.item and row.item.extra.get("only_parts"):
            self.notify("Press enter to pick only its unused files.", title="The whole project is picked")
        return changed

    def pick(self, ids: set[str], off: bool) -> None:
        super().pick(ids, off)
        for project in ids & self.inside.keys():  # the whole project goes, or nothing in it
            self.inside[project] = []

    def mark(self, row: Row) -> str:
        found = super().mark(row)
        return PARTLY if row.item and self.inside.get(row.item.id) and found in (NOT_PICKED, LOCKED) else found

    # keep marks, notes and settings

    def marks_changed(self, items: Iterable[Item]) -> None:
        """After a mark changed: what is suggested and what is picked can change with it."""
        for item in items:
            for one in (item, *item.children):
                apply_marks(self.app.store, one)
            if self.inv:
                judge(self.inv, item)
        if self.inv:
            self.selected &= {u.id for i in self.inv.items for u in pickable(i)}
        self.rebuild()

    def action_keep(self) -> None:
        row = self.current
        if row is None or not self._in_list():
            return
        chosen = [row.item] if row.item else list(row.members)
        on = not all(i.kept for i in chosen)
        if not self.saved(lambda: [self.app.store.keep(i.id, on, i.extra.get("identity")) for i in chosen]):
            return
        self.marks_changed([row.parent] if row.parent else chosen)
        if on:
            self.notify("It won't be suggested again. Press K to see what you keep.", title="Kept")
        else:
            self.notify("It can be suggested and picked again.", title="No longer kept")

    def action_only_kept(self) -> None:
        self.close_search()
        self.only_kept = not self.only_kept
        self.rebuild(to_top=True)

    def action_note(self) -> None:
        if not self._in_list():
            return
        row = self.current
        item = row.item if row else None
        if row is None or item is None:
            if row:
                self.notify("Go to one item to write a note about it.", title="This is a group")
            return

        def save(note: str | None) -> None:
            if note is not None and self.saved(lambda: self.app.store.note(item.id, note, item.extra.get("identity"))):
                self.marks_changed([row.parent or item])

        self.app.push_screen(NoteDialog(self.palette, clean(item.name, 40), item.note), save)

    def action_settings(self) -> None:
        def closed(changed: bool | None) -> None:
            self.rebuild()
            if changed:
                self.action_again()

        self.app.push_screen(
            SettingsDialog(self.app.store, self.app.env.home, lambda: self.palette, self.app.recolour), closed
        )

    def action_again(self) -> None:
        self._busy = "Looking again"
        self._show_header()
        self.app.look_again()

    def action_back(self) -> None:
        if self.only_kept and not self.searching:
            self.action_only_kept()
        else:
            super().action_back()
