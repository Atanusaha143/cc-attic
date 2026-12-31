"""Colours, symbols, and the parts every screen shares."""

from __future__ import annotations

import os
import re
import select
import sys
import termios
import time
import tty
from collections.abc import Sequence
from dataclasses import asdict, dataclass

from rich.console import Console
from rich.text import Text
from textual import events
from textual.app import RenderResult
from textual.css.styles import RulesMap
from textual.message import Message
from textual.strip import Strip
from textual.style import Style
from textual.theme import Theme
from textual.visual import RenderOptions, Visual
from textual.widget import Widget
from textual.widgets import OptionList

from cc_attic.model import Item
from cc_attic.words import size_text


@dataclass(frozen=True)
class Palette:
    dark: bool
    bg: str
    panel: str
    lift: str
    fg: str
    dim: str
    faint: str  # only for decoration, never for text
    accent: str
    good: str
    risk: str
    cool: str


PALETTES = {
    "lamp": Palette(True, "#181613", "#201d19", "#312b22", "#ebe3d5", "#a3988a", "#5f5749", "#f0b24a", "#a3bf83",
                    "#ee8570", "#83b3b8"),
    "paper": Palette(False, "#fbf7ef", "#f3ecdf", "#e7dbc4", "#2d2820", "#5f5647", "#b3a78f", "#855000", "#3f6529",
                     "#a03220", "#24606a"),
    "slate": Palette(True, "#10141b", "#161c26", "#243044", "#dbe4f0", "#93a1b6", "#4b586b", "#6cb6ff", "#7ecf9b",
                     "#ff8a82", "#c3a6ff"),
}  # fmt: skip
PICKED, PARTLY, NOT_PICKED, KEPT, LOCKED = "●", "◐", "○", "◆", "╌"


def css_variables(palette: Palette) -> dict[str, str]:
    return {f"attic-{key}": value for key, value in asdict(palette).items() if key != "dark"}


def themes() -> list[Theme]:
    return [
        Theme(
            name=name, dark=p.dark, primary=p.accent, secondary=p.cool, accent=p.accent, foreground=p.fg,
            background=p.bg, surface=p.panel, panel=p.lift, success=p.good, warning=p.risk, error=p.risk,
            variables=css_variables(p),
        )
        for name, p in PALETTES.items()
    ]  # fmt: skip


def pick_palette(setting: str, terminal_background: str | None) -> str:
    if setting in PALETTES:
        return setting
    if terminal_background is None:
        return "lamp"
    red, green, blue = (int(terminal_background[i : i + 2], 16) for i in (1, 3, 5))
    return "paper" if 0.299 * red + 0.587 * green + 0.114 * blue > 140 else "lamp"


def read_background(reply: bytes) -> str | None:
    """The colour in a terminal's answer, as #rrggbb."""
    found = re.search(rb"\]11;rgb:([0-9a-f]{2,4})/([0-9a-f]{2,4})/([0-9a-f]{2,4})", reply, re.IGNORECASE)
    return "#" + "".join(part[:2].decode().lower() for part in found.groups()) if found else None


def ask_terminal_background(timeout: float = 0.2, terminal: int | None = None) -> str | None:
    """Asks the terminal for its background colour. Every terminal answers the second question, so few make us wait."""
    fd = sys.stdin.fileno() if terminal is None else terminal
    if not os.isatty(fd) or os.environ.get("TERM") == "dumb":
        return None
    try:
        before = termios.tcgetattr(fd)
    except termios.error:
        return None
    reply = b""
    try:
        tty.setcbreak(fd, termios.TCSANOW)
        os.write(fd if terminal is not None else sys.stdout.fileno(), b"\x1b]11;?\x07\x1b[c")
        until = time.monotonic() + timeout
        while not re.search(rb"\x1b\[\?[\d;]*c", reply):
            left = until - time.monotonic()
            if left <= 0 or not select.select([fd], [], [], left)[0]:
                break
            reply += os.read(fd, 1024)
    except OSError:
        return None
    finally:
        termios.tcflush(fd, termios.TCIFLUSH)
        termios.tcsetattr(fd, termios.TCSANOW, before)  # the other ways wait for a terminal that doesn't read
    return read_background(reply)


def headline(item: Item) -> tuple[str, bool]:
    """The number that matters most for an item, and whether to stress it."""
    if item.cost and item.cost > 1000:
        return f"{item.cost:,} tokens", True
    if item.extra.get("is_link"):
        return "link", False
    if item.size is None:
        return "" if item.extra.get("filled") else "...", False
    return size_text(item.size), item.size > 100_000_000


def spread(width: int, left: Text, right: Text, gap: int = 2) -> Text:
    """One line of exactly `width`, with text at both ends. The left side gives way first."""
    room = width - right.cell_len - (gap if right.cell_len else 0)
    line = Text.assemble(left)  # unlike a copy, this keeps its colour when a style is put under it
    if room < 1:
        line.truncate(max(width, 0), overflow="ellipsis")
        return line
    line.truncate(room, overflow="ellipsis", pad=True)
    if right.cell_len:
        line.append(" " * gap)
        line.append_text(right)
    return line


_CONSOLE = Console(color_system="truecolor", force_terminal=True, width=200)  # only turns text into segments


class Card(Visual):
    """A row of the list. Its height never depends on the width, so long lists stay quick."""

    def __init__(self, lines: Sequence[tuple[Text, Text]]) -> None:
        self._lines = lines

    def __str__(self) -> str:
        return "\n".join(f"{left.plain}  {right.plain}" for left, right in self._lines)

    def get_optimal_width(self, rules: RulesMap, container_width: int) -> int:
        return container_width

    def get_height(self, rules: RulesMap, width: int) -> int:
        return len(self._lines)

    def render_strips(self, width: int, height: int | None, style: Style, options: RenderOptions) -> list[Strip]:
        strips = []
        for left, right in self._lines[:height]:
            line = spread(width, left, right)
            line.stylize_before(style.rich_style)
            strips.append(Strip(line.render(_CONSOLE)))
        return strips


class ItemList(OptionList):
    class MarkClicked(Message):
        pass

    def get_visual_style(self, *component_classes: str, partial: bool = False) -> Style:
        style = super().get_visual_style(*component_classes, partial=partial)
        if self.app.no_color and "option-list--option-highlighted" in component_classes:
            style += Style(reverse=True)  # without colour the cursor would be invisible
        return style

    def on_click(self, event: events.Click) -> None:
        index = event.style.meta.get("option")
        if index is not None and event.x < 4 and not self.options[index].disabled:
            event.prevent_default()  # a click on the mark picks; anywhere else on the row opens
            self.highlighted = index
            self.post_message(self.MarkClicked())


class Line(Widget):
    """A line that lays itself out again whenever the window changes."""

    def __init__(self, **kwargs: str) -> None:
        super().__init__(**kwargs)
        self._left, self._right = Text(), Text()

    def show(self, left: Text, right: Text | None = None) -> None:
        self._left, self._right = left, right or Text()
        self.refresh()

    def render(self) -> RenderResult:
        return spread(self.content_size.width, self._left, self._right)


class HeaderBar(Line):
    def title(self, palette: Palette, crumb: str = "", right: Text | None = None) -> None:
        left = Text.assemble((" ▟▙ ", palette.accent), ("cc-attic", f"bold {palette.fg}"))
        if crumb:
            left.append(f"  /  {crumb}", palette.dim)
        self.show(left, right)


class PickedBar(Line):
    """Adds up what is picked. Hidden while nothing is."""

    def add_up(self, palette: Palette, text: Text | None, action: str = "") -> None:
        self.display = text is not None
        if text is not None:
            text.stylize("reverse" if self.app.no_color else palette.bg)
            self.show(Text.assemble("  ", text), Text(action, f"bold {palette.bg}"))


class KeyBar(Widget):
    """The keys that do something here. The last one always stays, however small the window."""

    def __init__(self, **kwargs: str) -> None:
        super().__init__(**kwargs)
        self._keys: Sequence[tuple[str, str]] = ()
        self._palette = PALETTES["lamp"]

    def show(self, palette: Palette, keys: Sequence[tuple[str, str]]) -> None:
        self._palette, self._keys = palette, keys
        self.refresh()

    def _key(self, key: str, what: str) -> Text:
        p = self._palette
        return Text.assemble((f" {key} ", f"bold {p.accent} on {p.lift}"), (f" {what}   ", p.dim))

    def render(self) -> RenderResult:
        if not self._keys:
            return Text()
        *others, last = (self._key(*pair) for pair in self._keys)
        line = Text(" ")
        for one in others:
            if line.cell_len + one.cell_len + last.cell_len > self.content_size.width:
                break
            line.append_text(one)
        line.append_text(last)
        return line


CSS = """
Screen { background: $attic-bg; color: $attic-fg; overflow: hidden; }
HeaderBar { height: 3; padding: 1 1 0 1; }
#body { height: 1fr; }
#side { width: 24; padding: 1 1; }
#middle { width: 1fr; }
#say { height: auto; padding: 1 3 0 5; }
#find { display: none; height: 1; border: none; padding: 0; margin: 0; background: $attic-panel; }
#find.on { display: block; }
#find-row { height: auto; padding: 0 3 0 4; }
#find-row.on { padding: 1 3 0 4; }
ItemList, VerticalScroll {
    scrollbar-size-vertical: 1; scrollbar-background: $attic-bg; scrollbar-background-hover: $attic-bg;
    scrollbar-background-active: $attic-bg; scrollbar-color: $attic-lift; scrollbar-color-hover: $attic-lift;
    scrollbar-color-active: $attic-accent;
}
VerticalScroll {
    scrollbar-background: $attic-panel; scrollbar-background-hover: $attic-panel;
    scrollbar-background-active: $attic-panel;
}
ItemList { height: 1fr; border: none; padding: 1 1; background: $attic-bg; scrollbar-gutter: stable; }
ItemList:focus { border: none; background: $attic-bg; background-tint: $attic-bg 0%; }
ItemList > .option-list--option { padding: 0 1; }
ItemList > .option-list--option-hover { background: $attic-panel; }
ItemList > .option-list--option-disabled { color: $attic-fg; }
ItemList > .option-list--option-highlighted, ItemList:focus > .option-list--option-highlighted {
    background: $attic-lift; color: $attic-fg; text-style: none;
}
#info { width: 42; background: $attic-panel; padding: 1 2; margin: 0 1 0 1; }
.-medium #info, .-narrow #info, .-narrow #side { display: none; }
.-narrow #say { padding: 1 1 0 5; }
PickedBar { height: 1; background: $attic-accent; padding: 0 2 0 1; display: none; }
KeyBar { height: 2; padding: 1 0 0 0; }
ModalScreen { align: center middle; background: $attic-bg 70%; }
.box {
    width: 76; max-width: 92%; height: auto; max-height: 90%; background: $attic-panel; padding: 1 3;
    border-left: thick $attic-accent;
}
.wide { width: 100; }
.wide ItemList { height: auto; background: $attic-panel; padding: 1 0 0 0; }
.choices { height: 2; padding-top: 1; }
.choice { width: auto; margin-right: 2; }
.gap { padding-top: 1; }
.hint { color: $attic-dim; }
.tall { width: 100; height: 90%; }
.tall ItemList { background: $attic-panel; padding: 1 0; }
.field, .field:focus { border: none; height: 1; padding: 0 1; margin-top: 1; background: $attic-lift; }
Toast { background: $attic-panel; border-left: thick $attic-accent; }
"""
