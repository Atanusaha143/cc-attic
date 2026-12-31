"""The app: looks for everything in the background and hands it to the screens."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import textual
from rich.segment import Segments
from rich.traceback import Traceback
from textual import work
from textual.app import App
from textual.binding import Binding
from textual.filter import NoColor
from textual.worker import get_current_worker

from cc_attic.claude_cli import ClaudeCli
from cc_attic.env import Env
from cc_attic.inventory import Inventory, fill, scan
from cc_attic.store import Store
from cc_attic.trash import single_instance
from cc_attic.tui.list_screen import ListScreen
from cc_attic.tui.look import (
    CSS,
    NARROW,
    PALETTES,
    Palette,
    ask_terminal_background,
    css_variables,
    pick_palette,
    themes,
)
from cc_attic.tui.moving import Mover

SECOND_WINDOW = "cc-attic is open in another window. Only the first one can change things."


def utcnow() -> datetime:
    return datetime.now(UTC)


class AtticApp(App[None]):
    TITLE = "cc-attic"
    CSS = CSS
    ENABLE_COMMAND_PALETTE = False
    HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (NARROW, "-medium"), (112, "-wide")]
    VERTICAL_BREAKPOINTS = [(0, "-low"), (24, "-high")]
    BINDINGS = [Binding("q", "quit", show=False)]
    main: ListScreen

    def __init__(
        self, env: Env, now: Callable[[], datetime] = utcnow, background: str | None = None, read_only: str = ""
    ) -> None:
        super().__init__()
        self.env, self.now = env, now
        self.store, self.cli = Store(env), ClaudeCli(env)
        self.inv: Inventory | None = None
        self.read_only = read_only  # why nothing can be changed
        self.scanning = False
        self.mover = Mover(self)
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

    async def on_mount(self) -> None:
        self.recolour()
        await self.push_screen(self.main)  # what comes next reports to it
        if self.store.marks_unreadable:
            self.notify(
                f"Nothing can be moved until {self.env.short(self.env.attic_dir)}/marks.json is repaired or deleted.",
                title="What you marked to keep can't be read", severity="warning", markup=False, timeout=12,
            )  # fmt: skip
        if self.store.period_unknown:
            self.notify(
                f"cc-attic deletes nothing by itself until {self.env.short(self.env.attic_dir)}/settings.json "
                "is repaired or deleted.",
                title="Some settings can't be read", severity="warning", markup=False, timeout=12,
            )  # fmt: skip
        self._begin()

    def _fatal_error(self) -> None:
        """The report of a crash, without the values Textual would add: they may hold the password of a server."""
        self.bell()
        report = Traceback(show_locals=False, suppress=[textual])
        self._exit_renderables.append(Segments(self.console.render(report, self.console.options)))
        self._close_messages_no_wait()

    def recolour(self) -> None:
        self.theme = pick_palette(self.store.settings["colours"], self._background)

    @work(thread=True)
    def _begin(self) -> None:
        if not self.read_only:
            self.mover.safely(self.mover.tidy)
        self.call_from_thread(self.look_again)
        self.call_from_thread(self.mover.expire)

    @work(thread=True, exclusive=True, group="looking")
    def look_again(self) -> None:
        worker = get_current_worker()

        self.scanning = True

        def tell(what: Callable[..., None], *args: object) -> None:
            if not worker.is_cancelled:
                self.call_from_thread(what, *args)

        inv = scan(self.env, self.store, self.now(), lambda text: tell(self.main.say_busy, text))
        if self.mover.busy:  # something moved while this looked around, so it may be wrong already
            tell(self.look_again)
            return
        self.scanning = False
        tell(self.main.show, inv)
        fill(inv, self.env, self.store, self.cli, self.main.ready, lambda: worker.is_cancelled)
        tell(self.main.finished)

    async def action_quit(self) -> None:
        if self.mover.busy:
            self.notify("Press q again in a moment.", title=f"Still {self.mover.busy}")
        else:
            self.exit()


def start(env: Env) -> int:
    with single_instance(env) as only:
        app = AtticApp(env, background=ask_terminal_background(), read_only="" if only else SECOND_WINDOW)
        app.run()
    return app.return_code or 0
