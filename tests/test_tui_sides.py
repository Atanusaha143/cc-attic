"""Moving between the shelves and the list, and how it shows where you are."""

import pytest

from cc_attic.tui.look import PALETTES
from cc_attic.tui.trash_screen import TrashScreen
from tests.fakehome import DAY, NOW
from tests.test_look import _contrast
from tests.tui import go_to, on_screen, opened, ready, said

ACCENT = PALETTES["lamp"].accent.upper()


@pytest.fixture
def few(home):
    for name in ("a", "b"):
        home.skill(name, f"Skill {name}", source="someone/skills")
    home.plugin("cloud@m", [("user", None)], tokens=8877, installed=NOW - 50 * DAY)
    old = home.repo("w/old-bot", files={"big.bin": "x" * 400_000}, date=NOW - 300 * DAY)
    home.session(old, prompt="Make a bot", when=NOW - 300 * DAY)
    home.age(old, 300)
    return home


def side(pilot):
    return pilot.app.main.query_one("#side")


def active(pilot) -> str:
    """Which box the keys work in."""
    screen = pilot.app.main
    return "shelves" if screen.focused is side(pilot) else "list" if screen.focused is screen.list else "neither"


def lit(pilot) -> set[str]:
    """Which boxes have the colour of the active one, in any part of their border."""
    main = pilot.app.main
    found = {name for name in ("side", "say", "about", "more") if _edge(main.query_one(f"#{name}")) == ACCENT}
    found |= {"list"} if _edge(main.list) == ACCENT else set()
    return found | {f"line {n}" for n, d in enumerate(main.query("Divider")) if d.styles.color.hex.upper() == ACCENT}


def _edge(widget) -> str:
    return widget.styles.border_left[1].hex.upper()


async def test_left_and_right_go_to_the_shelves_and_back(few):
    async with opened(few) as pilot:
        assert active(pilot) == "list"
        await pilot.press("right")
        assert active(pilot) == "list" and pilot.app.main.shelf == 0
        await pilot.press("left")
        assert active(pilot) == "shelves" and pilot.app.main.shelf == 0
        await pilot.press("left")
        assert active(pilot) == "shelves"
        await pilot.press("right")
        assert active(pilot) == "list" and pilot.app.main.shelf == 0


async def test_up_and_down_go_through_the_shelves_and_the_list_follows(few):
    async with opened(few) as pilot:
        await pilot.press("left", "down")
        assert pilot.app.main.shelf == 1 and active(pilot) == "shelves"
        assert {i.name for i in pilot.app.main.shown_items()} == {"a", "b"}
        await pilot.press("up", "up")
        assert pilot.app.main.shelf == 7  # around the end, as in the list
        await pilot.press("down", "down", "enter", "down")
        assert active(pilot) == "list" and pilot.app.main.shelf == 1 and pilot.app.main.list.highlighted == 1


async def test_the_trash_is_the_last_shelf(few):
    async with opened(few) as pilot:
        await pilot.press("left", "up")
        assert "Press enter to open the Trash" in on_screen(pilot) and not isinstance(pilot.app.screen, TrashScreen)
        for key in ("right", "enter"):
            await pilot.press(key)
            await ready(pilot)
            assert isinstance(pilot.app.screen, TrashScreen)
            await pilot.press("escape")
            await ready(pilot)
            assert active(pilot) == "shelves"


@pytest.mark.parametrize("key", ["space", "k", "n", "o"])
async def test_keys_for_one_thing_do_nothing_on_the_shelves(few, key):
    async with opened(few) as pilot:
        await pilot.press("3", "left", key)
        assert pilot.app.screen is pilot.app.main and "Press → first" in said(pilot)
        assert not pilot.app.main.selected and not any(i.kept for i in pilot.app.inv.items)


async def test_a_number_goes_to_a_shelf_and_stays_in_the_same_box(few):
    async with opened(few) as pilot:
        await pilot.press("2")
        assert active(pilot) == "list" and pilot.app.main.shelf == 1
        await pilot.press("left", "3")
        assert active(pilot) == "shelves" and pilot.app.main.shelf == 2


async def test_choosing_a_shelf_ends_a_search(few):
    async with opened(few) as pilot:
        await pilot.press("slash", "a", "enter", "left", "down")
        assert not pilot.app.main.search and pilot.app.main.shelf == 1 and active(pilot) == "shelves"


async def test_a_click_chooses_a_shelf(few):
    async with opened(few) as pilot:
        for name, shelf in (("Plugins", 2), ("Everything", 6), ("Suggested", 0)):
            line = next(y for y, text in enumerate(on_screen(pilot).splitlines()) if name in text[:26])
            await pilot.click(offset=(5, line))
            assert pilot.app.main.shelf == shelf and active(pilot) == "shelves"


async def test_in_a_small_window_the_same_keys_change_the_shelf(few):
    async with opened(few, (80, 30)) as pilot:
        seen = []
        for _ in range(7):
            seen.append(pilot.app.main.shelf)
            await pilot.press("right")
        assert seen == list(range(7)) and pilot.app.main.shelf == 0
        await pilot.press("left")
        assert pilot.app.main.shelf == 6 and active(pilot) == "list"


async def test_making_the_window_small_leaves_the_hidden_shelves(few):
    async with opened(few) as pilot:
        await pilot.press("left", "up")
        await pilot.resize_terminal(80, 30)
        await ready(pilot)
        assert active(pilot) == "list" and pilot.app.main.shelf == 0


async def test_the_box_you_are_in_stands_out(few):
    async with opened(few) as pilot:
        assert lit(pilot) == {"say", "line 0", "list"}
        await pilot.press("left")
        await pilot.pause()
        assert lit(pilot) == {"side"}
        await pilot.press("right")
        await pilot.pause()
        assert lit(pilot) == {"say", "line 0", "list"}
        await pilot.press("slash")
        await pilot.pause()
        assert lit(pilot) == {"say", "line 0", "list"}


async def test_the_key_bar_shows_what_works_in_this_box(few):
    async with opened(few) as pilot:
        assert "← shelves" in on_screen(pilot) and "space pick" in on_screen(pilot)
        await pilot.press("left")
        await pilot.pause()
        assert "→ list" in on_screen(pilot) and "space pick" not in on_screen(pilot)


async def test_the_row_with_the_cursor_has_a_sign_and_only_its_name_is_bold(few):
    async with opened(few) as pilot:
        await pilot.press("2")
        await go_to(pilot, "b")
        rows = [pilot.app.main.list.render_line(y) for y in range(12)]
        bold = {s.text.strip() for row in rows for s in row if s.style and s.style.bold and s.text.strip()}
        marked = [row.text for row in rows if "❯" in row.text]
        assert len(marked) == 1 and "○ b" in marked[0]
        assert "b" in bold and "a" not in bold and "Skill b" not in bold


async def test_what_follows_the_name_is_not_bold(few):
    async with opened(few, (170, 40)) as pilot:
        await go_to(pilot, "cloud")
        row = next(r for y in range(12) if "❯" in (r := pilot.app.main.list.render_line(y)).text)
        assert "cloud  plugin" in row.text
        assert "cloud" in "".join(s.text for s in row if s.style and s.style.bold)
        assert "plugin" not in "".join(s.text for s in row if s.style and s.style.bold)


async def test_the_list_says_where_you_are_in_it(few):
    async with opened(few) as pilot:
        await pilot.press("2")
        await go_to(pilot, "b")
        assert "2 of 2" in on_screen(pilot)


@pytest.mark.parametrize("keys", [(), ("2",), ("left", "up"), ("slash", "z", "z", "z")])
async def test_every_line_of_a_box_is_closed(few, keys):
    async with opened(few) as pilot:
        await pilot.press(*keys)
        await pilot.pause()
        lines = on_screen(pilot).splitlines()
        top = next(n for n, line in enumerate(lines) if "╭" in line)
        end = next(n for n, line in enumerate(lines) if "╰" in line)
        assert lines[top].count("╭") == lines[top].count("╮") == lines[end].count("╰") == 3
        for line in lines[top + 1 : end]:
            assert line.count("│") + line.count("├") + line.count("┤") == 6, line
        divided = [line for line in lines if "├" in line]
        assert len(divided) == 1 and divided[0].count("├") == 2  # the lines under both titles are level


@pytest.mark.parametrize("name", PALETTES)
def test_the_age_colours_are_easy_to_read_and_differ_from_a_warning(name):
    from cc_attic.tui.look import age_colour

    p = PALETTES[name]
    colours = [age_colour(p, days) for days in (0, 29, 30, 89, 90, 179, 180, 364, 365, 4000)]
    assert colours[0] == colours[1] == p.good and len(set(colours)) == 5
    assert all(_contrast(c, behind) >= 4.5 for c in colours for behind in (p.bg, p.panel, p.lift))
    assert p.risk not in colours  # red always means: be careful


async def test_the_age_has_a_colour(few):
    async with opened(few) as pilot:
        from cc_attic.tui.look import age_colour

        await pilot.press("5")
        segments = [s for y in range(8) for s in pilot.app.main.list.render_line(y) if "10 months" in s.text]
        assert segments and segments[0].style.color.name == age_colour(pilot.app.main.palette, 300)


async def test_only_the_name_under_the_cursor_is_bold_in_the_question_too(few):
    async with opened(few) as pilot:
        await pilot.press("2")
        for name in ("a", "b"):
            await go_to(pilot, name)
            await pilot.press("space")
        await pilot.press("t")
        await ready(pilot)
        rows = [pilot.app.screen.list.render_line(y) for y in range(4)]
        bold = {s.text.strip() for row in rows for s in row if s.style and s.style.bold and s.text.strip()}
        assert len(bold & {"a", "b"}) == 1
