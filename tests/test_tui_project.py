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
        assert " cc-attic   /  shop" in on_screen(pilot) and "≡" not in on_screen(pilot)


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


async def test_a_group_counts_each_file_that_is_picked(shop):
    async with opened(shop) as pilot:
        await enter(pilot)
        await go_to(pilot, "Specs and plans")
        await pilot.press("enter")
        for count, name in enumerate(("new.md", "other.md"), 1):
            await go_to(pilot, name)
            await pilot.press("space")
            assert f"{count} picked" in list_text(pilot)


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


async def test_claude_setup_is_grouped_by_kind(home):
    p = home.repo("w/shop")
    home.write(
        p, ".claude/skills/b-skill/SKILL.md", ".claude/agents/helper.md", ".claude/commands/go.md",
        ".claude/rules/style.md", "CLAUDE.md",
    )  # fmt: skip
    home.session(p)
    async with opened(home) as pilot:
        screen = await enter(pilot)
        await go_to(pilot, "Claude setup")
        await pilot.press("enter")
        names = [r.name for r in screen.rows]
        at = names.index("Claude setup")
        assert names[at + 1 : at + 11] == [
            "Skills", "b-skill", "Agents", "helper", "Commands", "go", "Rules", "rules/style.md",
            "Settings and instructions", "CLAUDE.md",
        ]  # fmt: skip
        await go_to(pilot, "group:setup/Rules")
        assert "Rules  1" in on_screen(pilot) and "1 item" in on_screen(pilot)
        await pilot.press("space")
        assert [i.name for i in screen.picked_items()] == ["rules/style.md"]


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


@pytest.fixture
def dusty(home):
    """A project in use, with old files in it."""
    app = home.repo("w/dusty")
    home.write(app, "specs/old-one.md", "specs/old-two.md", "specs/fresh.md", "graphify-out/graph.json")
    for name in ("specs/old-one.md", "specs/old-two.md", "graphify-out/graph.json"):
        set_mtime(app / name, NOW - 120 * DAY)
    for name in ("specs/fresh.md", "main.txt"):
        set_mtime(app / name, NOW - DAY)
    home.session(app)
    return home


async def test_a_project_in_use_shows_what_is_unused_inside(dusty):
    async with opened(dusty) as pilot:
        await go_to(pilot, "dusty")
        text = list_text(pilot)
        assert "3 unused files inside" in text and "only copy" not in text
        assert "2 documents not used for 90 days or more" in plain(pilot.app.main.details(), 200)
        await pilot.press("space")
        assert "enter" in said(pilot) and "whole project" in said(pilot).lower()


async def test_only_the_unused_part_counts_as_a_leftover(dusty):
    dusty.write_file("w/dusty/large.bin", "x" * 5_000_000)
    async with opened(dusty) as pilot:
        assert "5 MB" not in str(pilot.app.main.query_one("#say").render())


async def test_unused_files_can_be_shown_and_picked_together(dusty):
    async with opened(dusty) as pilot:
        await go_to(pilot, "dusty")
        await pilot.press("enter")
        await ready(pilot)
        screen = pilot.app.screen
        assert "3 files look unused" in on_screen(pilot)
        assert "2 unused" in list_text(pilot)
        assert not screen.selected
        await pilot.press("o")
        assert {r.name for r in screen.rows if r.item} == {"old-one.md", "old-two.md", "graphify-out"}
        await pilot.press("a")
        assert {i.name for i in screen.picked_items()} == {"old-one.md", "old-two.md", "graphify-out"}
        await pilot.press("escape")
        assert pilot.app.screen is screen
        assert "Whole project folder" in {r.name for r in screen.rows}
        await pilot.press("escape")
        assert pilot.app.screen is pilot.app.main
        assert "3 picked inside" in list_text(pilot)


async def test_keeping_the_unused_files_ends_the_suggestion(dusty):
    async with opened(dusty) as pilot:
        await go_to(pilot, "dusty")
        await pilot.press("enter")
        await ready(pilot)
        await pilot.press("o")
        for name in ("group:specs", "group:output"):
            if any(r.id == name for r in pilot.app.screen.rows):
                await go_to(pilot, name)
                await pilot.press("k")
        assert "Nothing here looks unused" in list_text(pilot)
        await pilot.press("escape", "escape")
        assert not next(i for i in pilot.app.main.inv.items if i.name == "dusty").suggested


async def test_details_show_every_sign_of_use(dusty):
    dusty.terminal((40, "cat ~/w/dusty/specs/old-one.md"), (300, "ls"))
    async with opened(dusty) as pilot:
        await go_to(pilot, "dusty")
        text = plain(pilot.app.main.details())
        assert "Signs of use" in text and "Newest file" in text and "yesterday" in text
        await pilot.press("enter")
        await ready(pilot)
        await pilot.press("o")
        await go_to(pilot, "old-two.md")
        text = plain(pilot.app.screen.details())
        assert "Opened by Claude" in text and "not since" in text
        assert "old-one.md" not in {r.name for r in pilot.app.screen.rows}  # the user read it 40 days ago
