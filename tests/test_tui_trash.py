import json

import pytest

from cc_attic.store import Store
from cc_attic.trash import Trash
from cc_attic.tui.app import AtticApp
from cc_attic.tui.confirm import AskDialog
from cc_attic.tui.trash_screen import TrashScreen
from tests.fakehome import DAY, NOW, SECRET, tree_state
from tests.test_trash import as_before, server
from tests.tui import go_to, in_dialog, on_screen, opened, plain, ready, said


class Bin:
    """Fills the Trash as it would have been some days ago."""

    def __init__(self, home):
        home.finder_empties()
        self.home, self.store, self.days = home, Store(home.env), 0
        self.trash = Trash(home.env, self.store, lambda: NOW - self.days * DAY)

    def put(self, name, days_ago=0, only_copy=False, files=1, size=9000):
        self.days = days_ago
        paths = [self.home.write_file(f"w/{name}/{n}.md", "x" * size) for n in range(files)]
        return self.trash.move(name, "doc", paths, only_copy=only_copy)

    def server(self, name, days_ago=0):
        self.days = days_ago
        return server(self.trash, name)

    def titles(self):
        return {e.title for e in self.trash.entries()}


@pytest.fixture
def bin(home):
    return Bin(home)


async def open_trash(pilot):
    await pilot.press("z")
    await ready(pilot)
    assert isinstance(pilot.app.screen, TrashScreen)


async def type_text(pilot, text):
    await pilot.press(*text)
    await pilot.pause()


# when the app opens


async def test_start_forgets_old_settings_and_says_so(home, bin):
    bin.server("old", days_ago=31), bin.server("new", days_ago=1)
    home.session(home.at("w/x"), when=NOW - 2 * DAY)  # so the time in between really passed
    async with opened(home) as pilot:
        assert "Deleted 1 expired thing" in said(pilot) and "Freed" not in said(pilot)
    assert bin.titles() == {"new"}


async def test_files_are_left_to_the_mac(home, bin):
    bin.put("plain", days_ago=31), bin.put("precious", days_ago=99, only_copy=True)
    home.session(home.at("w/x"), when=NOW - 2 * DAY)
    async with opened(home) as pilot:
        assert said(pilot) == "" and pilot.app.screen is pilot.app.main
        await open_trash(pilot)
        assert on_screen(pilot).count("any day now") == 2
    assert bin.titles() == {"plain", "precious"}


async def test_what_the_mac_deleted_is_no_longer_listed(home, bin):
    bin.put("old", days_ago=31), bin.put("new", days_ago=1)
    home.at("w/old").rmdir()
    next(p for p in home.binned().values() if p.stat().st_ino == bin.trash.entries()[1].items[0].ino).unlink()
    async with opened(home) as pilot:
        assert said(pilot) == "" and pilot.app.mover.count == 1
        await open_trash(pilot)
        assert "new" in on_screen(pilot) and "old" not in on_screen(pilot)


async def test_interrupted_move_is_reported_at_start(home, bin):
    entry = bin.put("half")
    record = home.at(".cc-attic/trash") / entry.id / "entry.json"
    record.write_text(json.dumps(json.loads(record.read_text()) | {"state": "moving"}))
    async with opened(home) as pilot:
        assert "Put half back" in said(pilot)
    assert home.at("w/half/0.md").exists() and bin.titles() == set()


async def test_read_only_window_deletes_nothing_at_start(home, bin):
    bin.server("old", days_ago=31), bin.put("precious", days_ago=99, only_copy=True)
    home.session(home.at("w/x"), when=NOW - 2 * DAY)
    entry = bin.put("half")
    record = home.at(".cc-attic/trash") / entry.id / "entry.json"
    record.write_text(json.dumps(json.loads(record.read_text()) | {"state": "moving"}))
    before = tree_state(home.at(".cc-attic/trash"))
    async with opened(home, read_only="Not here.") as pilot:
        assert pilot.app.screen is pilot.app.main
        await open_trash(pilot)
        for key in ("r", "x", "e"):
            await pilot.press(key)
        assert isinstance(pilot.app.screen, TrashScreen) and said(pilot).count("Not here.") == 3
    assert tree_state(home.at(".cc-attic/trash")) == before


async def test_things_that_go_soon_are_mentioned_and_stand_out(home, bin):
    bin.put("soon", days_ago=26), bin.put("later", days_ago=2)
    async with opened(home) as pilot:
        assert "1 thing in the Trash is deleted within 7 days" in said(pilot)
        await open_trash(pilot)
        text = on_screen(pilot)
        assert "4 days left" in text and "28 days left" in text
        card = {r.name: pilot.app.screen.card(r) for r in pilot.app.screen.rows}
        accent = pilot.app.palette.accent
        assert accent in repr(card["soon"]._lines) and accent not in repr(card["later"]._lines)


# the screen


async def test_empty_trash(home):
    async with opened(home) as pilot:
        await open_trash(pilot)
        assert "The Trash is empty" in on_screen(pilot)
        for key in ("r", "x", "e", "enter", "space", "t"):
            await pilot.press(key)
        assert isinstance(pilot.app.screen, TrashScreen)
        await pilot.press("escape")
        assert pilot.app.screen is pilot.app.main


async def test_it_shows_what_is_in_it(home, bin):
    bin.put("one", days_ago=3), bin.put("two", days_ago=1, only_copy=True, files=2)
    async with opened(home) as pilot:
        assert "Trash" in on_screen(pilot)
        await open_trash(pilot)
        text = on_screen(pilot)
        assert "2 things, 37 KB" in text and "your Mac deletes files after 30 days" in text
        assert "one" in text and "2 files in ~/w/two" in text and "may be the only copy" in text and "~/w/one" in text


async def test_restore_an_entry(home, bin):
    home.skill("mine")
    Trash(home.env, bin.store, lambda: NOW).move("mine", "skill", [home.claude / "skills/mine"], only_copy=True)
    async with opened(home) as pilot:
        await open_trash(pilot)
        await pilot.press("r")
        await ready(pilot)
        assert "is back" in said(pilot) and "The Trash is empty" in on_screen(pilot)
        await pilot.press("escape")
        assert "mine" in {i.name for i in pilot.app.main.inv.items}


async def test_restore_one_file_from_a_group(home, bin):
    bin.put("two", files=2)
    async with opened(home) as pilot:
        await open_trash(pilot)
        await pilot.press("enter", "down", "r")
        await ready(pilot)
        assert home.at("w/two/0.md").exists() and not home.at("w/two/1.md").exists()
    assert [len(e.items) for e in bin.trash.entries()] == [1]


async def test_restoring_next_to_something_says_so(home, bin):
    bin.put("one")
    home.write_file("w/one/0.md", "new")
    async with opened(home) as pilot:
        await open_trash(pilot)
        await pilot.press("r")
        await ready(pilot)
        assert "0 (restored).md was put next to what is there now" in said(pilot)


async def test_restoring_says_what_is_no_longer_there(home, bin):
    bin.put("two", files=2)
    home.binned()["0.md"].unlink()
    async with opened(home) as pilot:
        await open_trash(pilot)
        await pilot.press("r")
        await ready(pilot)
        assert "two is back" in said(pilot) and "0.md was no longer in the Mac Trash" in said(pilot)
    assert home.at("w/two/1.md").exists() and bin.titles() == set()


async def test_delete_now_asks_first(home, bin):
    bin.put("one"), bin.put("two", days_ago=1)
    async with opened(home) as pilot:
        await open_trash(pilot)
        await go_to(pilot, "one")
        await pilot.press("x")
        await ready(pilot)
        assert "Delete one for good?" in on_screen(pilot) and "can't be undone" in on_screen(pilot)
        await pilot.press("enter")
        await ready(pilot)
        assert bin.titles() == {"one", "two"}
        await pilot.press("x", "right", "enter")
        await ready(pilot)
        assert "Freed 12 KB" in said(pilot)
    assert bin.titles() == {"two"}


async def test_deleting_an_only_copy_needs_the_word_delete(home, bin):
    bin.put("precious", only_copy=True)
    async with opened(home) as pilot:
        await open_trash(pilot)
        await pilot.press("x")
        await ready(pilot)
        for text in ("y", "Delete ", "delet"):
            await type_text(pilot, text)
            await pilot.press("enter")
            await ready(pilot)
            assert bin.titles() == {"precious"}
            if not isinstance(pilot.app.screen, AskDialog):
                await pilot.press("x")
            pilot.app.screen.query_one("Input").value = ""
        await type_text(pilot, "delete")
        await pilot.press("enter")
        await ready(pilot)
    assert bin.titles() == set()


async def test_emptying_names_the_only_copies(home, bin):
    bin.put("plain"), bin.put("precious", only_copy=True)
    async with opened(home) as pilot:
        await open_trash(pilot)
        await pilot.press("e")
        await ready(pilot)
        text = on_screen(pilot)
        assert "Delete all 2 things for good?" in text and "precious" in text and "Type delete" in text
        await pilot.press("escape")
        await ready(pilot)
        assert bin.titles() == {"plain", "precious"}
        await pilot.press("e")
        await type_text(pilot, "delete")
        await pilot.press("enter")
        await ready(pilot)
        assert "The Trash is empty" in on_screen(pilot)
    assert bin.titles() == set()


async def test_the_help_says_that_only_what_is_listed_gets_deleted(home, bin):
    bin.put("plain")
    async with opened(home) as pilot:
        await open_trash(pilot)
        assert "e delete all" in " ".join(on_screen(pilot).split())
        await pilot.press("question_mark")
        await pilot.pause()
        said = " ".join(on_screen(pilot).split())
        assert "delete everything listed here. It asks first" in said and "empty the Trash" not in said


async def test_emptying_without_only_copies_needs_no_word(home, bin):
    bin.put("plain")
    async with opened(home) as pilot:
        await open_trash(pilot)
        await pilot.press("e", "right", "enter")
        await ready(pilot)
    assert bin.titles() == set()


async def test_a_delete_that_fails_says_so(home, bin, monkeypatch):
    bin.put("one")

    def fails(*args, **kwargs):
        raise PermissionError(13, "Permission denied")

    async with opened(home) as pilot:
        await open_trash(pilot)
        monkeypatch.setattr("cc_attic.trash.shutil.rmtree", fails)
        await pilot.press("x", "right", "enter")
        await ready(pilot)
        assert "Permission denied" in said(pilot) and "partly deleted" in on_screen(pilot)


async def test_when_nothing_deletes_them_it_says_so(home, bin):
    home.finder_empties(False)
    bin.store.set("trash_days", 0)
    bin.put("one", days_ago=300), bin.server("db", days_ago=300)
    async with opened(home) as pilot:
        await open_trash(pilot)
        assert "files stay until the Mac Trash is emptied" in on_screen(pilot) and on_screen(pilot).count("stays") == 2


async def test_what_an_older_version_kept_says_so(home, bin):
    as_before(home, bin.put("one", days_ago=300, only_copy=True))
    async with opened(home) as pilot:
        assert said(pilot) == "" and pilot.app.screen is pilot.app.main
        await open_trash(pilot)
        about = plain(pilot.app.screen.details(), 200)
        assert "stays" in on_screen(pilot) and "cc-attic keeps this one itself" in about and "your Mac" not in about
        await pilot.press("r")
        await ready(pilot)
    assert home.at("w/one/0.md").exists()


async def test_emptying_says_that_the_rest_of_the_mac_trash_stays(home, bin):
    other = home.write_file(".Trash/holiday.jpg")
    bin.put("one")
    async with opened(home) as pilot:
        await open_trash(pilot)
        await pilot.press("e")
        await ready(pilot)
        assert "Everything else in the Mac Trash stays" in in_dialog(pilot)
        await pilot.press("right", "enter")
        await ready(pilot)
    assert bin.titles() == set() and list(home.at(".Trash").iterdir()) == [other]


async def test_the_trash_fits_a_small_window(home, bin):
    bin.put("one", only_copy=True)
    async with opened(home, size=(60, 16)) as pilot:
        await open_trash(pilot)
        assert "one" in on_screen(pilot) and "30 days left" in on_screen(pilot)


# found by the independent review


async def test_when_the_time_may_not_have_passed_settings_stay(home, bin):
    bin.server("old", days_ago=31)  # no chat since then, so the clock may be wrong
    async with opened(home) as pilot:
        assert said(pilot) == "" and pilot.app.screen is pilot.app.main
    assert bin.titles() == {"old"}


async def test_something_unexpected_shows_no_secret_and_the_app_goes_on(home, bin, monkeypatch):
    bin.put("a")

    def fails(entry_id, *more):
        password = SECRET
        raise RuntimeError(password)

    async with opened(home) as pilot:
        monkeypatch.setattr(pilot.app.mover.trash, "restore", fails)
        await open_trash(pilot)
        await pilot.press("r")
        await ready(pilot)
        assert "RuntimeError" in said(pilot) and SECRET not in said(pilot)
        assert pilot.app.mover.allowed() and bin.titles() == {"a"}


async def test_something_unexpected_at_the_start_shows_no_secret(home, bin, monkeypatch):
    def fails(self):
        password = SECRET
        raise RuntimeError(password)

    monkeypatch.setattr(Trash, "recover", fails)
    async with opened(home) as pilot:
        assert "RuntimeError" in said(pilot) and SECRET not in said(pilot) and pilot.app.inv


async def test_a_crash_report_holds_no_values(home):
    async with opened(home) as pilot:
        try:
            password = SECRET
            raise RuntimeError("the text of the error")
        except RuntimeError:
            pilot.app._fatal_error()
        report = "".join(s.text for r in pilot.app._exit_renderables for s in r.segments)
        assert "the text of the error" in report and password not in report
        pilot.app._exit_renderables.clear()


async def test_the_list_is_on_screen_before_anything_reports_to_it(home, monkeypatch):
    seen = []
    monkeypatch.setattr(AtticApp, "_begin", lambda app: seen.append(app.main.is_mounted and app.main.query("#say")))
    async with opened(home):
        assert len(seen) == 1 and seen[0]
