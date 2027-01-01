import pytest

from cc_attic.model import Kind, Scope
from cc_attic.scan.skills import folder_hash, front_matter, scan_skills
from cc_attic.usage import scan_usage
from tests.fakehome import NOW, ms


def scan(home, *projects):
    return scan_skills(home.env, scan_usage(home.env), projects)


def by_name(items):
    return {i.name: i for i in items}


def test_source_and_edited_from_lock_file(home):
    home.skill("same", source="someone/skills")
    home.skill("changed", source="someone/skills", edited=True)
    home.skill("mine")
    got = {i.name: (i.source, i.extra["edited"], i.extra["only_copy"]) for i in scan(home)}
    assert got == {
        "same": ("someone/skills", False, False),
        "changed": ("someone/skills", True, True),
        "mine": (None, False, True),
    }


def test_folder_hash_is_the_git_tree_hash(home):
    files = {"SKILL.md": "x", "bin/run": "y", "bin.txt": "z", "a/b/c": "1"}
    p = home.repo("w/s", files=files, executable=["bin/run"])
    (p / "empty").mkdir()
    (p / "link").symlink_to("SKILL.md")
    home.commit_all(p)
    (p / ".DS_Store").write_text("noise")
    assert folder_hash(p) == home.git(p, "rev-parse", "HEAD^{tree}")


def test_pack_that_links_into_one_large_folder(home):
    home.pack("big-pack", ["qa", "ship"])
    items = by_name(scan(home))
    assert items["qa"].source == "big-pack" and items["qa"].extra["pack"] == "big-pack" and items["qa"].extra["is_link"]
    assert items["big-pack"].extra["pack_members"] == ["qa", "ship"]
    assert not items["qa"].extra["only_copy"] and not items["big-pack"].extra["only_copy"]


def test_pack_with_own_changes_is_an_only_copy(home):
    folder = home.pack("big-pack", ["qa"])
    (folder / "qa/SKILL.md").write_text("mine")
    assert by_name(scan(home))["big-pack"].extra["only_copy"]


def test_skill_folder_that_is_a_link_elsewhere(home):
    target = home.write_file("shared/helper/SKILL.md", "---\nname: helper\ndescription: Helps\n---\n").parent
    home.link(".claude/skills/helper", target)
    item = by_name(scan(home))["helper"]
    assert item.extra["is_link"] and item.what == "Helps" and item.path == home.claude / "skills/helper"
    assert not item.extra["only_copy"]  # only the link would move


def test_broken_link_is_listed(home):
    home.link(".claude/skills/gone", home.at("nowhere"))
    item = by_name(scan(home))["gone"]
    assert "points to nothing" in item.labels


def test_same_name_in_two_scopes_shows_the_winner(home):
    app = home.repo("w/a")
    home.skill("tdd")
    home.skill("tdd", where=app)
    assert {i.scope: i.extra["wins"] for i in scan(home, app)} == {Scope.USER: True, Scope.PROJECT: False}


def test_project_agent_wins_over_the_users(home):
    app = home.repo("w/a")
    for folder in (home.claude, app / ".claude"):
        home.write_file(folder / "agents/helper.md", "---\nname: helper\ndescription: d\n---\n")
    assert {i.scope: i.extra["wins"] for i in scan(home, app)} == {Scope.USER: False, Scope.PROJECT: True}


def test_locks(home):
    app = home.repo("w/a")
    home.skill("shared", where=app, tracked=True)
    home.skill("private", where=app)
    home.synced_skill("from-account")
    home.managed_skill("company")
    got = {i.name: i.lock for i in scan(home, app)}
    assert got == {
        "private": None,
        "shared": "in git",
        "from-account": "remove it on claude.ai",
        "company": "set by your organisation",
    }


def test_project_skill_is_locked_when_git_cannot_answer(home):
    app = home.repo("w/a")
    home.skill("x", where=app)
    (app / ".git/HEAD").write_text("nonsense")
    assert by_name(scan(home, app))["x"].lock == "git could not be read"


def test_skill_partly_in_git_is_locked(home):
    app = home.repo("w/a")
    folder = home.skill("x", where=app, tracked=True)
    home.write_file(folder / "extra.md")
    assert by_name(scan(home, app))["x"].lock == "in git"


def test_project_skills_folder_that_links_elsewhere_is_locked(home):
    app = home.repo("w/a")
    home.write_file("shared/x/SKILL.md", "---\nname: x\n---\n")
    home.link("w/a/.claude/skills", home.at("shared"))
    assert by_name(scan(home, app))["x"].lock == "its folder is a link to somewhere else"


def test_copies_in_worktrees_are_left_out(home):
    app = home.repo("w/a")
    home.skill("x", where=app, tracked=True)
    tree = home.worktree(app, "w/a-wt")
    assert [i.project for i in scan(home, app, tree)] == [app]


def test_mentions_need_more_than_the_plain_word(home):
    home.skill("review")
    home.skill("a", body="please review this in src/review/x")
    home.skill("b", body="then run /review")
    home.skill("c", body="use `review` first")
    assert by_name(scan(home))["review"].extra["mentioned_by"] == ["b", "c"]


def test_cost_is_zero_when_only_the_user_can_start_it(home):
    home.skill("x", description="d" * 39)
    home.skill("y", description="d" * 39, front={"disable-model-invocation": True})
    assert {i.name: (i.cost, i.cost_note) for i in scan(home)} == {"x": (10, "~"), "y": (0, "")}


def test_hidden_folders_are_skipped(home):
    home.write_file(home.claude / "skills/.trash/old/SKILL.md", "x")
    home.write_file(home.claude / "skills/.system/x/SKILL.md", "x")
    assert scan(home) == []


def test_agents_and_commands(home):
    home.write_file(home.claude / "agents/team/checker.md", "---\nname: checker\ndescription: Checks\n---\n")
    home.write_file(home.claude / "commands/git/undo.md", "---\ndescription: Undo it\n---\n")
    home.session("/w/a", calls=[("Agent", {"subagent_type": "checker"}, "t")])
    home.claude_json(skillUsage={"git:undo": {"usageCount": 3, "lastUsedAt": ms(NOW)}})
    got = {(i.kind, i.name, i.what, i.use.count) for i in scan(home)}
    assert got == {(Kind.AGENT, "checker", "Checks", 1), (Kind.COMMAND, "git:undo", "Undo it", 3)}


def test_ids_are_stable_and_unique(home):
    app = home.repo("w/a")
    home.skill("x")
    home.skill("x", where=app)
    home.write_file(home.claude / "commands/x.md", "y")
    assert {i.id for i in scan(home, app)} == {"skill:user:x", f"skill:project:{app}:x", "command:user:x"}


@pytest.mark.parametrize(
    "text, expected",
    [
        ("---\nname: x\ndescription: Use when: a b\n---\n", "Use when: a b"),
        ("---\nname: x\ndescription: >\n  two\n  lines\n---\n", "two lines"),
        ('---\ndescription: "quoted: yes"\n---\n', "quoted: yes"),
        ("no front matter", None),
        ("---\n- a list\n---\n", None),
    ],
)
def test_front_matter(text, expected):
    got = front_matter(text).get("description")
    assert (got.strip() if got else got) == expected


# turned off in the settings


def off(home, name="x", **where):
    home.settings(**where, skillOverrides={name: "off"})


def states(home, *projects):
    items = scan_skills(home.env, scan_usage(home.env), projects)
    return {(i.name, i.scope): (i.state, i.cost) for i in items if i.kind is Kind.SKILL}


def test_a_skill_that_is_off_costs_nothing(home):
    home.skill("x", description="d" * 40)
    home.skill("y", description="d" * 39)
    off(home)
    assert states(home) == {("x", Scope.USER): ("off", 0), ("y", Scope.USER): ("", 10)}


@pytest.mark.parametrize("value, state, cost", [("user-invocable-only", "", 0), ("name-only", "", 1), ("on", "", 11)])
def test_other_states_of_a_skill_only_change_the_cost(home, value, state, cost):
    home.skill("x", description="d" * 43)
    home.settings(skillOverrides={"x": value})
    assert states(home) == {("x", Scope.USER): (state, cost)}


def test_the_settings_of_a_project_win_over_the_users(home):
    app = home.repo("w/app")
    home.skill("x", description="d", where=app)
    off(home)
    assert states(home, app)[("x", Scope.PROJECT)][0] == "off"
    home.settings(where=app, skillOverrides={"x": "on"})
    assert states(home, app)[("x", Scope.PROJECT)][0] == ""
    off(home, where=app, local=True)
    assert states(home, app)[("x", Scope.PROJECT)][0] == "off"


def test_what_a_project_turns_off_stays_on_elsewhere(home):
    app = home.repo("w/app")
    home.skill("x")
    off(home, where=app)
    assert states(home, app)[("x", Scope.USER)][0] == ""


def test_the_organisation_has_the_last_word(home):
    home.skill("x")
    off(home)
    home.write_file(home.env.managed_dir / "managed-settings.json", '{"skillOverrides": {"x": "on"}}')
    assert states(home)[("x", Scope.USER)][0] == ""


@pytest.mark.parametrize("odd", [["x"], "off", {"x": 1}, {"x": None}, {"x": "later"}])
def test_odd_settings_change_nothing(home, odd):
    home.skill("x", description="d" * 39)
    home.settings(skillOverrides=odd)
    assert states(home) == {("x", Scope.USER): ("", 10)}


def test_skills_from_claude_ai_are_counted_under_their_own_prefix(home):
    home.synced_skill("docs")
    home.synced_skill("plain")
    home.claude_json(
        skillUsage={
            "anthropic-skills:docs": {"usageCount": 6, "lastUsedAt": ms(NOW)},
            "plain": {"usageCount": 1, "lastUsedAt": ms(NOW)},
        }
    )
    assert {i.name: i.use.count for i in scan(home)} == {"docs": 6, "plain": 1}
