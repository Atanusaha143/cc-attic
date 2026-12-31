import json
import os

import pytest

from cc_attic.scan.projects import encode
from cc_attic.store import Store
from cc_attic.tui.project_screen import ProjectScreen
from tests.fakehome import DAY, NOW, SECRET, set_mtime, snapshot
from tests.tui import go_to, list_text, names, on_screen, opened, plain, ready, said


@pytest.fixture
def shop(home):
    """A project with documents, one of them kept and one in git, and two chats."""
    p = home.repo("w/shop", files={"specs/shared.md": "# Shared\n", "main.py": "x"})
    for name, days in (("new", 1), ("other", 5), ("keep", 9)):
        set_mtime(
            home.write_file(f"w/shop/specs/{name}.md", f"# About {name}\n\n\x1b[31mtext of {name}\n"), NOW - days * DAY
        )
    home.write_file("w/shop/graphify-out/g.json", "{}")
    home.write_file("w/shop/.mcp.json", json.dumps({"mcpServers": {"x": {"env": {"K": SECRET}}}}))
    home.session(p, prompt="first chat")
    home.running(os.getpid(), home.session(p, prompt="open chat").stem, p)
    home.data_folder(encode(p), memory=["MEMORY.md"])
    Store(home.env).keep(f"doc:{p}/specs/keep.md", True)
    return home


async def enter(pilot):
    await pilot.press("5")
    await go_to(pilot, "shop")
    await pilot.press("enter")
    await pilot.app.workers.wait_for_complete()
    await pilot.pause()
    assert isinstance(pilot.app.screen, ProjectScreen)
    return pilot.app.screen


def picked(screen):
    return {i.name for i in screen.picked_items()}


async def test_a_project_opens_with_its_parts_and_nothing_picked(shop):
    async with opened(shop) as pilot:
        screen = await enter(pilot)
        assert [r.name for r in screen.rows] == [
            "Chats", "Specs and plans", "Tool output", "Claude setup", "Memory", "Whole project folder"
        ]  # fmt: skip
        assert picked(screen) == set() and "~/w/shop" in on_screen(pilot)


async def test_picking_a_group_skips_kept_and_locked_files(shop):
    async with opened(shop) as pilot:
        screen = await enter(pilot)
        await go_to(pilot, "Specs and plans")
        await pilot.press("space")
        assert picked(screen) == {"new.md", "other.md"}
        assert "◐ ▸ Specs and plans" in list_text(pilot)  # not everything in it goes
        await go_to(pilot, "Tool output")
        await pilot.press("space")
        assert "● ▸ Tool output" in list_text(pilot)


async def test_a_single_file_can_be_unpicked(shop):
    async with opened(shop) as pilot:
        screen = await enter(pilot)
        await go_to(pilot, "Specs and plans")
        await pilot.press("space")
        await go_to(pilot, "Specs and plans")
        await pilot.press("enter")
        await go_to(pilot, "other.md")
        await pilot.press("space")
        assert picked(screen) == {"new.md"}


async def test_kept_and_locked_files_say_why(shop):
    async with opened(shop) as pilot:
        screen = await enter(pilot)
        await go_to(pilot, "Specs and plans")
        await pilot.press("enter")
        for name, why in (("keep.md", "Press k"), ("shared.md", "in git")):
            await go_to(pilot, name)
            await pilot.press("space")
            assert picked(screen) == set() and why in said(pilot)
        await go_to(pilot, "Memory")
        await pilot.press("space")
        assert picked(screen) == set() and "never removed" in said(pilot)


async def test_a_picks_only_what_the_search_shows(shop):
    async with opened(shop) as pilot:
        screen = await enter(pilot)
        await pilot.press("/", *"about new", "enter")
        assert "other.md" not in list_text(pilot)
        await pilot.press("a")
        assert picked(screen) == {"new.md"}
        await pilot.press("escape")
        assert pilot.app.screen is screen and picked(screen) == {"new.md"}


async def test_picks_stay_when_leaving_and_coming_back(shop):
    async with opened(shop) as pilot:
        await enter(pilot)
        await go_to(pilot, "Specs and plans")
        await pilot.press("space", "escape")
        main = pilot.app.main
        assert pilot.app.screen is main and "2 picked inside" in list_text(pilot) and "2 picked" in on_screen(pilot)
        assert "KB to free" in on_screen(pilot)
        screen = await enter(pilot)
        assert picked(screen) == {"new.md", "other.md"}


async def test_the_whole_folder_and_single_files_exclude_each_other(shop):
    Store(shop.env).keep(f"doc:{shop.root}/w/shop/specs/keep.md", False)
    async with opened(shop) as pilot:
        screen = await enter(pilot)
        await go_to(pilot, "Specs and plans")
        await pilot.press("space")
        await go_to(pilot, "Whole project folder")
        await pilot.press("space")
        assert picked(screen) == {"shop"}
        await pilot.press("escape")
        assert "1 picked" in on_screen(pilot) and "inside" not in list_text(pilot)
        screen = await enter(pilot)
        await go_to(pilot, "Specs and plans")
        await pilot.press("space")
        assert picked(screen) == {"new.md", "other.md", "keep.md"}


async def test_a_project_with_kept_files_cannot_go_as_a_whole(shop):
    async with opened(shop) as pilot:
        await pilot.press("5")
        await go_to(pilot, "shop")
        await pilot.press("space")
        assert pilot.app.main.selected == set() and "keep.md" in said(pilot)
        screen = await enter(pilot)
        await go_to(pilot, "Whole project folder")
        await pilot.press("space")
        assert picked(screen) == set()


async def test_keeping_a_file_and_letting_go(shop):
    async with opened(shop) as pilot:
        screen = await enter(pilot)
        await go_to(pilot, "Specs and plans")
        await pilot.press("space")
        await go_to(pilot, "Specs and plans")
        await pilot.press("enter")
        await go_to(pilot, "new.md")
        await pilot.press("k")
        assert picked(screen) == {"other.md"} and "◆ new.md" in list_text(pilot)
        await go_to(pilot, "keep.md")
        await pilot.press("k")
        await go_to(pilot, "new.md")
        await pilot.press("k", "escape")
        await go_to(pilot, "shop")
        await pilot.press("space")
        assert names(i for i in pilot.app.inv.items if i.id in pilot.app.main.selected) == {"shop"}


async def test_sorting_inside_a_group(shop):
    async with opened(shop) as pilot:
        screen = await enter(pilot)
        await go_to(pilot, "Specs and plans")
        await pilot.press("enter")

        def files():
            return [r.name for r in screen.rows if r.name.endswith(".md") and r.name != "shared.md"]

        assert files() == ["new.md", "other.md", "keep.md"]  # the newest first
        await pilot.press("s", "s")
        assert screen.sort_by == "name" and files() == ["keep.md", "new.md", "other.md"]


async def test_preview_shows_text_without_terminal_codes(shop):
    async with opened(shop) as pilot:
        await enter(pilot)
        await go_to(pilot, "Specs and plans")
        await pilot.press("enter")
        await go_to(pilot, "new.md")
        assert "text of new" in plain(pilot.app.screen.details())
        await pilot.press("p")
        assert "text of new" in on_screen(pilot) and "\x1b" not in on_screen(pilot)
        await pilot.press("escape")
        assert isinstance(pilot.app.screen, ProjectScreen)


async def test_secrets_in_settings_never_reach_the_screen(shop):
    async with opened(shop) as pilot:
        await enter(pilot)
        await go_to(pilot, "Claude setup")
        await pilot.press("enter")
        await go_to(pilot, ".mcp.json")
        assert SECRET not in on_screen(pilot)
        await pilot.press("p")
        assert SECRET not in on_screen(pilot)


async def test_an_empty_project(home):
    home.session(home.repo("w/shop"), prompt="hi").unlink()
    home.claude_json(projects={str(home.root / "w/shop"): {}})
    async with opened(home) as pilot:
        screen = await enter(pilot)
        assert [r.name for r in screen.rows] == ["Whole project folder"]


@pytest.mark.parametrize("size", [(130, 36), (80, 24), (60, 18)])
async def test_every_key_works_at_any_size(shop, size):
    async with opened(shop, size) as pilot:
        screen = await enter(pilot)
        for key in screen.all_keys():
            if key not in ("q", "escape"):
                await pilot.press(key)
        while pilot.app.screen is not screen:
            await pilot.press("escape")
        assert pilot.app.is_running


async def test_looking_again_keeps_what_was_picked_inside(shop):
    async with opened(shop) as pilot:
        await enter(pilot)
        await go_to(pilot, "Specs and plans")
        await pilot.press("space", "escape", "r")
        await ready(pilot)
        assert "2 picked inside" in list_text(pilot)


async def test_details_of_a_document(shop):
    shop.write_file("w/shop/specs/plain.md", "# plain.md\n\nbody\n")
    async with opened(shop) as pilot:
        await enter(pilot)
        await go_to(pilot, "Specs and plans")
        await pilot.press("enter")
        await go_to(pilot, "plain.md")
        text = plain(pilot.app.screen.details(), 200)
        assert text.count("plain.md") == 3  # its name, where it is, and how it starts
        assert "Changed" in text and "Added" not in text and "Project" not in text
        await go_to(pilot, "new.md")
        assert "About new\n" in "\n".join(x.rstrip() for x in plain(pilot.app.screen.details(), 200).splitlines())


async def test_dialogs_say_how_to_close_them(shop):
    async with opened(shop, (80, 40)) as pilot:
        await pilot.press("5")
        for key in ("i", "question_mark"):
            await pilot.press(key)
            assert "esc" in on_screen(pilot) and "close" in on_screen(pilot)
            await pilot.press("escape")


async def test_browsing_changes_nothing_outside_the_apps_own_folder(shop):
    before = snapshot(shop.root)
    async with opened(shop) as pilot:
        screen = await enter(pilot)
        for key in [k for k in screen.all_keys() if k not in ("q", "escape")]:
            await pilot.press(key)
        while pilot.app.screen is not pilot.app.main:
            await pilot.press("escape")
        for key in [k for k in pilot.app.main.all_keys() if k != "q"]:
            await pilot.press(key)
            await pilot.press("escape")
        await ready(pilot)
    assert snapshot(shop.root) == before
