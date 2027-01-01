import json
import os

import pytest

from cc_attic.inventory import look_inside, scan
from cc_attic.model import Kind
from cc_attic.store import Store
from cc_attic.tui.details import about_item
from cc_attic.tui.look import PALETTES
from tests.fakehome import DAY, NOW
from tests.tui import plain


def look(home, **settings):
    store = Store(home.env)
    for key, value in settings.items():
        store.set(key, value)
    return scan(home.env, store, NOW)


def find(inv, name):
    found = [i for i in inv.items if i.name == name]
    assert len(found) == 1, [i.id for i in inv.items]
    return found[0]


def days(item):
    return None if not item.use or not item.use.last else round((NOW - item.use.last).total_seconds() / 86400)


def signs(item):
    return {s.what: None if s.last is None else round((NOW - s.last).total_seconds() / 86400) for s in item.signs}


@pytest.fixture
def old(home):
    """A skill that was last started as a skill 175 days ago, and an old project."""
    home.age(home.skill("graphify"), 200)
    home.terminal((90, "ls"))
    home.claude_json(skillUsage={"graphify": {"usageCount": 4, "lastUsedAt": (NOW - 175 * DAY).timestamp() * 1000}})
    return home


def bash(command, call="c1"):
    return ("Bash", {"command": command}, call)


# skills


def test_a_skill_whose_program_runs_is_in_use(old):
    old.program("graphify")
    old.session("/w", calls=[bash("cd /w && graphify query 'x'")], when=NOW - 2 * DAY)
    item = find(look(old), "graphify")
    assert not item.suggested
    assert days(item) == 2
    assert signs(item) == {
        "Started as a skill": 175,
        "Its files opened by Claude": None,
        "Its program, run by Claude": 2,
        "Its program, in your terminal": None,
    }


def test_the_number_of_uses_stands_with_the_sign_it_belongs_to(old):
    old.program("graphify")
    old.session("/w", calls=[bash("graphify query 'x'")])
    text = plain(about_item(find(look(old), "graphify"), old.env, PALETTES["lamp"], NOW, ""), 100)
    lines = [" ".join(line.split()) for line in text.splitlines()]
    assert "Last used today" in lines
    assert "5 months ago Started as a skill, 4 times" in lines
    assert "today Its program, run by Claude" in lines


def test_a_word_that_is_not_an_installed_program_does_not_count(old):
    old.session("/w", calls=[bash("graphify query 'x'")], when=NOW - 2 * DAY)
    old.terminal((1, "graphify update"))
    item = find(look(old), "graphify")
    assert item.suggested
    assert signs(item) == {"Started as a skill": 175, "Its files opened by Claude": None}


def test_everyday_commands_never_count_for_a_skill_with_that_name(home):
    home.age(home.skill("test"), 200)
    home.program("test")
    home.session("/w", calls=[bash("test -f x")])
    assert find(look(home), "test").suggested


def test_the_terminal_counts_unless_it_is_turned_off(old):
    old.program("graphify")
    old.terminal((5, "graphify update ."))
    item = find(look(old), "graphify")
    assert (item.suggested, days(item)) == (False, 5)
    old.at(".cc-attic/seen.json").unlink()
    item = find(look(old, terminal_history="no"), "graphify")
    assert (item.suggested, days(item)) == (True, 175)
    assert "Its program, in your terminal" not in signs(item)


def test_a_hook_counts_as_long_as_its_project_is_used(old):
    old.program("graphify")
    app = old.repo("w/app")
    old.session(app, when=NOW - 4 * DAY)
    hook = old.write_file(
        "w/app/.git/hooks/post-commit", "#!/bin/sh\nif command -v graphify; then graphify update .; fi\n"
    )
    hook.chmod(0o755)
    old.write_file("w/app/.git/hooks/pre-push.sample", "graphify")
    item = find(look(old), "graphify")
    assert not item.suggested
    assert [s.what for s in item.signs if "hook" in s.what] == ["A hook runs it, in app"]


def test_hooks_in_settings_count(old):
    old.program("graphify")
    app = old.repo("w/app")
    old.session(app)
    hooks = {"SessionStart": [{"hooks": [{"type": "command", "command": "[ -f x ] && graphify update ."}]}]}
    old.settings(where=app, hooks=hooks)
    assert not find(look(old), "graphify").suggested


def test_a_hook_that_uses_the_skills_own_script_counts(old):
    old.session("/w")
    command = 'bash "$HOME/.claude/skills/graphify/run.sh"'
    old.settings(hooks={"Stop": [{"hooks": [{"type": "command", "command": command}]}]})
    item = find(look(old), "graphify")
    assert not item.suggested
    assert "A hook runs it, in every project" in signs(item)


def test_typing_a_command_counts(home):
    home.age(home.skill("ship"), 200)
    home.typed("/ship now", "/w", days_old=27)
    item = find(look(home), "ship")
    assert (item.suggested, days(item)) == (False, 27)
    assert signs(item)["Typed as /ship"] == 27


def counted(home, **days_old):
    """What Claude Code's own counter knows, with the days since the last use."""
    rows = {n: {"usageCount": 1, "lastUsedAt": (NOW - d * DAY).timestamp() * 1000} for n, d in days_old.items()}
    home.claude_json(skillUsage=rows)


@pytest.mark.parametrize(
    "counter, seen",
    [
        ({"other": 150}, None),  # the counter was there, and it was something else with that name
        ({"other": 150, "ship": 27}, 27),
        ({"other": 20}, 27),  # typed before the counter is known to have started
        ({}, 27),
    ],
)
def test_a_typed_name_only_counts_when_the_skill_was_started(home, counter, seen):
    home.age(home.skill("ship"), 200)
    counted(home, **counter)
    home.typed("/ship now", "/w", days_old=27)
    item = find(look(home), "ship")
    assert (days(item), item.suggested) == (seen, seen is None)
    assert ("Typed as /ship" in signs(item)) == (seen is not None)


def test_a_hook_counts_when_its_program_cannot_be_found_from_here(old):
    old.session("/w")
    old.settings(hooks={"Stop": [{"hooks": [{"type": "command", "command": "graphify clear; b=$(git branch)"}]}]})
    item = find(look(old), "graphify")
    assert not item.suggested and signs(item)["A hook runs it, in every project"] == 0
    assert "Its program, run by Claude" not in signs(item)


def test_an_everyday_word_in_a_hook_does_not_count(home):
    home.age(home.skill("review"), 200)
    home.session("/w")
    home.settings(hooks={"Stop": [{"hooks": [{"type": "command", "command": "review all"}]}]})
    assert find(look(home), "review").suggested


@pytest.mark.parametrize(
    "command, used",
    [
        ("ls -d ~/.claude/skills/one", False),
        ("ls ~/.claude/skills/one/", False),
        ("cd ~/.claude/skills/one && python run.py", True),
        ("cd ~/.claude && ls && cd skills/one && python run.py", True),
        ("ls ~/.claude/skills/one/notes.txt", True),
        ("S=~/.claude/skills/one; python $S/run.py", True),
    ],
)
def test_naming_the_folder_of_a_skill_is_not_using_it(home, command, used):
    home.age(home.skill("one"), 200)
    home.session("/w", calls=[bash(command)], when=NOW - DAY)
    assert find(look(home), "one").suggested is not used


def remembered(home, **marks):
    home.write_file(home.env.attic_dir / "seen.json", json.dumps({f"skill:user:{n}": m for n, m in marks.items()}))


def test_a_date_from_older_rules_is_only_kept_where_no_record_reaches(home):
    for name in ("wrong", "gone"):
        home.age(home.skill(name), 300)
    home.session("/w", when=NOW - 50 * DAY)
    ago = {n: (NOW - n * DAY).timestamp() for n in (10, 80)}
    remembered(home, wrong={"used": ago[10]}, gone={"used": ago[80]})
    inv = look(home)
    wrong, gone = find(inv, "wrong"), find(inv, "gone")
    assert (wrong.use, wrong.suggested) == (None, True)  # the chats of that day are there, and show nothing
    assert (days(gone), gone.suggested) == (80, False)
    assert signs(gone)["Seen earlier by cc-attic"] == 80


def test_a_date_found_by_the_rules_of_today_is_kept(home):
    home.age(home.skill("one"), 300)
    home.session("/w", when=NOW - 50 * DAY)
    chat = home.session("/w", calls=[("Skill", {"skill": "one"}, "s1")], when=NOW - 5 * DAY)
    assert days(find(look(home), "one")) == 5
    chat.unlink()
    assert days(find(look(home), "one")) == 5


def test_reading_a_skill_counts_but_looking_through_all_of_them_does_not(home):
    for name in ("one", "two", "three", "four", "five"):
        home.age(home.skill(name), 200)

    def read(name):
        return ("Read", {"file_path": str(home.claude / "skills" / name / "SKILL.md")}, f"r-{name}")

    home.session("/w", calls=[read("one")], when=NOW - DAY)
    home.session("/x", calls=[read(n) for n in ("two", "three", "four", "five")], when=NOW)
    inv = look(home)
    assert [n for n in ("one", "two", "three", "four", "five") if find(inv, n).suggested] == [
        "two",
        "three",
        "four",
        "five",
    ]


@pytest.mark.parametrize(
    "command",
    [
        "sed -n 1,20p ~/.claude/skills/one/notes.txt",
        "node $HOME/.claude/skills/one/run.js x",
        "cd ~ && uv run .claude/skills/one/scripts/check.py",
    ],
)
def test_using_a_skills_files_in_a_command_counts(home, command):
    home.age(home.skill("one"), 200)
    home.session("/w", calls=[bash(command)], when=NOW - 2 * DAY)
    item = find(look(home), "one")
    assert (item.suggested, days(item)) == (False, 2)
    assert signs(item)["Its files opened by Claude"] == 2


def test_opening_a_member_where_the_pack_keeps_it_counts_for_both(home):
    home.age(home.pack("big-pack", ["qa", "ship"]), 200)
    home.session("/w", calls=[bash("cat ~/.claude/skills/big-pack/qa/SKILL.md")], when=NOW - 3 * DAY)
    inv = look(home)
    qa, ship, pack = (find(inv, n) for n in ("qa", "ship", "big-pack"))
    assert (signs(qa)["Its files opened by Claude"], qa.suggested) == (3, False)
    assert ship.use is None
    assert (signs(pack)["Its skill qa used"], days(pack), pack.suggested) == (3, 3, False)


def test_a_second_name_for_the_pack_itself_is_not_used_with_every_member(home):
    folder = home.pack("big-pack", ["qa"])
    home.link(str(home.claude / "skills/_big-pack-command/SKILL.md"), folder / "SKILL.md")
    home.age(folder, 200)
    home.session("/w", calls=[bash("cat ~/.claude/skills/big-pack/notes.txt")], when=NOW - 3 * DAY)
    inv = look(home)
    assert find(inv, "_big-pack-command").use is None and days(find(inv, "big-pack")) == 3
    home.session("/x", calls=[bash("cat ~/.claude/skills/_big-pack-command/SKILL.md")], when=NOW - DAY)
    assert days(find(look(home), "_big-pack-command")) == 1


def test_a_pack_is_as_old_as_its_newest_member(home):
    home.age(home.pack("big-pack", ["qa", "ship", "plan"]), 300)
    ago = {name: (NOW - n * DAY).timestamp() * 1000 for name, n in (("qa", 200), ("ship", 150))}
    home.claude_json(skillUsage={name: {"usageCount": 2, "lastUsedAt": at} for name, at in ago.items()})
    pack = find(look(home), "big-pack")
    assert (days(pack), pack.use.count) == (150, 4)
    assert (pack.suggested, pack.reason) == (True, "last used 150 days ago")
    assert signs(pack) == {"Started as a skill": None, "Its files opened by Claude": None, "Its skill ship used": 150}


def test_the_number_of_uses_is_never_shown_where_no_use_was_seen(home):
    home.age(home.pack("big-pack", ["qa"]), 300)
    at = (NOW - 5 * DAY).timestamp() * 1000
    home.claude_json(skillUsage={"qa": {"usageCount": 21, "lastUsedAt": at}})
    inv = look(home)
    pack, qa = (plain(about_item(find(inv, n), home.env, PALETTES["lamp"], NOW, "")) for n in ("big-pack", "qa"))
    assert "21 times" not in pack and "Its skill qa used" in pack
    assert "Started as a skill, 21 times" in qa


def test_a_pack_without_any_use_says_so(home):
    home.age(home.pack("big-pack", ["qa", "ship"]), 300)
    pack = find(look(home), "big-pack")
    assert (pack.use, pack.reason) == (None, "no use recorded for any of its 2 skills")


def test_a_pack_and_its_members_are_one_when_a_chat_looks_around(home):
    home.pack("big-pack", ["a1", "a2", "a3", "a4"])
    home.age(home.claude / "skills", 200)
    home.session("/w", calls=[bash(f"cat ~/.claude/skills/{n}/SKILL.md", n) for n in ("a1", "a2", "a3", "a4")])
    assert find(look(home), "a1").suggested  # four skills: only looking through them
    a1, pack = "~/.claude/skills/a1/SKILL.md", "~/.claude/skills/big-pack"
    home.session("/x", calls=[bash(f"cat {a1} {pack}/a1/SKILL.md {pack}/SKILL.md")])
    assert not find(look(home), "a1").suggested  # one skill, by two names, and its pack


def test_a_pack_counts_a_member_whose_program_runs(home):
    home.age(home.pack("big-pack", ["browse"]), 200)
    home.program("browse")
    home.session("/w", calls=[bash("browse goto x")])
    assert not find(look(home), "big-pack").suggested


# projects


@pytest.fixture
def shop(home):
    path = home.repo("w/shop", date=NOW - 300 * DAY)
    home.age(path, 300)
    home.session(path, when=NOW - 300 * DAY)
    home.terminal((90, "ls"))
    return home


def test_an_old_project_is_suggested(shop):
    item = find(look(shop), "shop")
    assert item.suggested
    assert signs(item) == {
        "Newest file": 300, "Last commit": 300, "Last chat": 300,
        "Opened by Claude, from any chat": None, "In your terminal": None,
    }  # fmt: skip


@pytest.mark.parametrize(
    "call",
    [
        ("Read", "{shop}/src/a.py"),
        ("Grep", "{shop}/src"),
        ("Bash", "sed -n 1,9p {shop}/main.txt"),
        ("Bash", "cd {shop} && ls"),
    ],
)
def test_work_from_another_projects_chat_counts(shop, call):
    tool, text = call[0], call[1].format(shop=shop.at("w/shop"))
    given = {"Read": {"file_path": text}, "Grep": {"path": text, "pattern": "x"}, "Bash": {"command": text}}[tool]
    shop.session("/elsewhere", calls=[(tool, given, "c1")], when=NOW - 6 * DAY)
    item = find(look(shop), "shop")
    assert (item.suggested, days(item)) == (False, 6)


def test_a_project_with_a_name_that_starts_the_same_does_not_count(shop):
    shop.session("/elsewhere", calls=[("Read", {"file_path": f"{shop.at('w/shop')}-two/a.py"}, "c1")])
    assert find(look(shop), "shop").suggested


@pytest.mark.parametrize("command", ["cd ~/w/shop", "cd shop", "cd w/shop", "code ~/w/shop/main.txt"])
def test_going_there_in_the_terminal_counts(shop, command):
    shop.terminal((8, command))
    item = find(look(shop), "shop")
    assert (item.suggested, days(item)) == (False, 8)


def test_prompts_are_remembered_longer_than_chats(shop):
    shop.typed("fix the basket", shop.at("w/shop"), days_old=50)
    assert days(find(look(shop), "shop")) == 50


def many(home, count):
    for n in range(count):
        home.session(home.repo(f"w/other{n}"))
    return [f"cat {home.at(f'w/other{n}')}/main.txt" for n in range(count)]


@pytest.mark.parametrize("others, counts", [(7, True), (8, False)])
def test_a_chat_that_looks_through_many_projects_does_not_count(shop, others, counts):
    look_around = [*many(shop, others), f"cat {shop.at('w/shop')}/main.txt"]
    shop.session("/elsewhere", calls=[bash(c, f"c{n}") for n, c in enumerate(look_around)], when=NOW - 6 * DAY)
    assert days(find(look(shop), "shop")) == (6 if counts else 300)


def test_looking_around_with_subagents_is_one_chat(shop):
    commands = [*many(shop, 8), f"cat {shop.at('w/shop')}/main.txt"]
    shop.session("/elsewhere", "main", calls=[bash(commands[0])])
    for n, command in enumerate(commands):
        shop.session("/elsewhere", f"main/subagents/agent-{n}", calls=[bash(command, f"s{n}")])
    assert days(find(look(shop), "shop")) == 300


def test_a_folder_name_that_other_projects_have_too_does_not_count(shop):
    other = shop.repo("w/other", files={"shop/x.txt": "x"})
    shop.session(other)
    shop.terminal((8, "cd shop"))
    assert days(find(look(shop), "shop")) == 300


def test_only_the_innermost_project_is_used(home):
    outer = home.repo("w/outer", date=NOW - 300 * DAY)
    inner = home.repo("w/outer/inner", date=NOW - 300 * DAY)
    for path in (outer, inner):
        home.session(path, when=NOW - 300 * DAY)
    home.age(outer, 300)
    home.session("/elsewhere", calls=[("Read", {"file_path": str(inner / "main.txt")}, "c1")])
    inv = look(home)
    assert (days(find(inv, "inner")), days(find(inv, "outer"))) == (0, 300)


def test_a_projects_use_is_remembered_when_the_records_are_gone(shop):
    chat = shop.session("/elsewhere", calls=[bash(f"cat {shop.at('w/shop')}/main.txt")], when=NOW - 40 * DAY)
    assert days(find(look(shop), "shop")) == 40
    chat.unlink()
    item = find(look(shop), "shop")
    assert (days(item), signs(item)["Seen earlier by cc-attic"]) == (40, 40)


def test_a_date_in_the_future_is_not_remembered(shop):
    path = shop.at("w/shop/main.txt")
    os.utime(path, ((NOW + 900 * DAY).timestamp(),) * 2)
    look(shop)
    shop.age(shop.at("w/shop"), 300)
    assert days(find(look(shop), "shop")) == 300


# documents


def parts(home, name="shop"):
    store = Store(home.env)
    inv = scan(home.env, store, NOW)
    project = find(inv, name)
    return {i.name: i for g in look_inside(inv, home.env, project, store) for i in g.items}


@pytest.fixture
def docs(shop):
    app = shop.at("w/shop")
    shop.write(app, "specs/old.md", "specs/read.md", "specs/mine.md", "specs/README.md")
    shop.age(app, 120)
    shop.write(app, "specs/new.md")
    os.utime(app / "specs/new.md", ((NOW - 5 * DAY).timestamp(),) * 2)
    shop.session("/other", calls=[("Read", {"file_path": str(app / "specs/read.md")}, "c1")], when=NOW - 9 * DAY)
    shop.terminal((12, "cat ~/w/shop/specs/mine.md"))
    return shop


def test_documents_without_any_sign_of_use_are_suggested(docs):
    found = parts(docs)
    assert {n for n, i in found.items() if i.suggested} == {"old.md"}
    assert found["old.md"].reason == "not changed for 120 days, and not opened by Claude in the 300 days on record"
    assert signs(found["old.md"]) == {"Changed": 120, "Opened by Claude": None, "In your terminal": None}
    assert (days(found["read.md"]), days(found["mine.md"])) == (9, 12)


def test_opened_long_ago(docs):
    path = docs.at("w/shop/specs/old.md")
    docs.session("/other", calls=[("Read", {"file_path": str(path)}, "c2")], when=NOW - 100 * DAY)
    assert parts(docs)["old.md"].reason == "not changed or opened for 100 days"


def test_a_file_named_in_a_prompt_counts(docs):
    path = docs.at("w/shop/specs/old.md")
    docs.session("/other", attached=[path], when=NOW - 2 * DAY)
    assert days(parts(docs)["old.md"]) == 2


def test_a_document_opened_while_looking_around_does_not_count(docs):
    commands = [*many(docs, 8), f"cat {docs.at('w/shop')}/specs/old.md"]
    docs.session("/elsewhere", calls=[bash(c, f"c{n}") for n, c in enumerate(commands)])
    assert parts(docs)["old.md"].suggested


def test_documents_in_git_and_kept_ones_are_not_suggested(docs):
    docs.commit_all(docs.at("w/shop"))
    docs.age(docs.at("w/shop"), 120)
    assert not any(i.suggested for i in parts(docs).values())


def test_nothing_in_a_kept_project_is_suggested(docs):
    Store(docs.env).keep(f"project:{docs.at('w/shop')}", True)
    assert not any(i.suggested for i in parts(docs).values())


def test_nothing_is_suggested_when_records_could_not_be_read(docs):
    docs.at(".claude.json").write_text("{broken")
    assert not any(i.suggested for i in parts(docs).values())


def test_old_tool_output_is_suggested_inside_too(docs):
    app = docs.at("w/shop")
    docs.write(app, "graphify-out/graph.json")
    docs.age(app / "graphify-out", 100)
    assert parts(docs)["graphify-out"].suggested


# privacy


def test_nothing_from_the_terminal_history_is_stored(old):
    old.program("graphify")
    old.terminal((5, "graphify update --token=hunter2 ~/secret-place/file.md"), (4, "my-password-by-mistake"))
    look(old)
    kept = "".join(p.read_text() for p in old.at(".cc-attic").rglob("*") if p.is_file())
    assert json.loads(old.at(".cc-attic/seen.json").read_text())["skill:user:graphify"]["used"]
    assert not any(word in kept for word in ("hunter2", "secret-place", "my-password"))


def test_every_item_of_a_kind_that_can_be_used_shows_its_signs(full_home):
    for item in look(full_home).items:
        if item.kind in (Kind.SKILL, Kind.AGENT, Kind.COMMAND, Kind.PROJECT, Kind.MCP, Kind.PLUGIN):
            assert item.signs or item.extra.get("missing_folders"), item.id
            assert not item.use or item.use.last == max((s.last for s in item.signs if s.last), default=None), item.id
