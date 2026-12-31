"""One of each kind goes to the Trash and comes back after a restart, and the home folder is as it was."""

import json

from cc_attic.tui.confirm import ConfirmDialog
from cc_attic.tui.trash_screen import TrashScreen
from tests.fakehome import SECRET, snapshot
from tests.tui import go_to, on_screen, opened, ready, said

RECORDS = ("installed_plugins.json", "settings.json", ".claude.json")  # the claude command writes these its own way


def state(home):
    """Every file with its content, except cc-attic's own, and what the `claude` command wrote as facts."""
    files = {k: v for k, v in snapshot(home.root).items() if not k.startswith((".cc-attic", "claude-calls"))}
    files = {k: v for k, v in files.items() if not k.endswith(RECORDS)}
    plugins = json.loads((home.claude / "plugins/installed_plugins.json").read_text())["plugins"]
    installs = {(name, r["scope"], r.get("projectPath")) for name, rows in plugins.items() for r in rows}
    settings = {str(f.relative_to(home.root)): json.loads(f.read_text()) for f in home.root.rglob("settings.json")}
    return files, installs, json.loads(home.at(".claude.json").read_text()), settings


async def pick(pilot, name):
    await go_to(pilot, name)
    await pilot.press("space")


async def test_one_of_each_kind_goes_and_comes_back(full_home):
    home = full_home
    before = state(home)
    async with opened(home) as pilot:
        await pilot.press("7", "g", "g")
        await go_to(pilot, "shop-basket")
        await pilot.press("enter")
        await ready(pilot)
        await pilot.press("/", *"rules.md", "enter")
        document = next(r.item for r in pilot.app.screen.rows if r.item and r.item.kind == "doc")
        await go_to(pilot, document.id)
        await pilot.press("space", "escape", "escape")
        for name in ("old-helper", "api-toolkit", "web", "workshop-bot"):
            await pick(pilot, name)
        await pilot.press("t")
        await ready(pilot)
        assert isinstance(pilot.app.screen, ConfirmDialog) and "Move 5 things to the Trash?" in on_screen(pilot)
        assert SECRET not in on_screen(pilot)
        for _ in range(2):  # the second question is about what may be the only copy
            await pilot.press("right", "enter")
            await ready(pilot)
        assert "Moved 5 things to the Trash" in said(pilot)
    assert not document.path.exists() and not (home.claude / "skills/old-helper").exists()
    assert state(home)[1] < before[1] and "web" not in state(home)[2]["mcpServers"]

    async with opened(home) as pilot:
        await pilot.press("z")
        await ready(pilot)
        assert isinstance(pilot.app.screen, TrashScreen) and "5 things" in on_screen(pilot)
        for _ in range(5):
            await pilot.press("r")
            await ready(pilot)
        assert "The Trash is empty" in on_screen(pilot)
    assert state(home) == before
