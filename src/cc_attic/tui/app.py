"""The app: looks for everything in the background and hands it to the screens."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from textual import work
from textual.app import App
from textual.binding import Binding
from textual.filter import NoColor
from textual.worker import get_current_worker

from cc_attic.claude_cli import ClaudeCli
from cc_attic.env import Env
from cc_attic.inventory import Inventory, fill, scan
from cc_attic.store import Store
from cc_attic.tui.list_screen import ListScreen
from cc_attic.tui.look import CSS, PALETTES, Palette, ask_terminal_background, css_variables, pick_palette, themes


def utcnow() -> datetime:
    return datetime.now(UTC)


class AtticApp(App[None]):
    TITLE = "cc-attic"
    CSS = CSS
    ENABLE_COMMAND_PALETTE = False
    HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (84, "-medium"), (112, "-wide")]
    BINDINGS = [Binding("q", "quit", show=False)]

    def __init__(self, env: Env, now: Callable[[], datetime] = utcnow, background: str | None = None) -> None:
        super().__init__()
        self.env, self.now = env, now
        self.store, self.cli = Store(env), ClaudeCli(env)
        self.inv: Inventory | None = None
        self.read_only = False
        self._background = background
        for theme in themes():
            self.register_theme(theme)
        if self.no_color:  # Textual would only make everything grey
            self._filters = [*self._filters[:-1], NoColor()]
        self.main = ListScreen()

    def get_theme_variable_defaults(self) -> dict[str, str]:
        return css_variables(PALETTES["lamp"])  # the styles are read before a theme is set

    @property
    def palette(self) -> Palette:
        return PALETTES.get(self.theme, PALETTES["lamp"])

    def on_mount(self) -> None:
        self.recolour()
        self.push_screen(self.main)
        self.look_again()

    def recolour(self) -> None:
        self.theme = pick_palette(self.store.settings["colours"], self._background)

    @work(thread=True, exclusive=True)
    def look_again(self) -> None:
        worker = get_current_worker()

        def tell(what: Callable[..., None], *args: object) -> None:
            if not worker.is_cancelled:
                self.call_from_thread(what, *args)

        inv = scan(self.env, self.store, self.now(), lambda text: tell(self.main.say_busy, text))
        tell(self.main.show, inv)
        fill(inv, self.env, self.store, self.cli, self.main.ready, lambda: worker.is_cancelled)
        tell(self.main.finished)


def start(env: Env) -> int:
    app = AtticApp(env, background=ask_terminal_background())
    app.run()
    return app.return_code or 0
