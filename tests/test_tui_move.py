import asyncio
import os
import threading

import pytest

from cc_attic import removal
from cc_attic.files import disk_size
from cc_attic.scan.plugins import is_on
from cc_attic.store import Store
from cc_attic.trash import Trash, single_instance
from cc_attic.tui.app import SECOND_WINDOW
from cc_attic.tui.confirm import AskDialog, ConfirmDialog
from cc_attic.tui.dialogs import TextDialog
from cc_attic.tui.project_screen import ProjectScreen
from cc_attic.words import size_text
from tests.fakehome import DAY, NOW, snapshot
from tests.tui import go_to, in_dialog, names, on_screen, opened, plain, ready, said


@pytest.fixture
def stocked(home):
    home.finder_empties()
    app = home.repo("w/shop", remote="me/shop", files={"main.py": "x"})
    home.write(app, "specs/one.md", "specs/two.md", "specs/three.md")
    home.session(app, "s1", prompt="hello")
    home.skill("mine")
    home.skill("theirs", source="a/b")
    home.pack("big", ["part"])
    old = home.repo("w/old-bot", remote="me/old-bot", files={"big.bin": "x" * 400_000}, date=NOW - 300 * DAY)
    for sid in ("o1", "o2"):
        home.session(old, sid, prompt="Make a bot", when=NOW - 300 * DAY)
    home.age(old, 300)
    home.plugin("p@m", [("user", None), ("project", app)])
    return home


async def pick(pilot, *wanted):
    for name in wanted:
        await go_to(pilot, name)
        await pilot.press("space")


async def ask(pilot):
    """Presses t and waits until everything was looked at."""
    await pilot.press("t")
    await ready(pilot)
    return pilot.app.screen


async def confirm(pilot):
    await pilot.press("right", "enter")
    await ready(pilot)


def trash(home):
    return Trash(home.env, Store(home.env), lambda: NOW)


def listed(pilot):
    return names(pilot.app.main.inv.items)


# asking


async def test_dialog_lists_everything_with_sizes_and_warnings(stocked):
    async with opened(stocked) as pilot:
        await pilot.press("7")
        await pick(pilot, "mine", "old-bot", "big")
        dialog = await ask(pilot)
        text = on_screen(pilot)
        assert isinstance(dialog, ConfirmDialog)
        assert "Move 2 things to the Trash?" in text and "KB" in text
        assert "may be the only copy: no known source" in text
        assert "stays: 1 skill still uses this folder: part" in text
        assert "Files go to the Mac Trash. You can restore them for 30 days. Then your Mac deletes them." in in_dialog(
            pilot
        )
        assert "settings of plugins" not in text
        assert "That frees no space until they are deleted" in text
        assert "2 chats go along, and are deleted for good after 30 days" in text
        once = "1 may be the only copy. Your Mac deletes it after 30 days and doesn't ask again."
        assert once in in_dialog(pilot) and "old-bot  in old-bot" not in text


async def test_cancel_is_preselected_and_escape_changes_nothing(stocked):
    before = snapshot(stocked.root)
    async with opened(stocked) as pilot:
        await pilot.press("7")
        await pick(pilot, "mine")
        for key in ("enter", "escape"):
            await ask(pilot)
            await pilot.press(key)
            await ready(pilot)
            assert pilot.app.screen is pilot.app.main and pilot.app.main.selected == {"skill:user:mine"}
    after = snapshot(stocked.root)
    assert {k: v for k, v in after.items() if ".cc-attic" not in k} == {
        k: v for k, v in before.items() if ".cc-attic" not in k
    }
    assert trash(stocked).entries() == []


async def test_nothing_picked(stocked):
    async with opened(stocked) as pilot:
        await pilot.press("t")
        assert pilot.app.screen is pilot.app.main and "Nothing is picked" in said(pilot)


async def test_nothing_that_can_go_has_no_move_button(stocked):
    async with opened(stocked) as pilot:
        await pilot.press("7")
        await pick(pilot, "big")
        await ask(pilot)
        assert "Nothing can be moved" in on_screen(pilot) and "Move to Trash" not in on_screen(pilot)
        await pilot.press("right", "enter")
        await ready(pilot)
        assert (stocked.claude / "skills/big").exists() and pilot.app.screen is pilot.app.main


async def test_dialog_fits_a_small_window(stocked):
    async with opened(stocked, size=(60, 16)) as pilot:
        await pilot.press("7")
        await pick(pilot, "mine", "theirs", "old-bot")
        await ask(pilot)
        text = on_screen(pilot)
        assert "Cancel" in text and "Move to Trash" in text and "Move 3 things" in text


# moving and undoing


async def test_confirming_moves_and_updates_the_list(stocked):
    async with opened(stocked) as pilot:
        await pilot.press("7")
        await pick(pilot, "mine", "theirs")
        await ask(pilot)
        await confirm(pilot)
        assert not (stocked.claude / "skills/mine").exists() and not (stocked.claude / "skills/theirs").exists()
        assert not {"mine", "theirs"} & listed(pilot) and pilot.app.main.selected == set()
        assert "Moved 2 things to the Trash" in said(pilot) and "u" in said(pilot)
    assert {e.title for e in trash(stocked).entries()} == {"mine", "theirs"}


async def test_undo_brings_back_the_last_move(stocked):
    async with opened(stocked) as pilot:
        before = snapshot(stocked.root / ".claude")
        await pilot.press("7")
        await pick(pilot, "mine", "old-bot")
        await ask(pilot)
        await confirm(pilot)
        await pilot.press("u")
        await ready(pilot)
        assert snapshot(stocked.root / ".claude") == before and stocked.at("w/old-bot/big.bin").exists()
        assert {"mine", "old-bot"} <= listed(pilot) and "Put 2 things back" in said(pilot)
        await pilot.press("u")
        assert "Nothing to undo" in said(pilot)
    assert trash(stocked).entries() == []


async def test_only_the_last_move_is_undone(stocked):
    async with opened(stocked) as pilot:
        await pilot.press("7")
        for name in ("mine", "theirs"):
            await pick(pilot, name)
            await ask(pilot)
            await confirm(pilot)
        await pilot.press("u")
        await ready(pilot)
        assert "theirs" in listed(pilot) and "mine" not in listed(pilot)


async def test_failures_are_reported_and_stay_in_the_list(stocked, monkeypatch):
    async with opened(stocked) as pilot:
        await pilot.press("7")
        await pick(pilot, "mine", "theirs")
        await ask(pilot)
        Store(stocked.env).keep("skill:user:mine", True)
        pilot.app.store = pilot.app.mover.store = Store(stocked.env)
        await confirm(pilot)
        assert isinstance(pilot.app.screen, TextDialog)
        assert "1 thing stayed" in on_screen(pilot) and "you marked it to keep" in on_screen(pilot)
        assert "mine" in listed(pilot) and "theirs" not in listed(pilot)


async def test_unticking_in_the_dialog(stocked):
    async with opened(stocked) as pilot:
        await pilot.press("7")
        await pick(pilot, "mine", "theirs")
        dialog = await ask(pilot)
        dialog.list.highlighted = [c.item.name for c in dialog.checks].index("mine")
        await pilot.press("space")
        assert "Move 1 thing to the Trash?" in on_screen(pilot)
        await confirm(pilot)
        assert (stocked.claude / "skills/mine").exists() and not (stocked.claude / "skills/theirs").exists()
        assert "mine" in listed(pilot)


async def test_a_whole_project_takes_its_rows_along(stocked):
    stocked.skill("shop-skill", where=stocked.at("w/shop"))
    async with opened(stocked) as pilot:
        await pilot.press("7")
        assert "shop-skill" in listed(pilot)
        await pick(pilot, "shop")
        await ask(pilot)
        assert "3 untracked files" in on_screen(pilot) or "untracked" in on_screen(pilot)
        await confirm(pilot)
        assert not {"shop", "shop-skill"} & listed(pilot) and not stocked.at("w/shop").exists()


async def test_the_app_does_not_quit_while_moving(stocked, monkeypatch):
    go, move = threading.Event(), removal.move_all

    def slow(*args, **kwargs):
        go.wait(5)
        return move(*args, **kwargs)

    monkeypatch.setattr("cc_attic.tui.moving.move_all", slow)
    async with opened(stocked) as pilot:
        await pilot.press("7")
        await pick(pilot, "theirs")
        await ask(pilot)
        await pilot.press("right", "enter")
        await asyncio.sleep(0.05)
        await pilot.press("q")
        assert pilot.app.is_running and "still" in said(pilot).lower()
        await pilot.press("t")
        assert not isinstance(pilot.app.screen, ConfirmDialog)
        go.set()
        await ready(pilot)
        assert "theirs" not in listed(pilot)


# inside a project


async def test_moving_documents_from_a_project(stocked):
    async with opened(stocked) as pilot:
        await pilot.press("7")
        await go_to(pilot, "shop")
        await pilot.press("enter")
        await ready(pilot)
        await go_to(pilot, "group:specs")
        await pilot.press("enter")
        await pick(pilot, "one.md", "two.md")
        dialog = await ask(pilot)
        text = on_screen(pilot)
        assert "Move 2 things to the Trash?" in text and text.count("may be the only copy: it isn't in git") == 2
        dialog.list.highlighted = [c.item.name for c in dialog.checks].index("two.md")
        await pilot.press("space")
        await confirm(pilot)
        assert isinstance(pilot.app.screen, ProjectScreen)
        assert not stocked.at("w/shop/specs/one.md").exists() and stocked.at("w/shop/specs/two.md").exists()
        assert "one.md" not in on_screen(pilot) and "two.md" in on_screen(pilot)
        await pilot.press("u")
        await ready(pilot)
        assert stocked.at("w/shop/specs/one.md").exists() and "one.md" in on_screen(pilot)
        await pilot.press("escape")
        assert pilot.app.screen is pilot.app.main


async def test_moving_the_whole_project_from_inside_goes_back_to_the_list(stocked):
    async with opened(stocked) as pilot:
        await pilot.press("7")
        await go_to(pilot, "old-bot")
        await pilot.press("enter")
        await ready(pilot)
        await pick(pilot, "Whole project folder")
        await ask(pilot)
        await confirm(pilot)
        assert pilot.app.screen is pilot.app.main and "old-bot" not in listed(pilot)


async def test_things_picked_inside_projects_go_from_the_main_list_too(stocked):
    async with opened(stocked) as pilot:
        await pilot.press("7")
        await go_to(pilot, "shop")
        await pilot.press("enter")
        await ready(pilot)
        await go_to(pilot, "group:specs")
        await pilot.press("enter")
        await pick(pilot, "one.md")
        await pilot.press("escape")
        await pick(pilot, "mine")
        await ask(pilot)
        assert "one.md  in shop" in on_screen(pilot)
        await confirm(pilot)
        assert not stocked.at("w/shop/specs/one.md").exists() and "picked" not in on_screen(pilot)


# plugins


async def test_missing_folders_are_cleaned_and_the_dialog_says_so(home):
    home.plugin("p@m", [("user", None), ("local", home.at("gone/a")), ("local", home.at("gone/b"))])
    async with opened(home) as pilot:
        await pilot.press("7")
        await pick(pilot, "Installs in missing folders")
        await ask(pilot)
        text = on_screen(pilot)
        assert "Clean up 2 records?" in text and "can't be undone" in text and "Move to Trash" not in text
        await confirm(pilot)
        assert "Cleaned up 2 records" in said(pilot) and "Installs in missing folders" not in listed(pilot)
        await pilot.press("u")
        assert "Nothing to undo" in said(pilot)
    assert trash(home).entries() == []


async def test_plugin_goes_and_comes_back(home):
    home.plugin("p@m", [("user", None)])
    async with opened(home) as pilot:
        await pilot.press("7")
        await pick(pilot, "p")
        await ask(pilot)
        size = size_text(disk_size(home.claude / "plugins/cache/m/p/1.0.0"))  # on some disks a folder takes space too
        assert "may bring a newer version" in on_screen(pilot) and f"Trash?   {size}" in on_screen(pilot)
        await confirm(pilot)
        assert "p" not in listed(pilot)
        await pilot.press("u")
        await ready(pilot)
        assert "p" in listed(pilot)


async def test_a_skill_that_is_off_says_so_and_where_to_change_it(home):
    home.skill("quiet", description="d" * 400)
    home.settings(skillOverrides={"quiet": "off"})
    async with opened(home) as pilot:
        await pilot.press("7")
        await go_to(pilot, "quiet")
        await ready(pilot)
        shown = " ".join(on_screen(pilot).split())
        assert "quiet skill off" in shown and "Turned off" in shown and "Tokens" not in shown
        await pilot.press("o")
        await ready(pilot)
        assert "Type /skills in Claude Code" in said(pilot) and not isinstance(pilot.app.screen, AskDialog)


async def test_turning_a_plugin_off_asks_first(home):
    home.plugin("p@m", [("user", None)])
    async with opened(home) as pilot:
        await pilot.press("7")
        await go_to(pilot, "p")
        await pilot.press("o")
        await ready(pilot)
        assert isinstance(pilot.app.screen, AskDialog) and "Turn off p?" in on_screen(pilot)
        await pilot.press("enter")
        await ready(pilot)
        assert is_on(home.env, "p@m", None)
        await pilot.press("o")
        await ready(pilot)
        await confirm(pilot)
        assert not is_on(home.env, "p@m", None) and "new sessions" in said(pilot)
        assert pilot.app.main.current.item.state == "off"
        await pilot.press("o")
        await ready(pilot)
        assert "Turn on p?" in on_screen(pilot)


async def test_turning_needs_one_install(stocked):
    async with opened(stocked) as pilot:
        await pilot.press("7")
        await go_to(pilot, "p")
        await pilot.press("o")
        assert "2 installs" in said(pilot) and pilot.app.screen is pilot.app.main
        await go_to(pilot, "mine")
        await pilot.press("o")
        assert "Only plugins" in said(pilot)


# windows that may not change anything


async def test_read_only_window_changes_nothing_and_says_why(stocked):
    async with opened(stocked, read_only=SECOND_WINDOW) as pilot:
        await pilot.press("7")
        await pick(pilot, "mine")
        for key in ("t", "u"):
            await pilot.press(key)
            assert pilot.app.screen is pilot.app.main
        await go_to(pilot, "p")
        await pilot.press("o")
        assert pilot.app.screen is pilot.app.main and said(pilot).count(SECOND_WINDOW) == 3


def test_only_the_first_window_may_change_things(home, monkeypatch):
    from cc_attic import cli
    from cc_attic.tui import app

    seen = []
    monkeypatch.setattr(app.AtticApp, "run", lambda self: seen.append(self.read_only))
    monkeypatch.setattr(app, "ask_terminal_background", lambda: None)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(cli.sys.stdout, "isatty", lambda: True, raising=False)
    monkeypatch.setenv("HOME", os.fspath(home.root))
    cli.main([])
    with single_instance(home.env):
        cli.main([])
        cli.main(["--home", os.fspath(home.root)])
    cli.main(["--home", os.fspath(home.root)])
    assert seen == ["", SECOND_WINDOW, SECOND_WINDOW, ""]


async def test_marks_that_cannot_be_saved_are_reported(stocked):
    stocked.write_file(".cc-attic/marks.json", "{half")
    async with opened(stocked) as pilot:
        assert "What you marked to keep can't be read" in said(pilot)
        await pilot.press("7")
        await go_to(pilot, "mine")
        await pilot.press("k")
        assert said(pilot).count("Not saved") == 1 and not pilot.app.main.current.item.kept
        await pilot.press("n", "x", "enter")
        await pilot.pause()
        assert said(pilot).count("Not saved") == 2
        await go_to(pilot, "shop")
        await pilot.press("enter")
        await ready(pilot)
        await go_to(pilot, "Specs and plans")
        await pilot.press("k")
        assert said(pilot).count("Not saved") == 3
    assert stocked.at(".cc-attic/marks.json").read_text() == "{half"


async def test_chats_of_an_only_copy_are_mentioned_too(stocked):
    stocked.write_file("w/old-bot/.git/info/exclude", "docs/\n")
    stocked.write_file("w/old-bot/docs/plan.md")
    async with opened(stocked) as pilot:
        await pilot.press("7")
        await pick(pilot, "old-bot")
        await ask(pilot)
        text = on_screen(pilot)
        assert "may be the only copy: git ignores docs" in text and "1 may be the only copy." in text
        assert "2 chats go along, and are deleted for good after 30 days" in text


@pytest.mark.parametrize("text", ['{"trash_days": 0,}', '{"trash_days": "never"}'])
async def test_it_says_that_nothing_is_deleted_while_the_period_is_unknown(stocked, text):
    stocked.write_file(".cc-attic/settings.json", text)
    async with opened(stocked) as pilot:
        assert "cc-attic deletes nothing by itself until ~/.cc-attic/settings.json is repaired" in said(pilot)


# the keys at the bottom


USEFUL = "space pick t move to Trash enter open ← shelves / search k keep z Trash q quit"


def keys(pilot) -> str:
    return " ".join(on_screen(pilot).rstrip().splitlines()[-1].split())


@pytest.mark.parametrize(
    ("width", "shown"),
    [
        (170, f"{USEFUL} n note s sort , settings ? all keys"),
        (110, f"{USEFUL} ? all keys"),
        (80, "space pick t move to Trash enter open ←→ shelf / search ? all keys"),
    ],
)  # fmt: skip
async def test_the_most_useful_keys_come_first(stocked, width, shown):
    async with opened(stocked, (width, 40)) as pilot:
        assert keys(pilot) == shown


async def test_undo_is_shown_while_there_is_something_to_undo(stocked):
    async with opened(stocked) as pilot:
        await pilot.press("7")
        await pick(pilot, "mine")
        assert "u undo" not in keys(pilot)
        await ask(pilot)
        await confirm(pilot)
        assert "t move to Trash u undo" in keys(pilot)
        await pilot.press("u")
        await ready(pilot)
        assert "u undo" not in keys(pilot)


async def test_plugins_show_how_to_turn_one_off(home):
    home.plugin("p@m", [("user", None)])
    async with opened(home) as pilot:
        assert "turn off" not in keys(pilot)
        await pilot.press("3")
        assert "o turn off or on" in keys(pilot)


async def test_a_project_shows_how_to_remove_what_is_in_it(stocked):
    async with opened(stocked) as pilot:
        await pilot.press("5")
        await go_to(pilot, "old-bot")
        await pilot.press("enter")
        await ready(pilot)
        assert keys(pilot).startswith("space pick t move to Trash enter open p read") and keys(pilot).endswith(
            "esc back"
        )


async def test_a_worktree_says_why_it_stays_before_it_is_picked(stocked):
    side = stocked.worktree(stocked.at("w/shop"), "w/side")
    stocked.session(side, "s9")
    stocked.write(side, "specs/new.md")
    async with opened(stocked) as pilot:
        await pilot.press("5")
        await go_to(pilot, "side")
        about = " ".join(plain(pilot.app.main.details(), 200).split())
        assert "git -C ~/w/shop worktree remove ~/w/side" in about and "only copy" not in about
        await pilot.press("space")
        assert not pilot.app.main.selected and "git -C ~/w/shop worktree remove ~/w/side" in said(pilot)
        await go_to(pilot, "side")
        await pilot.press("enter")
        await ready(pilot)
        await go_to(pilot, f"project:{side}")
        await pilot.press("space")
        assert not pilot.app.screen.selected
        await go_to(pilot, "group:specs")
        await pilot.press("space")
        assert [i.name for i in pilot.app.screen.picked_items()] == ["new.md"]  # what is in it can still go


# what may be the only copy


async def test_one_page_asks_about_everything(stocked):
    async with opened(stocked) as pilot:
        await pilot.press("7")
        await pick(pilot, "theirs", "mine")
        dialog = await ask(pilot)
        assert [c.item.name for c in dialog.checks] == ["mine", "theirs"]  # what is at risk comes first
        await pilot.press("enter")  # Cancel is preselected
        await ready(pilot)
        assert trash(stocked).entries() == [] and len(pilot.app.main.selected) == 2
        await ask(pilot)
        await pilot.press("right", "enter")
        await ready(pilot)
        assert pilot.app.screen is pilot.app.main and "Moved 2 things to the Trash" in said(pilot)
    assert {e.title for e in trash(stocked).entries()} == {"mine", "theirs"}


async def test_several_only_copies_are_counted_even_on_a_low_screen(stocked):
    stocked.write_file("w/old-bot/docs/plan.md")
    async with opened(stocked, size=(80, 20)) as pilot:
        await pilot.press("7")
        await pick(pilot, "mine", "old-bot")
        await ask(pilot)
        text = in_dialog(pilot)
        assert "2 may be the only copy. Your Mac deletes them after 30 days and doesn't ask again." in text
        for part in ("2 may be the only copy.", "! may be the only copy: no known source", "Cancel", "Move to Trash"):
            assert part in on_screen(pilot)


async def test_unticked_only_copies_are_not_warned_about(stocked):
    async with opened(stocked) as pilot:
        await pilot.press("7")
        await pick(pilot, "mine", "theirs")
        dialog = await ask(pilot)
        dialog.list.highlighted = [c.item.name for c in dialog.checks].index("mine")
        await pilot.press("space")
        assert "1 may be the only copy" not in in_dialog(pilot)
        await confirm(pilot)
        assert pilot.app.screen is pilot.app.main
    assert {e.title for e in trash(stocked).entries()} == {"theirs"}


async def test_when_the_mac_never_empties_its_trash(stocked):
    stocked.finder_empties(False)
    async with opened(stocked) as pilot:
        await pilot.press("7")
        await pick(pilot, "mine", "old-bot")
        await ask(pilot)
        text = in_dialog(pilot)
        assert "You can restore them until it's emptied" in text and "30 days" not in text
        assert "1 may be the only copy. Emptying the Mac Trash deletes it, and that doesn't ask again." in text


async def test_settings_of_plugins_are_kept_by_the_app(stocked):
    async with opened(stocked) as pilot:
        await pilot.press("3")
        await go_to(pilot, "p")
        await pilot.press("space")
        await ask(pilot)
        text = in_dialog(pilot)
        assert "cc-attic keeps the settings of plugins and servers for 30 days" in text and "Mac Trash" not in text


async def test_chats_that_go_along_are_always_mentioned(stocked):
    stocked.finder_empties(False)
    stocked.write_file("w/old-bot/docs/plan.md")  # so it may be the only copy
    async with opened(stocked) as pilot:
        await pilot.press("7")
        await pick(pilot, "old-bot")
        await ask(pilot)
        assert "2 chats go along, and are deleted for good when the Mac Trash is emptied" in in_dialog(pilot)


async def test_what_became_an_only_copy_while_asking_stays(stocked):
    skill, old = stocked.claude / "skills/theirs/SKILL.md", stocked.at("w/old-bot")
    async with opened(stocked) as pilot:
        await pilot.press("7")
        await pick(pilot, "theirs", "old-bot")
        dialog = await ask(pilot)
        assert not any(c.only_copy for c in dialog.checks)
        stocked.write_file(skill, skill.read_text() + "my own change\n")
        stocked.git(old, "commit", "-q", "--allow-empty", "-m", "not pushed")
        await pilot.press("right", "enter")
        await ready(pilot)
        text = on_screen(pilot)
        assert "2 things stayed" in text and text.count("may be the only copy now") == 2
    assert "my own change" in skill.read_text() and old.exists() and trash(stocked).entries() == []


async def test_saved_data_of_a_plugin_is_mentioned(stocked):
    stocked.plugin("q@m", [("user", None)])
    stocked.write_file(".claude/plugins/data/q-m/state.json", "saved")
    async with opened(stocked) as pilot:
        await pilot.press("3")
        await go_to(pilot, "q")
        await pilot.press("space")
        await ask(pilot)
        assert "Data that a plugin saved goes to the Mac Trash" in in_dialog(pilot)
