import json

import pytest

from cc_attic.cli import main
from cc_attic.store import Store
from cc_attic.trash import Trash
from cc_attic.words import ago, day, size_text, span
from tests.fakehome import DAY, NOW, SECRET, snapshot, tree_state


@pytest.fixture
def run(capsys):
    def go(home, *args):
        assert main(["--home", str(home.root), "report", *args]) == 0
        return capsys.readouterr().out

    return go


def test_prompts_are_left_out_unless_asked(home, run):
    home.session(home.repo("w/a", files={"x": ""}), prompt="hidden words")
    home.session("/h/dead", prompt="hidden words too")
    home.job("j")
    assert "hidden" not in run(home) + run(home, "--json") and "do it" not in run(home) + run(home, "--json")
    assert "hidden words" in run(home, "--include-prompts") and "do it" in run(home, "--json", "--include-prompts")


def test_json_filters(full_home, run):
    rows = json.loads(run(full_home, "--json", "--type", "project"))
    assert {r["name"] for r in rows} == {"shop-basket", "workshop-bot"}
    rows = json.loads(run(full_home, "--json", "--suggested"))
    assert rows and all(r["suggested"] and r["reason"] for r in rows)


def test_json_keys(home, run):
    home.skill("x", "Does things", source="a/b")
    (row,) = json.loads(run(home, "--json"))
    assert row == {
        "id": "skill:user:x", "kind": "skill", "scope": "user", "name": "x", "path": str(home.claude / "skills/x"),
        "project": None, "source": "a/b", "size": row["size"], "last_used": None, "uses": 0,
        "signs": [{"what": "Started as a skill", "last": None}, {"what": "Its files opened by Claude", "last": None}],
        "suggested": True,
        "reason": "no use recorded", "lock": None, "labels": [], "cost": 3, "state": "", "what": "Does things",
    }  # fmt: skip
    assert row["size"] > 0


def test_no_secret_in_any_output(full_home, run):
    assert SECRET not in run(full_home, "--include-prompts") + run(full_home, "--json", "--include-prompts")


def test_text_is_grouped_and_ends_with_errors(full_home, run):
    full_home.write_file(full_home.claude / "plugins/installed_plugins.json", "{")
    out = run(full_home)
    assert out.index("Skills") < out.index("MCP servers") < out.index("Projects") < out.index("Couldn't read")
    assert "write-tests" in out and "~/Developer/shop-basket" in out


def test_report_changes_nothing(full_home, run):
    before = snapshot(full_home.root)
    run(full_home)
    assert snapshot(full_home.root) == before


def test_one_thing_is_one_item(home, run):
    home.skill("x", "Does things")
    assert run(home).startswith("1 item, ")
    home.skill("y", "Does things")
    assert run(home).startswith("2 items, ")


def test_empty_home(home, run):
    assert "Nothing found" in run(home) and json.loads(run(home, "--json")) == []


def test_unknown_type_is_refused(home, capsys):
    with pytest.raises(SystemExit) as stop:
        main(["report", "--type", "nonsense"])
    assert stop.value.code == 2


@pytest.mark.parametrize(
    "size, text",
    [(0, "0 KB"), (1, "1 KB"), (4096, "4 KB"), (999_999, "1 MB"), (120_400_000, "120 MB"), (1_130_000_000, "1.1 GB"),
     (None, "")],
)  # fmt: skip
def test_size_text(size, text):
    assert size_text(size) == text


def test_dates():
    assert ago(NOW, NOW) == "today" and ago(NOW - DAY, NOW) == "yesterday" and ago(NOW - 40 * DAY, NOW) == "40 days ago"
    assert ago(None, NOW) == "" and ago(NOW + DAY, NOW) == "today"
    assert day(NOW, NOW) == f"{NOW:%b} {NOW.day}" and day(NOW - 400 * DAY, NOW).endswith(str((NOW - 400 * DAY).year))


def test_every_line_says_what_it_belongs_to(home, run):
    app = home.repo("w/a")
    home.session(app)
    home.write_file(app / ".claude/agents/checker.md", "---\nname: checker\n---\n")
    home.job("nightly", days_old=5)
    home.link(".claude/skills/linked", home.write_file("shared/linked/SKILL.md").parent)
    out = run(home)
    assert "checker in ~/w/a" in out and "no use recorded" in out
    assert "shared through the repository" not in out  # it isn't in git
    assert any("nightly" in line and "changed" in line for line in out.splitlines())
    assert next(line for line in out.splitlines() if " linked " in line).split()[:2] == ["linked", "link"]


@pytest.mark.parametrize(
    "days, text",
    [(0, "today"), (1, "yesterday"), (13, "13 days"), (14, "2 weeks"), (62, "8 weeks"), (63, "2 months"),
     (300, "10 months"), (800, "2 years")],
)  # fmt: skip
def test_span(days, text):
    assert span(NOW - days * DAY, NOW) == text and span(None, NOW) == ""


def test_report_leaves_expired_trash_alone(home, run):
    trash = Trash(home.env, Store(home.env), lambda: NOW - 99 * DAY)
    trash.move("old", "cache", [home.write_file("w/old.md")], only_copy=False)
    before = tree_state(home.at(".cc-attic/trash"))
    run(home)
    assert tree_state(home.at(".cc-attic/trash")) == before and len(trash.entries()) == 1
