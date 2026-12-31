import time

import pytest

from cc_attic.cli import main
from cc_attic.facts import only_copy
from cc_attic.model import Scope
from cc_attic.store import Store
from cc_attic.tui.list_screen import SKILL_KINDS
from cc_attic.words import size_text
from tests.fakehome import DAY, NOW, SECRET
from tests.tui import go_to, list_text, names, on_screen, opened, plain, ready, said


@pytest.fixture
def stocked(home):
    """A few things of each kind."""
    app = home.repo("w/shop", remote="me/shop", files={"README.md": "# Shop\n\nSells things online.\n"})
    home.session(app)
    home.session("/w", when=NOW - 40 * DAY)
    for name in ("a", "b"):
        home.skill(name, f"Skill {name}", source="someone/skills")
    home.skill("[bold]x", "Has [red]brackets", source="other/skills")
    home.skill("shared", where=app, tracked=True)
    home.write_file(home.claude / "agents/checker.md", "---\nname: checker\ndescription: Checks\n---\n")
    home.plugin("cloud@m", [("user", None)], tokens=8877, installed=NOW - 50 * DAY)
    home.claude_json(mcpServers={"postgres": {"command": "pg", "env": {"P": SECRET}}})
    old = home.repo("w/old-bot", files={"big.bin": "x" * 400_000}, date=NOW - 300 * DAY)
    home.session(old, prompt="Make a bot", when=NOW - 300 * DAY)
    home.age(old, 300)
    return home


async def test_starts_with_suggestions_and_nothing_picked(stocked):
    async with opened(stocked) as pilot:
        screen = pilot.app.main
        assert screen.selected == set()
        assert names(screen.shown_items()) == {"a", "b", "[bold]x", "cloud", "old-bot"}
        assert "5 things look like leftovers" in on_screen(pilot)


async def test_type_and_scope_filters_combine(stocked):
    async with opened(stocked) as pilot:
        await pilot.press("2", "c")
        screen = pilot.app.main
        assert screen.scope_filter is Scope.USER and "User" in on_screen(pilot)
        assert names(screen.shown_items()) == {"a", "b", "[bold]x", "checker"}
        assert all(i.kind in SKILL_KINDS for i in screen.shown_items())
        await pilot.press("c")
        assert names(screen.shown_items()) == {"shared"}
        await pilot.press("c")
        assert screen.scope_filter is None


async def test_every_shelf_can_be_reached_both_ways(stocked):
    async with opened(stocked) as pilot:
        seen = []
        await pilot.press("left")
        for _ in range(8):  # the last one is the Trash
            seen.append(pilot.app.main.shelf)
            await pilot.press("down")
        assert seen == list(range(8)) and pilot.app.main.shelf == 0
        for n in range(7):
            await pilot.press(str(n + 1))
            assert pilot.app.main.shelf == n


async def test_locked_items_cannot_be_picked_and_say_why(stocked):
    async with opened(stocked) as pilot:
        await pilot.press("2", "c", "c")
        await go_to(pilot, "shared")
        await pilot.press("space")
        assert pilot.app.main.selected == set() and "in git" in said(pilot)


async def test_picking_a_group_skips_kept_items(stocked):
    Store(stocked.env).keep("skill:user:b", True)
    async with opened(stocked) as pilot:
        await pilot.press("2", "g")
        await go_to(pilot, "someone/skills")
        await pilot.press("space")
        assert pilot.app.main.selected == {"skill:user:a"}
        await go_to(pilot, "someone/skills")
        await pilot.press("space")
        assert pilot.app.main.selected == set()


async def test_kept_items_cannot_be_picked_by_accident(stocked):
    Store(stocked.env).keep("skill:user:b", True)
    async with opened(stocked) as pilot:
        await pilot.press("2")
        await go_to(pilot, "b")
        await pilot.press("space")
        assert pilot.app.main.selected == set() and "Press k" in said(pilot)


async def test_a_group_folds_and_opens(stocked):
    async with opened(stocked) as pilot:
        await pilot.press("2", "g")
        await go_to(pilot, "someone/skills")
        await pilot.press("enter")
        assert "○ a" not in list_text(pilot) and pilot.app.main.current.name == "someone/skills"
        await pilot.press("enter")
        assert "○ a" in list_text(pilot)


async def test_a_plugin_opens_to_show_its_installs(home):
    a, b = home.repo("w/a"), home.repo("w/b")
    home.plugin("cloud@m", [("local", a), ("project", b)], tokens=8877)
    async with opened(home) as pilot:
        await pilot.press("3")
        await go_to(pilot, "cloud")
        await pilot.press("space")
        assert pilot.app.main.selected == {f"plugin:local:cloud@m:{a}"}  # the shared one can't be removed here
        await go_to(pilot, "cloud")
        await pilot.press("enter")
        await go_to(pilot, "~/w/b")
        assert f"cd {b} && claude plugin uninstall cloud@m" in " ".join(plain(pilot.app.main.details(), 300).split())


async def test_brackets_in_names_are_shown_as_they_are(stocked):
    async with opened(stocked) as pilot:
        assert "[bold]x" in list_text(pilot)
        await go_to(pilot, "[bold]x")
        assert "[bold]x" in plain(pilot.app.main.details()) and "Has [red]brackets" in on_screen(pilot)


async def test_the_list_shows_before_the_slow_details(stocked, monkeypatch):
    import threading

    go = threading.Event()
    monkeypatch.setattr("cc_attic.inventory._size", lambda item, stop: go.wait(10) and 5_000_000)
    async with opened(stocked, wait=False) as pilot:
        for _ in range(100):
            await pilot.pause(0.05)
            if pilot.app.main.rows:
                break
        assert "old-bot" in list_text(pilot) and "..." in list_text(pilot)
        go.set()
        await ready(pilot)
        assert "..." not in list_text(pilot) and "5 MB" in list_text(pilot)


async def test_leaving_while_it_still_looks_does_not_hang(stocked, monkeypatch):
    monkeypatch.setattr("cc_attic.inventory._size", lambda item, stop: time.sleep(0.2) or 1)
    start = time.time()
    async with opened(stocked, wait=False) as pilot:
        await pilot.pause(0.3)
        await pilot.press("q")
    assert time.time() - start < 5


@pytest.mark.parametrize("size", [(130, 36), (100, 30), (80, 24)])
async def test_nothing_ever_moves_the_list_sideways(stocked, size):
    async with opened(stocked, size) as pilot:

        def place():
            region = pilot.app.main.list.region
            return region.x, region.width

        before = place()
        for keys in (["down", "space"], ["/", "a"], ["escape"], ["7"], ["2", "g"]):
            await pilot.press(*keys)
            await pilot.pause()
            assert place() == before


async def test_the_bar_adds_up_what_is_picked(stocked):
    async with opened(stocked) as pilot:
        assert not pilot.app.main.query_one("PickedBar").display
        for name in ("cloud", "old-bot"):
            await go_to(pilot, name)
            await pilot.press("space")
        text = on_screen(pilot)
        assert "2 picked" in text and "8,877 fewer tokens in every session" in text
        freed = sum(i.size for i in pilot.app.main.shown_items() if i.name in ("cloud", "old-bot"))
        assert f"{freed / 1000:.0f} KB to free" in text


async def test_what_is_picked_stays_picked_on_another_shelf(stocked):
    async with opened(stocked) as pilot:
        await go_to(pilot, "cloud")
        await pilot.press("space", "2")
        assert "1 picked" in on_screen(pilot)
        await pilot.press("3")
        assert "●" in list_text(pilot)


async def test_search_looks_everywhere(stocked):
    async with opened(stocked) as pilot:
        await pilot.press("/", *"postgres", "enter")
        assert names(pilot.app.main.shown_items()) == {"postgres"} and "1 found" in on_screen(pilot)
        await pilot.press("escape")
        assert len(pilot.app.main.shown_items()) == 5
        await pilot.press("/", *"zzz")
        assert "Nothing found" in on_screen(pilot)


async def test_keys_typed_into_the_search_do_nothing_else(stocked):
    async with opened(stocked) as pilot:
        await pilot.press("/", "q", "3", "space", "g")
        assert pilot.app.main.search == "q3 g" and pilot.app.main.shelf == 0 and pilot.app.is_running


async def test_what_was_not_used_for_longest_comes_first(stocked):
    ago = {name: (NOW - days * DAY).timestamp() * 1000 for name, days in (("a", 200), ("b", 20))}
    stocked.claude_json(skillUsage={name: {"usageCount": 1, "lastUsedAt": at} for name, at in ago.items()})
    async with opened(stocked) as pilot:
        for key in ("1", "2", "7"):
            await pilot.press(key)
            items = pilot.app.main.shown_items()
            last = [i.use.last.timestamp() if i.use and i.use.last else 0 for i in items]
            assert last == sorted(last) and len(set(last)) > 1, key
            unseen = [i.suggested for i in items if not (i.use and i.use.last)]
            assert unseen == sorted(unseen, reverse=True)  # among those without any use, the suggested ones first
        assert "by last use" not in on_screen(pilot)  # the usual order needs no words


async def test_sorting(stocked):
    async with opened(stocked) as pilot:
        await pilot.press("7")
        screen = pilot.app.main
        await pilot.press("s")
        flags = [i.suggested for i in screen.shown_items()]
        assert flags == sorted(flags, reverse=True) and "suggested first" in on_screen(pilot)
        await pilot.press("s")
        sizes = [i.size or 0 for i in screen.shown_items()]
        assert screen.sort_by == "size" and sizes == sorted(sizes, reverse=True) and "by size" in on_screen(pilot)
        await pilot.press("s", "s")
        assert screen.sort_by == "name" and [i.name.lower() for i in screen.shown_items()] == sorted(
            i.name.lower() for i in screen.shown_items()
        )


async def test_details_say_what_why_and_what_happens(stocked):
    async with opened(stocked) as pilot:
        await go_to(pilot, "old-bot")
        text = " ".join(plain(pilot.app.main.details(), 200).split())
        for part in ("Make a bot", "10 months", "~/w/old-bot", "Not used for 300 days", "If you remove it", "only copy",
                     "no remote"):  # fmt: skip
            assert part in text, part


async def test_details_of_two_copies_say_how_they_differ(home):
    a = home.repo("w/a", remote="me/a")
    b = home.clone(a, "w/b")
    home.write_file(b / "new.txt")
    home.commit_all(b)
    home.write_file(b / "main.txt", "changed")
    for path in (a, b):
        home.session(path)
    async with opened(home) as pilot:
        await pilot.press("5")
        await go_to(pilot, "a")
        text = " ".join(plain(pilot.app.main.details(), 200).split())
        assert "~/w/b has 1 more commit" in text and "1 uncommitted file" in text


async def test_a_small_window_can_still_show_details(stocked):
    async with opened(stocked, (80, 24)) as pilot:
        await go_to(pilot, "old-bot")
        await pilot.press("i")
        assert "Signs of use" in on_screen(pilot)
        await pilot.press("end")
        await pilot.pause()
        assert "If you remove it" in on_screen(pilot)
        await pilot.press("escape")
        assert pilot.app.screen is pilot.app.main


async def test_every_key_works_in_a_small_window(stocked):
    async with opened(stocked, (60, 18)) as pilot:
        assert "old-bot" in on_screen(pilot) or "cloud" in on_screen(pilot)
        for key in pilot.app.main.all_keys():
            if key not in ("q", "ctrl+q"):
                await pilot.press(key)
                await pilot.press("escape")
        assert pilot.app.is_running


async def test_300_items_are_quick(home):
    for n in range(300):
        home.write_file(home.claude / f"skills/skill-{n}/SKILL.md", f"---\ndescription: number {n}\n---\n")
    async with opened(home) as pilot:
        await pilot.press("2")
        screen = pilot.app.main
        for act, limit in ((screen.action_pick, 0.03), (lambda: screen.action_shelf(6), 0.2)):
            start = time.perf_counter()  # not through pilot.press, which itself takes longer than the app
            for _ in range(5):
                act()
            assert (time.perf_counter() - start) / 5 < limit


async def test_looking_again_finds_what_is_new_and_keeps_the_place(stocked):
    async with opened(stocked) as pilot:
        await go_to(pilot, "old-bot")
        await pilot.press("space")
        await go_to(pilot, "old-bot")
        stocked.skill("fresh", source="someone/skills")
        await pilot.press("r")
        await ready(pilot)
        assert "fresh" in names(pilot.app.inv.items) and pilot.app.main.current.name == "old-bot"
        assert len(pilot.app.main.selected) == 1


async def test_problems_are_shown(home):
    home.skill("x", source="a/b")
    home.env.claude_json.write_text("{")
    async with opened(home) as pilot:
        assert "couldn't read ~/.claude.json" in on_screen(pilot)


async def test_an_empty_home(home):
    async with opened(home) as pilot:
        assert "Nothing here" in on_screen(pilot)
        await pilot.press("space", "enter", "g", "s", "c", "down", "7")
        assert pilot.app.is_running


async def test_a_click_on_the_mark_picks(stocked):
    async with opened(stocked) as pilot:
        await go_to(pilot, "cloud")
        screen = pilot.app.main
        line = next(y for y in range(screen.list.size.height) if "cloud" in screen.list.render_line(y).text)
        await pilot.click(screen.list, offset=(2, line + 1))
        assert screen.selected
        await pilot.click(screen.list, offset=(30, line + 1))
        assert len(screen.selected) == 1  # elsewhere on the row it only opens or moves


def test_without_a_terminal_it_says_what_to_do(home, capsys):
    assert main(["--home", str(home.root)]) == 2
    assert "cc-attic report" in capsys.readouterr().err


async def test_an_item_inside_a_project_says_which_one(stocked):
    async with opened(stocked) as pilot:
        assert "old-bot  in" not in list_text(pilot)
        await pilot.press("2")
        assert "shared  in shop" in list_text(pilot)


async def test_the_cursor_starts_on_the_first_row(stocked):
    async with opened(stocked) as pilot:
        assert pilot.app.main.list.highlighted == 0


async def test_names_are_readable_in_a_medium_window(stocked):
    stocked.skill("a-rather-long-skill-name", source="a/b")
    async with opened(stocked, (100, 30)) as pilot:
        assert "a-rather-long-skill-name" in on_screen(pilot) and not pilot.app.main.query_one("#info").display


async def test_things_without_a_scope_come_before_the_first_heading(home):
    home.plugin("cloud@m", [("user", None), ("local", home.root / "w/gone")])
    async with opened(home) as pilot:
        await pilot.press("3")
        assert [r.name for r in pilot.app.main.rows] == [
            "Installs in missing folders",
            "User, in every project",
            "cloud",
        ]
        assert "no use seen" not in str(pilot.app.main.list.options[0].prompt)


async def test_the_total_counts_projects_and_the_path_shows_once(stocked):
    async with opened(stocked) as pilot:
        items = pilot.app.inv.items
        assert size_text(sum(i.size or 0 for i in items if i.name != "shared")) + " on disk" in on_screen(pilot)
        await go_to(pilot, "old-bot")
        assert plain(pilot.app.main.details(), 200).count("~/w/old-bot") == 1


# one line for each thing


def cards(pilot) -> dict[str, list[str]]:
    """The lines of each row."""
    screen = pilot.app.main
    return {r.name: str(o.prompt).split("\n") for r, o in zip(screen.rows, screen.list.options, strict=True)}


async def test_a_thing_takes_one_line_and_its_text_is_on_the_right(stocked):
    async with opened(stocked, (170, 40)) as pilot:
        await pilot.press("2")
        rows = cards(pilot)
        assert "Skill a" not in list_text(pilot) and "Checks" not in list_text(pilot)
        assert len(rows["a"]) == len(rows["User, in every project"]) == 1
        assert [name for name, lines in rows.items() if not lines[-1].strip()] == [
            "checker",
            "shared",
        ]  # each group's end
        await go_to(pilot, "a")
        assert "Skill a" in on_screen(pilot)


async def test_a_small_window_has_no_right_side_so_the_text_stays_in_the_list(stocked):
    async with opened(stocked, (100, 40)) as pilot:
        await pilot.press("2")
        assert "Skill a" in list_text(pilot) and len(cards(pilot)["a"]) == 3


@pytest.mark.parametrize("width", [112, 120, 130, 145, 146, 147, 160, 200])
async def test_a_warning_is_never_cut_off(stocked, width):
    async with opened(stocked, (width, 40)) as pilot:
        await pilot.press("5")
        await go_to(pilot, "shop")
        risky = [r for r in pilot.app.main.rows if r.item and only_copy(r.item) and not r.item.lock]
        middle = [line[26 : width - 44] for line in on_screen(pilot).splitlines()]
        assert sum("may be the only copy" in line for line in middle) == len(risky) == 2
        lines = [line for line in cards(pilot)["old-bot"] if line.strip()]
        assert len(lines) == {112: 2, 200: 1}.get(width, len(lines)) and "Make a bot" not in list_text(pilot)


async def test_a_mixed_list_says_what_each_thing_is(stocked):
    async with opened(stocked, (170, 40)) as pilot:
        for key in ("1", "7"):
            await pilot.press(key)
            text = list_text(pilot)
            assert "cloud  plugin" in text and "old-bot  project" in text and "a  skill" in text
        await pilot.press("2")
        text = list_text(pilot)
        assert "checker  agent" in text and "a  skill" not in text and "shared  in shop" in text
        await pilot.press("5")
        assert "old-bot  project" not in list_text(pilot)
        await pilot.press("slash", *"cloud")
        assert "cloud  plugin" in list_text(pilot)


async def test_the_cursor_does_not_colour_the_empty_line_below(stocked):
    async with opened(stocked, (100, 40)) as pilot:
        await pilot.press("2")
        await go_to(pilot, "a")
        strips = pilot.app.screen._compositor.render_strips()
        first = next(n for n, strip in enumerate(strips) if "❯ ○" in strip.text)
        lifted = [any(s.style.bgcolor.name == pilot.app.palette.lift for s in strips[first + n]) for n in range(3)]
        assert lifted == [True, True, False]
