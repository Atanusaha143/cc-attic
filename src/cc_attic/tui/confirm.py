"""Windows that ask before anything changes. Cancel is always chosen at first."""

from __future__ import annotations

import textwrap
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, ClassVar, TypeVar

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, Static
from textual.widgets.option_list import Option
from textual.worker import get_current_worker

from cc_attic.facts import full_name, plural
from cc_attic.files import clean
from cc_attic.model import BY_COMMAND, Item
from cc_attic.removal import Check
from cc_attic.trash import Trash
from cc_attic.tui.look import LOCKED, NOT_PICKED, PICKED, Card, ItemList
from cc_attic.words import size_text

if TYPE_CHECKING:
    from cc_attic.tui.app import AtticApp

Result = TypeVar("Result")


class Choice(Static):
    def __init__(self, label: str, answer: bool) -> None:
        super().__init__(classes="choice")
        self.label, self.answer = label, answer

    def on_click(self) -> None:
        if isinstance(self.screen, Question):
            self.screen.yes = self.answer
            self.screen.action_decide()


class Question(ModalScreen[Result]):
    """A window with Cancel and one other choice."""

    app: AtticApp
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "cancel"),
        Binding("left,right,tab,shift+tab", "switch", priority=True),
        Binding("enter", "decide", priority=True),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.yes = False

    def choices(self, yes: str) -> ComposeResult:
        with Horizontal(classes="choices"):
            yield Choice("Cancel", False)
            yield Choice(yes, True)

    def draw_choices(self, yes: str | None) -> None:
        """Without a second label there is nothing to agree to."""
        p = self.app.palette
        self.yes = self.yes and yes is not None
        for choice in self.query(Choice):
            if choice.answer:
                choice.display, choice.label = yes is not None, yes or ""
            on = choice.answer == self.yes
            style = "bold reverse" if on and self.app.no_color else f"bold {p.bg} on {p.accent}" if on else p.fg
            label = choice.label if choice.answer or yes else "Close"
            choice.update(Text(f"  {label}  ", style))

    def action_switch(self) -> None:
        self.yes = not self.yes
        self.redraw()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def redraw(self) -> None:
        raise NotImplementedError

    def action_decide(self) -> None:
        raise NotImplementedError


class AskDialog(Question[bool]):
    """One question. With `word`, the user has to type that word to say yes."""

    def __init__(self, title: str, lines: Sequence[str], yes: str, word: str = "") -> None:
        super().__init__()
        self._title, self._lines, self._yes, self._word = title, lines, yes, word

    def compose(self) -> ComposeResult:
        p = self.app.palette
        with Vertical(classes="box"):
            yield Static(Text(self._title, f"bold {p.fg}"))
            yield Static(Text("\n".join(self._lines), p.fg), classes="gap")
            if self._word:
                yield Static(Text(f"Type {self._word} to go on.", p.risk), classes="gap")
                yield Input(classes="field")
            yield from self.choices(self._yes)

    def on_mount(self) -> None:
        self.redraw()
        if self._word:
            self.query_one(Input).focus()

    def redraw(self) -> None:
        self.draw_choices(self._yes)

    def _typed(self) -> bool:
        return not self._word or self.query_one(Input).value == self._word

    def on_input_changed(self) -> None:
        self.yes = self._typed()
        self.redraw()

    def action_decide(self) -> None:
        if self.yes and not self._typed():
            self.notify(f"Type {self._word} first, or press esc.", title="Nothing was deleted")
            return
        self.dismiss(self.yes)


class ConfirmDialog(Question[list[Item]]):
    """Looks at everything once more, then lists it. Gives back what the user agreed to move."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("space", "untick", priority=True)]

    def __init__(self, items: Sequence[Item], look: Callable[[Item], Check], trash: Trash) -> None:
        super().__init__()
        self._items, self._look, self._trash = items, look, trash
        self.checks: list[Check] = []
        self._off: set[str] = set()
        self._ready = False

    def compose(self) -> ComposeResult:
        with Vertical(classes="box wide"):
            yield Static(id="ask-title")
            yield ItemList()
            yield Static(id="ask-sum")
            yield from self.choices("Move to Trash")
            yield Static(id="ask-keys", classes="gap hint")

    @property
    def list(self) -> ItemList:
        return self.query_one(ItemList)

    def on_mount(self) -> None:
        self.list.focus()
        self.redraw()
        self._look_at_all()

    @work(thread=True)
    def _look_at_all(self) -> None:
        worker = get_current_worker()
        for number, item in enumerate(self._items, 1):
            if worker.is_cancelled:
                return
            found = self._look(item)
            self.app.call_from_thread(self._seen, found, number == len(self._items))

    def _seen(self, found: Check, last: bool) -> None:
        self.checks.append(found)
        if last:
            self.checks.sort(key=lambda c: (bool(c.refused), not c.only_copy))
            self._ready = True
        if last or len(self.checks) % 5 == 0:
            self.redraw()

    # what will go

    def going(self) -> list[Check]:
        return [c for c in self.checks if not c.refused and c.item.id not in self._off]

    def _heading(self, going: Sequence[Check]) -> tuple[str, str | None]:
        """The question, and the words on the button."""
        if not self._ready:
            return f"Looking at them again... {len(self.checks)} of {len(self._items)}", None
        if not going:
            return "Nothing is ticked" if any(not c.refused for c in self.checks) else "Nothing can be moved", None
        records = sum(bool(c.item.extra.get("stale")) for c in going)
        if records == len(going):
            return f"Clean up {plural(records, 'record')}?", "Clean up"
        return f"Move {plural(len(going), 'thing')} to the Trash?", "Move to Trash"

    def _summary(self, going: Sequence[Check]) -> Text:
        p, text = self.app.palette, Text()
        records = sum(bool(c.item.extra.get("stale")) for c in going)
        by_command = sum(c.item.kind in BY_COMMAND for c in going) - records
        files = len(going) - records - by_command
        copies = sum(bool(c.only_copy) for c in going)
        chats = sum(c.chats for c in going)
        data = any(c.paths for c in going if c.item.kind in BY_COMMAND)
        days, lines = self._trash.bin.days, []
        if files:
            until = f"for {days} days. Then your Mac deletes them" if days else "until it's emptied"
            lines.append((f"Files go to {self._trash.bin.name}. You can restore them {until}.", p.dim))
            lines.append(("That frees no space until they are deleted.", p.dim))
        if by_command:
            keep = self._trash.store.settings["trash_days"]
            long = f"for {plural(keep, 'day')}" if keep else "until you delete them"
            lines.append((f"cc-attic keeps the settings of plugins and servers {long}, to bring them back.", p.dim))
        if data:
            lines.append((f"Data that a plugin saved goes to {self._trash.bin.name}.", p.dim))
        if chats:
            go = "chat goes along, and is" if chats == 1 else "chats go along, and are"
            when = f"after {days} days" if days else f"when {self._trash.bin.name} is emptied"
            lines.append((f"{chats} {go} deleted for good {when}.", p.fg))
        if copies:
            them = "it" if copies == 1 else "them"  # the computer won't ask, so this has to be clear before they go
            if days:
                then = f"Your Mac deletes {them} after {days} days and doesn't ask again."
            else:
                then = f"Emptying {self._trash.bin.name} deletes {them}, and that doesn't ask again."
            lines.append((f"{copies} may be the only copy. {then}", p.risk))
        if records:
            what = "This" if records == len(going) else f"Cleaning up {plural(records, 'record')} of missing folders"
            lines.append((f"{what} can't be undone: there is no folder to put anything back into.", p.risk))
        if self._small():
            lines = [(line, style) for line, style in lines if style != p.dim]
        for line, style in lines:
            text.append(("\n" if text else "") + line, style)
        return text

    # drawing

    def _small(self) -> bool:
        """Too low for everything. The buttons and what is at risk matter most."""
        return self.app.size.height < 24

    def redraw(self) -> None:
        p, going = self.app.palette, self.going()
        title, yes = self._heading(going)
        size = sum(c.item.size or 0 for c in going)
        head = Text.assemble((title, f"bold {p.fg}"), (f"   {size_text(size)}" if yes and size else "", p.dim))
        self.query_one("#ask-title", Static).update(head)
        summary = self._summary(going) if yes else Text()
        self.query_one("#ask-sum", Static).update(summary)
        self.query_one("#ask-sum").display = bool(summary)
        rows, at = self.list, self.list.highlighted or 0
        rows.display = self._ready
        if self._ready:
            around = (7 if self._small() else 11) + len(summary.plain.splitlines())  # all that isn't the list
            rows.styles.max_height = max(3, self.app.size.height * 9 // 10 - around)
            rows.set_options([Option(self._card(c), id=c.item.id) for c in self.checks])
            rows.highlighted = min(at, len(self.checks) - 1)
        self.draw_choices(yes)
        keys = (
            "←→ choose   enter confirm   space tick or untick   esc cancel"
            if yes
            else "space tick or untick   esc close"
        )
        self.query_one("#ask-keys", Static).update(keys)
        self.query_one("#ask-keys").display = not self._small()

    def _card(self, check: Check) -> Card:
        p, item = self.app.palette, check.item
        mark = LOCKED if check.refused else NOT_PICKED if item.id in self._off else PICKED
        name, _, where = full_name(item).partition("  ")
        left = Text.assemble(
            (f"{mark} ", f"bold {p.dim if mark != PICKED else p.accent}"),
            (clean(name), p.dim if check.refused else p.fg), (f"  {clean(where)}" if where else "", p.dim),
        )  # fmt: skip
        lines = [(left, Text(size_text(item.size) if item.size else "", p.dim))]
        notes = [(f"stays: {check.refused}", p.dim)] if check.refused else []
        if not check.refused and check.only_copy:
            notes.append((f"! may be the only copy: {', '.join(check.only_copy)}", p.risk))
        notes += [] if check.refused else [(w, p.dim) for w in check.warnings]
        room = max(20, min(100, self.app.size.width * 92 // 100) - 14)
        for note, style in notes:
            lines += [(Text(f"  {part}", style), Text()) for part in textwrap.wrap(clean(note, 400), room)]
        return Card(lines)

    def on_resize(self) -> None:
        if self.is_mounted:
            self.redraw()

    # keys and clicks

    def action_untick(self) -> None:
        at = self.list.highlighted
        if not self._ready or at is None or self.checks[at].refused:
            return
        self._off ^= {self.checks[at].item.id}
        self.redraw()

    def on_option_list_option_selected(self) -> None:  # only a click gets here, because enter decides
        self.action_untick()

    def on_item_list_mark_clicked(self) -> None:
        self.action_untick()

    def action_decide(self) -> None:
        self.dismiss([c.item for c in self.going()] if self.yes and self._ready else None)
