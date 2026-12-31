import pytest

from cc_attic.claude_cli import ClaudeCli
from cc_attic.inventory import fill, scan
from cc_attic.model import Kind
from cc_attic.store import Store
from tests.fakehome import DAY, NOW, snapshot


def look(home, **filled):
    store = Store(home.env)
    inv = scan(home.env, store, NOW)
    if filled.get("fill"):
        fill(inv, home.env, store, ClaudeCli(home.env), lambda item: None, lambda: False)
    return inv


def by_id(inv):
    return {i.id: i for i in inv.items}


def boom(*args, **kwargs):
    raise RuntimeError("changed format")


def test_unreadable_claude_json_suggests_nothing(home):
    home.skill("x", source="a/b")
    home.env.claude_json.write_text("{")
    inv = look(home)
    assert "couldn't read ~/.claude.json" in inv.errors
    assert inv.items and not any(i.suggested for i in inv.items)


@pytest.mark.parametrize("scanner", ["scan_skills", "scan_plugins", "scan_projects", "scan_mcp", "scan_data"])
def test_one_broken_scanner_does_not_stop_the_rest(full_home, monkeypatch, scanner):
    whole = len(look(full_home).items)
    monkeypatch.setattr(f"cc_attic.inventory.{scanner}", boom)
    inv = look(full_home)
    assert 0 < len(inv.items) < whole
    assert len(inv.errors) == 1 and inv.errors[0].startswith("couldn't read ")


def test_remembers_use_that_claude_code_has_forgotten(home):
    f = home.session("/w/a", calls=[("mcp__db__q", {}, "t")])
    home.claude_json(mcpServers={"db": {"command": "x"}})
    look(home)
    f.unlink()
    assert next(i for i in look(home).items if i.name == "db").use.last == NOW


@pytest.mark.parametrize("filled", [False, True])
def test_scan_changes_nothing_outside_the_attic(full_home, filled):
    before = snapshot(full_home.root)
    look(full_home, fill=filled)
    assert snapshot(full_home.root) == before


def test_suggested_first_then_the_largest(full_home):
    items = look(full_home, fill=True).items
    assert [i.suggested for i in items] == sorted((i.suggested for i in items), reverse=True)
    sizes = [i.size or 0 for i in items if i.suggested]
    assert sizes == sorted(sizes, reverse=True)


def test_every_id_is_unique(full_home):
    items = look(full_home).items
    ids = [i.id for item in items for i in (item, *item.children)]
    assert len(ids) == len(set(ids))


def test_marks_and_notes_are_applied(home):
    home.skill("x", source="a/b")
    store = Store(home.env)
    store.keep("skill:user:x", True)
    store.note("skill:user:x", "my best one")
    item = by_id(look(home))["skill:user:x"]
    assert item.kept and not item.suggested and item.what == item.note == "my best one"


def test_a_mark_follows_a_project_that_moved(home):
    old = home.repo("w/a", remote="me/a")
    home.session(old)
    item = by_id(look(home))[f"project:{old}"]
    Store(home.env).keep(item.id, True, item.extra["identity"])
    old.rename(home.at("w/b"))
    home.session(home.at("w/b"))
    assert by_id(look(home))[f"project:{home.at('w/b')}"].kept


def test_installs_in_missing_folders_are_one_group(home):
    app, gone = home.repo("w/a"), home.at("w/gone")
    home.plugin("p@m", [("local", app), ("local", gone)], installed=NOW)
    home.plugin("q@m", [("project", gone)], installed=NOW)
    home.plugin("r@m", [("local", "/somewhere/else")], installed=NOW)
    items = by_id(look(home))
    group = items["plugin:missing-folders"]
    assert group.suggested and [c.name for c in group.children] == ["p in ~/w/gone", "q in ~/w/gone"]
    assert [c.project for c in items["plugin:p@m"].children] == [app]
    assert "1 install in a missing folder" in items["plugin:p@m"].labels
    assert "plugin:q@m" not in items
    assert items["plugin:r@m"].children[0].lock == "its missing folder isn't inside your home folder"


def test_plugin_cost_changes_the_suggestion(home):
    home.session("/w", when=NOW - 40 * DAY)
    home.plugin("p@m", [("user", None)], hooks=True, tokens=2806, mcp=["s"], installed=NOW - 50 * DAY)
    assert by_id(look(home))["plugin:p@m"].reason == "no use in 40 days. Its hook also runs by itself"
    item = by_id(look(home, fill=True))["plugin:p@m"]
    assert item.reason == "no use in 40 days, 2,806 tokens in every session. Its hook also runs by itself"
    assert item.suggested and (item.cost, item.cost_note) == (2806, "+ MCP")


def test_a_skill_that_is_off_is_still_judged_by_its_use(home):
    home.age(home.skill("old"), 200)
    home.age(home.skill("used"), 200)
    home.settings(skillOverrides={"old": "off", "used": "off"})
    home.session("/w", calls=[("Skill", {"skill": "used"}, "t")], when=NOW)
    items = by_id(look(home))
    assert [(items[f"skill:user:{n}"].state, items[f"skill:user:{n}"].suggested) for n in ("old", "used")] == [
        ("off", True),
        ("off", False),
    ]


def test_a_plugin_that_is_off_costs_nothing(home):
    home.plugin("p@m", [("user", None)], tokens=2806)
    home.settings(enabledPlugins={"p@m": False})
    assert by_id(look(home, fill=True))["plugin:p@m"].cost == 0


def test_cost_of_a_local_plugin_is_asked_inside_its_project(home):
    app = home.repo("w/a")
    home.plugin("p@m", [("local", home.at("gone")), ("local", app)], tokens=500)
    assert by_id(look(home, fill=True))["plugin:p@m"].cost == 500


def test_a_pack_with_a_skill_in_use_is_not_suggested(home):
    home.pack("big", ["qa", "ship"])
    items = by_id(look(home))
    assert "2 skills" in items["skill:user:big"].labels
    home.session("/w", calls=[("Skill", {"skill": "qa"}, "t")], when=NOW)
    pack = by_id(look(home))["skill:user:big"]
    assert not pack.suggested and pack.reason == "1 of its 2 skills is in use"


def test_same_skill_in_a_plugin_is_labelled(home):
    home.skill("design-api")
    home.plugin("api@m", [("user", None)], skills=["design-api"])
    assert "also in the api plugin" in by_id(look(home))["skill:user:design-api"].labels


def test_same_text_under_another_name_is_labelled(home):
    for name in ("one", "two"):
        home.write_file(home.claude / f"skills/{name}/SKILL.md", "---\ndescription: same\n---\nsteps")
    assert "same text as two" in by_id(look(home))["skill:user:one"].labels


def test_labels_for_edited_and_mentioned_skills(home):
    home.skill("tdd", source="a/b", edited=True)
    home.skill("other", body="run /tdd")
    labels = by_id(look(home))["skill:user:tdd"].labels
    assert "edited after it was installed" in labels and "mentioned by other" in labels


def test_old_tool_output_makes_a_project_a_suggestion_unless_it_is_in_git(home):
    from tests.fakehome import set_mtime

    for name, tracked in (("w/a", False), ("w/b", True)):
        p = home.repo(name, files={"x": "1"})
        home.session(p)
        set_mtime(home.write_file(p / "graphify-out/g"), NOW - 100 * DAY)
        if tracked:
            home.commit_all(p)
    items = {i.name: i for i in look(home).items if i.kind is Kind.PROJECT}
    assert items["a"].suggested and "tool output" in items["a"].reason
    assert not items["b"].suggested


def test_sizes_are_filled_in(full_home):
    inv = look(full_home, fill=True)
    without = {i.kind for i in inv.items if i.size is None}
    assert without <= {Kind.MCP, Kind.MARKETPLACE, Kind.PLUGIN}


def test_filling_can_be_stopped(full_home):
    store, ready = Store(full_home.env), []
    inv = scan(full_home.env, store, NOW)
    fill(inv, full_home.env, store, ClaudeCli(full_home.env), ready.append, lambda: True)
    assert ready == []


def test_empty_home(home):
    inv = look(home, fill=True)
    assert inv.items == [] and inv.errors == []
