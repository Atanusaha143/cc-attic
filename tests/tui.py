"""Helpers for driving the app in tests."""

from contextlib import asynccontextmanager
from io import StringIO

from rich.console import Console

from cc_attic.tui.app import AtticApp
from tests.fakehome import NOW, FakeHome


@asynccontextmanager
async def opened(home: FakeHome, size=(130, 40), wait=True, **options):
    """The running app, once everything has loaded."""
    app = AtticApp(home.env, now=lambda: NOW, **options)
    async with app.run_test(size=size) as pilot:
        if wait:
            await ready(pilot)
        yield pilot


async def ready(pilot):
    """Waits until nothing runs in the background. One job can start the next, so waiting once isn't enough."""
    while any(not worker.is_finished for worker in pilot.app.workers):
        await pilot.app.workers.wait_for_complete()
        await pilot.pause()
    await pilot.pause()
    pilot.app.main.flush()
    await pilot.pause()


async def go_to(pilot, wanted: str):
    """Puts the cursor on a row, by its id or its name."""
    screen = pilot.app.screen
    for index, row in enumerate(screen.rows):
        if wanted in (row.id, row.name):
            screen.list.highlighted = index
            await pilot.pause()
            return
    raise AssertionError(f"{wanted} isn't among {[r.name for r in screen.rows]}")


def names(items):
    return {i.name for i in items}


def list_text(pilot) -> str:
    return "\n".join(str(o.prompt) for o in pilot.app.screen.list.options)


def said(pilot) -> str:
    """Every message the app has shown."""
    return "\n".join(f"{n.title}: {n.message}" for n in pilot.app._notifications)


def plain(renderable, width=60) -> str:
    out = StringIO()
    Console(file=out, width=width, color_system=None).print(renderable)
    return out.getvalue()


def in_dialog(pilot) -> str:
    """What the dialog says, without the screen behind it."""
    return " ".join(" ".join(str(w.content) for w in pilot.app.screen.query("Static")).split())


def on_screen(pilot) -> str:
    """The text a person sees right now."""
    return "\n".join(strip.text for strip in pilot.app.screen._compositor.render_strips())
