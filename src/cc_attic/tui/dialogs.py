"""Small windows on top of the list."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from rich.console import RenderableType
from rich.table import Table
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Input, Static
from textual.widgets.option_list import Option

from cc_attic.files import Unreadable
from cc_attic.settings import SETTINGS, Setting, parse
from cc_attic.store import Store
from cc_attic.tui.look import Card, ItemList, Palette


class TextDialog(ModalScreen[None]):
    """Something to read. Any of the usual keys closes it."""

    BINDINGS = [Binding("escape,enter,q,i,p,question_mark", "close")]

    def __init__(self, content: RenderableType, tall: bool = False) -> None:
        super().__init__()
        self._content, self._box = content, "box tall" if tall else "box"

    def compose(self) -> ComposeResult:
        with VerticalScroll(classes=self._box):
            yield Static(self._content)
            yield Static("esc  close", classes="gap hint")

    def on_mount(self) -> None:
        self.query_one(VerticalScroll).focus()

    def action_close(self) -> None:
        self.dismiss()


def key_table(palette: Palette, keys: Sequence[tuple[str, str]]) -> Table:
    table = Table.grid(padding=(0, 3))
    table.add_row(Text("Keys", f"bold {palette.fg}"), "")
    table.add_row("", "")
    for key, what in keys:
        table.add_row(Text(key, f"bold {palette.accent}"), Text(what, palette.fg))
    return table


class NoteDialog(ModalScreen[str | None]):
    """Asks for a note. Gives back None when it's cancelled, and nothing at all when the note is taken away."""

    BINDINGS = [Binding("escape", "cancel")]

    def __init__(self, palette: Palette, name: str, note: str) -> None:
        super().__init__()
        self._palette, self._about, self._note = palette, name, note

    def compose(self) -> ComposeResult:
        p = self._palette
        with Vertical(classes="box"):
            yield Static(Text.assemble((f"What was {self._about}?", f"bold {p.fg}")))
            yield Input(self._note, placeholder="A few words you will understand later", classes="field")
            keys = Text.assemble(("enter", f"bold {p.accent}"), " save    ", ("esc", f"bold {p.accent}"), " cancel")
            keys.stylize_before(p.dim)
            yield Static(keys, classes="gap")

    def on_mount(self) -> None:
        self.query_one(Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.dismiss(event.value.strip())

    def action_cancel(self) -> None:
        self.dismiss(None)


class SettingsDialog(ModalScreen[bool]):
    """Every setting. Gives back whether the list has to be made again."""

    BINDINGS = [Binding("escape", "back"), Binding("comma,q", "back")]

    def __init__(self, store: Store, home: Path, palette: Callable[[], Palette], recolour: Callable[[], None]) -> None:
        super().__init__()
        self._store, self._home, self._palette, self._recolour = store, home, palette, recolour
        self._changed = False
        self._editing: Setting | None = None

    def compose(self) -> ComposeResult:
        with Vertical(classes="box tall"):
            yield Static(id="settings-title")
            yield ItemList()
            yield Input(classes="field")
            yield Static(id="settings-say", classes="gap")

    def on_mount(self) -> None:
        self.query_one(Input).display = False
        self._draw()
        self.query_one(ItemList).focus()

    def go_to(self, name: str) -> None:
        self.query_one(ItemList).highlighted = [s.name for s in SETTINGS].index(name)

    def _card(self, setting: Setting) -> Card:
        p, value = self._palette(), self._store.settings[setting.key]
        changed = value != setting.default
        shown = Text(setting.text(value), f"bold {p.accent}" if changed else p.fg)
        default = Text(f"default {setting.text(setting.default)}" if changed else "", p.dim)
        return Card([(Text(setting.name, f"bold {p.fg}"), shown), (Text(f"  {setting.what}", p.dim), default)])

    def _draw(self) -> None:
        p, rows = self._palette(), self.query_one(ItemList)
        at = rows.highlighted or 0
        rows.set_options([Option(self._card(s), id=s.key) for s in SETTINGS])
        rows.highlighted = at
        self.query_one("#settings-title", Static).update(Text("Settings", f"bold {p.fg}"))
        self._say("enter  change    esc  close")

    def _say(self, text: str, problem: bool = False) -> None:
        p = self._palette()
        self.query_one("#settings-say", Static).update(
            Text(f"! {text}" if problem else text, p.risk if problem else p.dim)
        )

    def on_option_list_option_selected(self, event: ItemList.OptionSelected) -> None:
        setting = SETTINGS[event.option_index]
        value = self._store.settings[setting.key]
        if setting.choices:
            after = setting.choices[(setting.choices.index(value) + 1) % len(setting.choices)]
            if self._save(setting.key, after):
                self._recolour()
                self._draw()
            return
        self._editing = setting
        field = self.query_one(Input)
        field.value = ", ".join(value) if isinstance(value, list) else str(value)
        field.display = True
        field.focus()
        more = ". Put a comma between folders" if isinstance(value, list) else f". The default is {setting.default}"
        self._say(f"{setting.name}: type a new value{more}. enter  save    esc  cancel")

    def on_input_submitted(self, event: Input.Submitted) -> None:
        setting = self._editing
        if setting is None:
            return
        typed = event.value.strip()
        words = [w.strip() for w in typed.split(",") if w.strip()] if isinstance(setting.default, list) else [typed]
        try:
            value = parse(setting, words, self._home)
        except ValueError as error:
            self._say(str(error), problem=True)
            return
        before = self._store.settings[setting.key]
        if self._save(setting.key, value):
            self._changed |= value != before
            self._stop_editing()

    def _save(self, key: str, value: Any) -> bool:
        try:
            self._store.set(key, value)
        except (Unreadable, OSError):
            self._say("It can't be saved. The file settings.json in ~/.cc-attic has to be repaired first", problem=True)
            return False
        return True

    def _stop_editing(self) -> None:
        self._editing = None
        self.query_one(Input).display = False
        self.query_one(ItemList).focus()
        self._draw()

    def action_back(self) -> None:
        if self._editing:
            self._stop_editing()
        else:
            self.dismiss(self._changed)
