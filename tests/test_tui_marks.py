import pytest

from cc_attic.settings import SETTINGS
from cc_attic.store import Store
from cc_attic.tui.dialogs import NoteDialog, SettingsDialog
from tests.tui import go_to, list_text, names, on_screen, opened, plain, ready, said


@pytest.fixture
def two(home):
    home.skill("a", "Skill a", source="someone/skills")
    home.skill("b", "Skill b", source="someone/skills")
    return home


async def test_keeping_an_item(two):
    async with opened(two) as pilot:
        screen = pilot.app.main
        await go_to(pilot, "a")
        await pilot.press("space")
        await go_to(pilot, "a")
        await pilot.press("k")
        assert screen.selected == set() and names(screen.shown_items()) == {"b"} and "won't be suggested" in said(pilot)
        await pilot.press("2")
        assert "◆ a" in list_text(pilot)
    async with opened(two) as pilot:  # after a restart
        assert names(pilot.app.main.shown_items()) == {"b"}
        await pilot.press("2")
        await go_to(pilot, "a")
        await pilot.press("k", "1")
        assert names(pilot.app.main.shown_items()) == {"a", "b"}


async def test_keeping_a_whole_group_and_letting_go(two):
    async with opened(two) as pilot:
        await pilot.press("2", "g")
        await go_to(pilot, "someone/skills")
        await pilot.press("k")
        assert all(i.kept for i in pilot.app.inv.items)
        await pilot.press("k")
        assert not any(i.kept for i in pilot.app.inv.items)


async def test_only_kept(two):
    Store(two.env).keep("skill:user:b", True)
    async with opened(two) as pilot:
        await pilot.press("K")
        assert names(pilot.app.main.shown_items()) == {"b"} and "Kept by you" in on_screen(pilot)
        await pilot.press("K")
        assert names(pilot.app.main.shown_items()) == {"a"}
        await pilot.press("K", "escape")
        assert names(pilot.app.main.shown_items()) == {"a"}
        await pilot.press("K", "2")
        assert names(pilot.app.main.shown_items()) == {"a", "b"}


async def test_a_note_says_what_it_was_and_can_be_taken_away(two):
    async with opened(two) as pilot:
        await go_to(pilot, "a")
        await pilot.press("n", *"mine", "enter")
        assert "mine" in list_text(pilot) and "Skill a" not in list_text(pilot)
        assert "Mine." in plain(pilot.app.main.details())
    async with opened(two) as pilot:
        assert "mine" in list_text(pilot)
        await go_to(pilot, "a")
        await pilot.press("n")
        assert isinstance(pilot.app.screen, NoteDialog)
        await pilot.press("escape")
        assert "mine" in list_text(pilot)  # nothing changed
        await pilot.press("n", *["backspace"] * 4, "enter")
        assert "Skill a" in list_text(pilot)


async def test_a_note_on_a_group_is_refused_politely(two):
    async with opened(two) as pilot:
        await pilot.press("2", "g")
        await go_to(pilot, "someone/skills")
        await pilot.press("n")
        assert pilot.app.screen is pilot.app.main and "one item" in said(pilot)


async def test_brackets_in_a_note_are_shown_as_they_are(two):
    async with opened(two) as pilot:
        await go_to(pilot, "a")
        await pilot.press("n", *"[/b]", "enter")
        assert "[/b]" in on_screen(pilot)


async def change(pilot, name, value):
    dialog = pilot.app.screen
    assert isinstance(dialog, SettingsDialog)
    dialog.go_to(name)
    await pilot.press("enter")
    dialog.query_one("Input").value = value
    await pilot.press("enter")


async def test_settings(two):
    async with opened(two, (130, 50)) as pilot:
        await pilot.press("comma")
        text = on_screen(pilot)
        assert all(s.name in text for s in SETTINGS)
        await change(pilot, "trash-days", "soon")
        assert "whole number" in on_screen(pilot) and pilot.app.store.settings["trash_days"] == 30
        await pilot.press("escape")  # leaves the field, not the settings
        await change(pilot, "trash-days", "0")
        assert pilot.app.store.settings["trash_days"] == 0 and "never" in on_screen(pilot)
        await change(pilot, "extra-places", "~/nowhere")
        assert "isn't a folder" in on_screen(pilot) and pilot.app.store.settings["extra_places"] == []


async def test_several_places_and_back_to_the_default(two):
    (two.root / "one dir").mkdir()
    (two.root / "two").mkdir()
    async with opened(two, (130, 50)) as pilot:
        await pilot.press("comma")
        await change(pilot, "extra-places", "~/one dir, ~/two")
        assert [p.rsplit("/", 1)[1] for p in pilot.app.store.settings["extra_places"]] == ["one dir", "two"]
        await change(pilot, "extra-places", "")
        assert pilot.app.store.settings["extra_places"] == []
        await change(pilot, "skill-days", "5")
        await change(pilot, "skill-days", "default")
        assert pilot.app.store.settings["skill_days"] == 90


async def test_a_changed_setting_changes_the_list_after_closing(two):
    async with opened(two) as pilot:
        await pilot.press("comma")
        await change(pilot, "min-age-days", "3650")
        await pilot.press("escape")
        await ready(pilot)
        assert pilot.app.main.shown_items() == []


async def test_colours_change_at_once(two):
    async with opened(two) as pilot:
        await pilot.press("comma")
        pilot.app.screen.go_to("colours")
        await pilot.press("enter")  # goes to the next choice
        await pilot.press("enter")
        assert pilot.app.theme == "paper" and pilot.app.store.settings["colours"] == "paper"
        await pilot.press("escape")
        assert pilot.app.palette.bg == "#fbf7ef"


async def test_settings_work_in_a_small_window(two):
    async with opened(two, (60, 18)) as pilot:
        await pilot.press("comma")
        await change(pilot, "trash-days", "7")
        assert pilot.app.store.settings["trash_days"] == 7


async def test_keeping_one_copy_of_a_project_leaves_the_other_alone(home):
    a = home.repo("w/a", remote="me/a")
    b = home.clone(a, "w/b")
    for path in (a, b):
        home.session(path)
    async with opened(home) as pilot:
        await pilot.press("5")
        await go_to(pilot, "a")
        await pilot.press("k", "r")
        await ready(pilot)
        assert {i.name: i.kept for i in pilot.app.main.shown_items()} == {"a": True, "b": False}


async def test_a_mark_follows_a_project_that_moves(home):
    a = home.repo("w/a", remote="me/a")
    home.session(a)
    async with opened(home) as pilot:
        await pilot.press("5")
        await go_to(pilot, "a")
        await pilot.press("k")
    moved = a.rename(home.root / "w/new-place")
    home.session(moved)
    async with opened(home) as pilot:
        await pilot.press("5")
        assert [i.kept for i in pilot.app.main.shown_items() if i.name == "new-place"] == [True]


async def test_settings_that_cannot_be_saved_say_so(two):
    path = two.write_file(".cc-attic/settings.json", "{")
    async with opened(two, (130, 50)) as pilot:
        await pilot.press("comma")
        for name, value in (("skill-days", "5"), ("colours", "")):
            await change(pilot, name, value)
            assert "It can't be saved" in on_screen(pilot)
            await pilot.press("escape")
            await pilot.press("comma") if not isinstance(pilot.app.screen, SettingsDialog) else None
        assert path.read_text() == "{" and pilot.app.store.settings["skill_days"] == 90
