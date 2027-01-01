"""What the main list and an opened project have in common: a list to move through, pick from and search."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeVar

from rich.console import Group, RenderableType
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import Input, Static
from textual.widgets.option_list import Option

from cc_attic.facts import why_locked
from cc_attic.files import Unreadable
from cc_attic.model import Item
from cc_attic.tui.dialogs import TextDialog, key_table
from cc_attic.tui.look import (
    KEPT,
    LOCKED,
    NOT_PICKED,
    PARTLY,
    PICKED,
    Card,
    Divider,
    HeaderBar,
    ItemList,
    KeyBar,
    Palette,
    PickedBar,
)

if TYPE_CHECKING:
    from cc_attic.tui.app import AtticApp

Result = TypeVar("Result")
WIDE = 112  # from this width on, the details have their own panel
Keys = list[tuple[str, str, tuple[str, ...]]]  # what the help shows, what it does, and the keys


@dataclass
class Row:
    """A line in the list: a group's heading, an item, or one install of a plugin."""

    id: str
    name: str
    item: Item | None = None
    parent: Item | None = None
    members: Sequence[Item] = ()
    last: bool = False  # the last one in an opened group, so space follows it


def units(item: Item) -> list[Item]:
    """What can be picked separately: a plugin's installs, or the item itself."""
    return item.children or [item]


def pickable(item: Item) -> list[Item]:
    if item.kept or item.extra.get("kept_inside"):
        return []
    return [u for u in units(item) if not u.lock and not u.kept]


def _parts(details: RenderableType) -> list[RenderableType]:
    """Each piece on its own, so the first two can go above the line."""
    return [p for one in details.renderables for p in _parts(one)] if isinstance(details, Group) else [details]


class Browser(Screen[Result]):
    app: AtticApp
    AUTO_FOCUS = "ItemList"
    KEYS: Keys = []
    SIDE: type[Static] | None = None
    PLACEHOLDER = "Search. enter: go to the list, esc: clear"
    BINDINGS = [
        Binding("space", "pick", show=False),
        Binding("t", "trash", show=False),
        Binding("u", "undo", show=False),
        Binding("i", "details", show=False),
        Binding("slash", "search", show=False),
        Binding("escape", "back", show=False),
        Binding("question_mark", "help", show=False),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[Row] = []
        self.selected: set[str] = set()
        self.search = ""
        self._marks: list[str] = []
        self._roomy = True

    def compose(self) -> ComposeResult:
        yield HeaderBar()
        with Horizontal(id="body"):
            if self.SIDE:
                yield self.SIDE(id="side")
            with Vertical(id="middle", classes="here"):
                yield Static(id="say")
                yield Divider()
                with Horizontal(id="find-row"):
                    yield Input(placeholder=self.PLACEHOLDER, id="find")
                yield ItemList()
            with Vertical(id="info"):
                yield Static(id="about")
                yield Divider()
                with VerticalScroll(id="more", can_focus=False):
                    yield Static(id="details")
        yield PickedBar()
        yield KeyBar()

    def on_mount(self) -> None:
        self.list.focus()
        self.rebuild()

    @property
    def list(self) -> ItemList:
        return self.query_one(ItemList)

    @property
    def palette(self) -> Palette:
        return self.app.palette

    @property
    def current(self) -> Row | None:
        at = self.list.highlighted
        return self.rows[at] if at is not None and at < len(self.rows) else None

    def all_keys(self) -> list[str]:
        return [key for *_, keys in self.KEYS for key in keys]

    # what each screen fills in

    def make_rows(self) -> list[Row]:
        raise NotImplementedError

    def card(self, row: Row) -> Card:
        raise NotImplementedError

    def nothing(self) -> str:
        """What to say when the list is empty."""
        raise NotImplementedError

    def details(self) -> RenderableType:
        raise NotImplementedError

    def show_bars(self) -> None:
        raise NotImplementedError

    def show_around(self) -> None:
        """Everything outside the list."""
        self.show_bars()
        self.show_details()

    def action_open(self) -> None:
        raise NotImplementedError

    # drawing

    def mark(self, row: Row) -> str:
        if row.parent:
            if row.parent.kept or (row.item and row.item.kept):
                return KEPT
            return LOCKED if row.item and row.item.lock else PICKED if row.id in self.selected else NOT_PICKED
        if row.item and row.item.kept:
            return KEPT
        items = [row.item] if row.item else row.members
        can = [u.id for i in items for u in pickable(i)]
        if not can:
            return LOCKED
        picked = sum(u in self.selected for u in can)
        everything = picked == sum(len(units(i)) for i in items)  # what is kept or locked stays, and has to show
        return NOT_PICKED if not picked else PICKED if everything else PARTLY

    def sign(self, mark: str) -> Text:
        p = self.palette
        colour = {PICKED: p.accent, PARTLY: p.accent, KEPT: p.good}.get(mark, p.dim)
        return Text(f"{mark} ", f"bold {colour}")

    def gap(self) -> list[tuple[Text, Text]]:
        """An empty line after each row, when there is room for it."""
        return [(Text(), Text())] if self._roomy else []

    def rebuild(self, to_top: bool = False) -> None:
        """Draws the list again. The cursor stays on the same thing, or else at the same place."""
        here = None if to_top else self.current
        at, scrolled = (0, 0) if to_top else (self.list.highlighted or 0, self.list.scroll_offset.y)
        self._roomy = self.app.size.height >= 26
        self.rows = self.make_rows()
        self._marks = [self.mark(r) for r in self.rows]
        if not self.rows:
            self.list.set_options([Option(Text(f"\n  {self.nothing()}", self.palette.dim), disabled=True)])
        else:
            self.list.set_options([Option(self.card(r), id=r.id) for r in self.rows])
            same = next((n for n, r in enumerate(self.rows) if here and r.id == here.id), None)
            self.list.highlighted = min(at, len(self.rows) - 1) if same is None else same
            self.list.scroll_to(y=scrolled, animate=False, force=True)
            self.list.scroll_to_highlight()
        self.show_around()

    def show_marks(self) -> None:
        """Draws only the rows whose mark changed, and those that may say how many are picked in them."""
        for index, row in enumerate(self.rows):
            if (mark := self.mark(row)) != self._marks[index] or mark == PARTLY:
                self._marks[index] = mark
                self.list.replace_option_prompt_at_index(index, self.card(row))
        self.show_bars()
        self.show_details()

    def show_details(self) -> None:
        parts = _parts(self.details())
        above, below = [*parts, Text()][:2], parts[2:]  # two lines, so this line is level with the one in the middle
        if below and isinstance(below[0], Text):  # the line is gap enough
            first = below.pop(0)
            below = [first[1:], *below] if first.plain.startswith("\n") else [first, *below] if first.plain else below
        self.query_one("#about", Static).update(Group(*above))
        self.query_one("#details", Static).update(Group(*below))
        self.query_one("#more").scroll_home(animate=False)

    def is_wide(self) -> bool:
        return self.app.size.width >= WIDE

    # picking

    def why_not(self, row: Row) -> tuple[str, str]:
        """Why nothing here can be picked: a title and a sentence."""
        item = row.item
        if item and (item.kept or (row.parent and row.parent.kept)):
            return "You marked this to keep", "Press k to stop keeping it first."
        if item and (kept := item.extra.get("kept_inside")):
            names = ", ".join(kept[:3]) + (f" and {len(kept) - 3} more" if len(kept) > 3 else "")
            return "You keep something in it", f"First stop keeping {names}. Open the project to do that."
        if item:
            return "Can't be removed here", why_locked(item)
        return "Nothing to pick", "Everything here is kept or locked."

    def toggle(self) -> bool:
        row = self.current
        if row is None:
            return False
        blocked = row.parent and row.parent.kept
        can = {u.id for i in ([row.item] if row.item else row.members) for u in pickable(i)} if not blocked else set()
        if not can:
            title, why = self.why_not(row)
            self.notify(why, title=title, severity="warning", markup=False, timeout=max(5, len(why) / 20))
            return False
        self.pick(can, can <= self.selected)
        self.show_marks()
        return True

    def pick(self, ids: set[str], off: bool) -> None:
        self.selected = self.selected - ids if off else self.selected | ids

    def saved(self, change: Callable[[], object]) -> bool:
        """Saves a mark or a note, or says why that didn't work."""
        try:
            change()
        except (Unreadable, OSError) as error:
            why = error.strerror if isinstance(error, OSError) else "marks.json can't be read. Repair or delete it"
            self.notify(f"{why or type(error).__name__}.", title="Not saved", severity="warning", markup=False)
            return False
        return True

    def marks_changed(self, items: Iterable[Item]) -> None:
        """Called after keep marks or notes changed."""
        raise NotImplementedError

    # keys and clicks

    def on_option_list_option_highlighted(self) -> None:
        self.show_details()

    def on_option_list_option_selected(self) -> None:
        self.action_open()

    def on_item_list_mark_clicked(self) -> None:
        self.toggle()

    def on_resize(self) -> None:
        if self.is_mounted:
            self.rebuild()

    def action_pick(self) -> None:
        if self.toggle():
            self.list.action_cursor_down()

    def action_details(self) -> None:
        if self.current:
            self.app.push_screen(TextDialog(self.details()))

    def action_help(self) -> None:
        self.app.push_screen(TextDialog(key_table(self.palette, [(key, what) for key, what, _ in self.KEYS])))

    # moving to the Trash

    def picked_things(self) -> list[Item]:
        raise NotImplementedError

    def after_moving(self) -> None:
        """Called when something was moved or put back."""

    def action_trash(self) -> None:
        if self.app.inv:
            self.app.mover.ask(self.picked_things(), self.app.inv, self.after_moving)

    def action_undo(self) -> None:
        self.app.mover.undo(self.after_moving)

    # search

    @property
    def searching(self) -> bool:
        return self.query_one("#find").has_class("on")

    def action_search(self) -> None:
        for part in ("#find", "#find-row"):
            self.query_one(part).add_class("on")
        self.query_one("#find").focus()

    def close_search(self) -> None:
        self.search = ""
        find = self.query_one("#find", Input)
        if self.focused is find:
            self.list.focus()
        with self.prevent(Input.Changed):
            find.value = ""
        for part in ("#find", "#find-row"):
            self.query_one(part).remove_class("on")

    def action_back(self) -> None:
        if self.searching:
            self.close_search()
            self.rebuild(to_top=True)

    def on_input_changed(self, event: Input.Changed) -> None:
        self.search = event.value.strip()
        self.rebuild(to_top=True)

    def on_input_submitted(self) -> None:
        self.list.focus()

    def matches(self, *texts: str) -> bool:
        text = " ".join(texts).lower()
        return all(word in text for word in self.search.lower().split())
