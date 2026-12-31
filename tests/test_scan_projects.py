import json
import os
from pathlib import Path

import pytest

from cc_attic.gitinfo import repo
from cc_attic.scan.projects import Missing, encode, last_used, missing_state, runs_from, scan_projects
from cc_attic.store import DEFAULTS
from cc_attic.usage import scan_usage
from tests.fakehome import DAY, NOW, set_mtime


def scan(home, **settings):
    return scan_projects(home.env, scan_usage(home.env), {**DEFAULTS, **settings})


def names(items):
    return {i.name for i in items}


def only(items):
    items = list(items)
    assert len(items) == 1, items
    return items[0]


def state(home, path):
    usage = scan_usage(home.env)
    return missing_state(Path(path), home.env, usage, scan_projects(home.env, usage, DEFAULTS))


def test_folder_without_a_link_never_appears(home):
    home.session(home.repo("w/linked"))
    home.repo("w/other")
    assert names(scan(home)) == {"linked"}


@pytest.mark.parametrize("name", ["my-app", "my app", "my.app", "my_app", "a-b/c", "ünï"])
def test_live_projects_with_awkward_names_are_never_missing(home, name):
    p = home.repo(f"w/{name}")
    home.session(p)
    assert only(scan(home)).path == p


def test_each_kind_of_link(home):
    home.write(home.repo("w/files"), "CLAUDE.md")
    home.data_folder(encode(home.repo("w/data")))
    home.session("/x", creates=[home.repo("w/wrote") / "plan.md"])
    server = home.repo("w/runs") / "server.py"
    home.claude_json(
        mcpServers={"own": {"command": "python", "args": [str(server)]}},
        projects={str(home.repo("w/opened")): {}, str(home.at("w/not-there")): {}},
    )
    got = {i.name: i.extra["links"] for i in scan(home)}
    assert got == {"files": {"files"}, "data": {"data"}, "wrote": {"wrote"}, "runs": {"runs"}, "opened": {"opened"}}


def test_data_folder_is_matched_forwards_only(home):
    a, b = home.repo("w/a-b"), home.repo("w/a.b")
    home.data_folder(encode(a), memory=["x.md"])
    assert {i.path for i in scan(home)} == {a, b}  # ambiguous, so both count and neither is "gone"


def test_never_listed(home):
    for p in ("", "Library/App/work", ".hidden/x"):
        home.at(p).mkdir(parents=True, exist_ok=True)
        home.session(home.at(p))
    home.session("/private/tmp")
    home.session("/usr")
    home.session(home.root.parent)
    assert scan(home) == []


def test_a_folder_inside_a_repository_counts_as_the_repository(home):
    p = home.repo("w/a", files={"src/x.py": ""})
    home.session(p / "src")
    assert only(scan(home)).path == p


def test_claudes_own_worktrees_count_as_their_project(home):
    p = home.repo("w/a")
    home.session(home.worktree(p, "w/a/.claude/worktrees/x"))
    assert only(scan(home)).path == p


def test_a_repository_inside_another_folder_keeps_its_own_row(home):
    outer, inner = home.at("w"), home.repo("w/inner")
    home.session(outer)
    home.session(inner)
    got = {i.path: i.extra["inside"] for i in scan(home)}
    assert got == {outer: [inner], inner: []}
    assert {i.path: i.extra["holds_projects"] for i in scan(home)} == {outer: True, inner: False}


def test_a_plain_folder_inside_a_project_is_shown_under_it(home):
    p = home.at("w/plain")
    (p / "sub").mkdir(parents=True)
    home.session(p)
    home.session(p / "sub")
    item = only(scan(home))
    assert item.extra["inside"] == [p / "sub"] and not item.extra["holds_projects"]


def test_extra_places(home):
    home.write(home.repo("deep/er/still/app"), "CLAUDE.md")
    assert scan(home) == []
    assert names(scan(home, extra_places=[str(home.at("deep/er/still"))])) == {"app"}


def test_moved_gone_and_cant_tell(home):
    new = home.repo("w/new/app", remote="me/app")
    home.session(new, when=NOW)
    home.session("/h/old/app", when=NOW - 50 * DAY)
    home.session("/h/dead")
    home.session("/h/odd")
    home.claude_json(githubRepoPaths={"me/app": ["/h/old/app", str(new)], "me/dead": ["/h/dead"]})
    assert state(home, "/h/old/app") == (Missing.MOVED, new)
    assert state(home, "/h/dead") == (Missing.GONE, None)
    assert state(home, "/h/odd") == (Missing.CANT_TELL, None)


def test_a_deleted_extra_clone_is_gone(home):
    app = home.repo("w/app", remote="me/app")
    home.session(app, when=NOW - 90 * DAY)
    home.session("/h/second", when=NOW - 50 * DAY)
    home.claude_json(githubRepoPaths={"me/app": ["/h/second", str(app)]})
    assert state(home, "/h/second") == (Missing.GONE, None)


def test_renamed_parent_folder_looks_moved(home):
    new = home.repo("new-parent/app")
    home.session(new, when=NOW)
    home.session(home.at("old-parent/app"), when=NOW - 50 * DAY)
    assert state(home, home.at("old-parent/app")) == (Missing.MOVED, new)
    assert "moved" in only(scan(home)).extra["links"]


def test_unplugged_disk_is_cant_tell(home):
    home.claude_json(githubRepoPaths={"me/x": ["/Volumes/Gone/x"]})
    assert state(home, "/Volumes/Gone/x")[0] is Missing.CANT_TELL


def test_copies_are_labelled_but_worktrees_are_not_copies(home):
    a = home.repo("w/a", remote="me/a")
    b = home.clone(a, "w/b")
    wt = home.worktree(a, "w/a-wt")
    for p in (a, b, wt):
        home.session(p)
    items = {i.path: i for i in scan(home)}
    assert items[a].extra["copies"] == [b] and items[b].extra["copies"] == [a] and items[wt].extra["copies"] == []
    assert "worktree of a" in items[wt].labels and "2 copies" in items[a].labels


def test_last_used_is_the_latest_of_commit_chat_and_file(home):
    p = home.repo("w/a", date=NOW - 90 * DAY)
    for f in (p / "main.txt", home.write_file("w/a/node_modules/x.js"), home.write_file("w/a/graphify-out/g")):
        set_mtime(f, NOW if f.name != "main.txt" else NOW - 30 * DAY)
    assert last_used(p, repo(p), []) == NOW - 30 * DAY


def test_runs_from_knows_what_depends_on_a_folder(home):
    app = home.at("w/app")
    home.write(app, "server.js", "hook.sh", "skill/SKILL.md")
    home.link(".claude/skills/dev", app / "skill")
    home.claude_json(mcpServers={"x": {"command": "node", "args": ["~/w/app/server.js"]}})
    home.settings(hooks={"Stop": [{"hooks": [{"type": "command", "command": f"bash {app}/hook.sh"}]}]})
    market = {"m": {"source": {"source": "directory", "path": str(app)}}}
    home._merge(home.claude / "plugins/known_marketplaces.json", market)
    assert set(runs_from(home.env, app)) == {
        "an MCP server runs from here",
        "a plugin marketplace runs from here",
        "a skill is linked from here",
        "a hook or status line runs from here",
    }
    assert runs_from(home.env, home.at("w/ap")) == []


def test_same_folder_written_two_ways_is_one_project(home):
    p = home.repo("w/app")
    home.link("shortcut", p)
    home.session(p)
    home.session(home.at("shortcut"))
    assert len(scan(home)) == 1


def test_unreadable_folder_does_not_stop_the_scan(home):
    home.session(home.repo("w/ok"))
    closed = home.at("w/closed")
    closed.mkdir()
    os.chmod(closed, 0)
    try:
        assert names(scan(home)) == {"ok"}
    finally:
        os.chmod(closed, 0o700)


def test_tool_output_is_found_while_looking_for_the_newest_file(home):
    p, inner = home.repo("w/a"), home.repo("w/a/inner")
    home.session(p)
    set_mtime(home.write_file(p / "sub/graphify-out/deep/x"), NOW - 100 * DAY)
    home.write_file(inner / "graphify-out/y")
    home.write_file(p / "node_modules/graphify-out/z")
    assert only(i for i in scan(home) if i.path == p).extra["output"] == [(p / "sub/graphify-out", NOW - 100 * DAY)]


# what depends on a folder, however it's written


@pytest.fixture
def app(home):
    home.link("dev", home.at("Developer"))
    return home.repo("Developer/My App", files={"server.py": "x"})


@pytest.mark.parametrize("path", ["dev/My App/server.py", "dev/My App/gone.py", "Developer/My App"])
@pytest.mark.parametrize(
    "text",
    [
        "{}", "python {} --port 1", "FILE={};run", "'{}'", "sqlite:///{}", "file://{}", "-I{}", "/{}",
        "${{TOOL:-{}}}", "[[ -d {}]]", "{}?mode=ro", "{}#part",
    ],
)  # fmt: skip
def test_a_folder_reached_another_way_is_recognised(home, app, path, text):
    home.claude_json(mcpServers={"own": {"command": text.format(home.root / path)}})
    assert runs_from(home.env, app) == ["an MCP server runs from here"]


def test_a_folder_written_in_other_case_is_recognised_where_the_disk_ignores_case(home, app):
    other = str(app).replace("Developer/My App", "developer/my app")
    if not os.path.exists(other):
        pytest.skip("this disk tells upper and lower case apart")
    home.claude_json(mcpServers={"own": {"command": f"{other}/server.py"}})
    assert runs_from(home.env, app) == ["an MCP server runs from here"]


def test_a_folder_that_only_starts_the_same_is_not_recognised(home, app):
    home.write_file("Developer/My App two/x")
    home.claude_json(mcpServers={"own": {"command": f"{app} two/x"}})
    assert runs_from(home.env, app) == []


@pytest.mark.parametrize("file", [".mcp.json", ".claude/settings.json", ".claude/settings.local.json"])
def test_what_another_project_runs_from_here(home, app, file):
    other = home.repo("Developer/other")
    home.claude_json(projects={str(other): {}, str(app): {}})
    part = {"command": f"{app}/server.py"}
    setup = {"mcpServers": {"x": part}} if file == ".mcp.json" else {"hooks": {"Stop": [part]}}
    home.write_file(other / file, json.dumps(setup))
    assert len(runs_from(home.env, app)) == 1
    home.write_file(app / file, json.dumps(setup))
    (other / file).unlink()
    assert runs_from(home.env, app) == []  # its own setup goes along with it


@pytest.mark.parametrize(
    "link", ["settings.json", "CLAUDE.md", "keybindings.json", "hooks", "hooks/check.sh", "projects/-x/memory"]
)
def test_what_claude_code_itself_links_to(home, app, link):
    home.link(f".claude/{link}", home.write_file(app / "claude/file", "{}"))
    assert runs_from(home.env, app) == ["Claude Code's own files are linked from here"]


def test_claude_json_that_is_a_link(home, app):
    home.link(".claude.json", home.write_file(app / "claude.json", "{}"))
    assert runs_from(home.env, app) == ["Claude Code's own files are linked from here"]


@pytest.mark.parametrize("start", ['"$HOME"', "'$HOME'", '"${HOME}"', "$HOME", "~"])
def test_the_home_folder_in_quotes(home, app, start):
    home.settings(hooks={"Stop": [{"hooks": [{"type": "command", "command": start + "/Developer/My\\ App/x.sh"}]}]})
    assert runs_from(home.env, app) == ["a hook or status line runs from here"]


def test_an_address_with_escaped_spaces(home, app):
    home.claude_json(mcpServers={"own": {"command": "node", "args": [(app / "server.py").as_uri()]}})
    assert runs_from(home.env, app) == ["an MCP server runs from here"]


@pytest.mark.parametrize("key", ["apiKeyHelper", "otelHeadersHelper", "env"])
def test_every_setting_that_names_a_file(home, app, key):
    home.settings(**{key: {"X": f"{app}/server.py"} if key == "env" else f"{app}/server.py"})
    assert runs_from(home.env, app) == ["a setting names something in here"]


@pytest.mark.parametrize("key", ["permissions", "sandbox", "autoMode"])
def test_what_is_only_allowed_does_not_depend_on_it(home, app, key):
    home.settings(**{key: {"allow": [f"Read({app}/**)", str(app)]}})
    assert runs_from(home.env, app) == []


@pytest.mark.parametrize(
    ("link", "why"),
    [
        ("commands/a/b/c.md", "a command is linked from here"),
        ("skills/x/refs/deep/y.md", "a skill is linked from here"),
        ("agents/a/b/c.md", "an agent is linked from here"),
        ("hooks/a/b/c.sh", "Claude Code's own files are linked from here"),
        ("projects/-x/memory/a.md", "Claude Code's own files are linked from here"),
    ],
)
def test_links_at_any_depth(home, app, link, why):
    home.link(f".claude/{link}", home.write_file(app / "claude/file", "{}"))
    assert runs_from(home.env, app) == [why]


@pytest.mark.parametrize("link", [".claude/skills/x", ".claude/commands/a/b.md", "CLAUDE.md", ".mcp.json"])
def test_what_another_project_links_to(home, app, link):
    other = home.repo("Developer/other")
    home.claude_json(projects={str(other): {}, str(app): {}})
    home.link(f"Developer/other/{link}", home.write_file(app / "shared/file", "{}"))
    assert runs_from(home.env, app) == ["another project's setup is linked from here"]
    (other / link).unlink()
    home.link(f"Developer/My App/{link}", app / "shared/file")
    assert runs_from(home.env, app) == []  # its own links go along with it


@pytest.mark.parametrize("start", ['"$CLAUDE_PROJECT_DIR"', "${CLAUDE_PROJECT_DIR}", "$CLAUDE_PROJECT_DIR"])
def test_a_hook_that_starts_from_another_project(home, app, start):
    other = home.repo("Developer/other")
    home.claude_json(projects={str(other): {}, str(app): {}})
    command = start + "/../My\\ App/server.py"
    home.settings(other, hooks={"Stop": [{"hooks": [{"type": "command", "command": command}]}]})
    assert runs_from(home.env, app) == ["a hook or status line runs from here"]


def test_files_that_a_claude_md_reads(home, app):
    reads = ["a CLAUDE.md file reads something in here"]
    memory = home.write_file(".claude/CLAUDE.md", f"My work is in {app}. Mail me@example.com\n")
    assert runs_from(home.env, app) == []  # naming a folder isn't reading from it
    memory.write_text("Always follow @~/Developer/My\\ App/server.py\n")
    assert runs_from(home.env, app) == reads
    memory.write_text("@more/rules.md\n")
    home.write_file(".claude/more/rules.md", f"@{str(app).replace(' ', chr(92) + ' ')}/server.py @../CLAUDE.md\n")
    assert runs_from(home.env, app) == reads
    memory.unlink()
    other = home.repo("Developer/other")
    home.claude_json(projects={str(other): {}})
    home.write_file(other / "CLAUDE.md", "- @../My\\ App/server.py\n")
    assert runs_from(home.env, app) == reads


@pytest.mark.parametrize("server", [True, False])
def test_a_program_that_is_only_named(home, app, monkeypatch, server):
    (app / "server.py").chmod(0o755)
    home.link("bin/my-server", app / "server.py")
    monkeypatch.setenv("PATH", f"{home.at('bin')}:{os.environ['PATH']}")
    if server:
        home.claude_json(mcpServers={"own": {"command": "my-server"}})
    else:
        home.settings(hooks={"Stop": [{"hooks": [{"type": "command", "command": "cd /tmp && my-server --fast"}]}]})
    assert runs_from(home.env, app) == [
        "an MCP server runs from here" if server else "a hook or status line runs from here"
    ]


def test_a_standard_folder_in_another_spelling_is_never_listed(home):
    home.write_file("Documents/CLAUDE.md")
    if not home.at("documents").exists():
        pytest.skip("this disk tells upper and lower case apart")
    assert names(scan(home, extra_places=[str(home.at("documents"))])) == set()


# worktrees are only explained: git is never changed from here


def test_a_worktree_is_locked_and_says_how_to_remove_it(home):
    main = home.repo("w/a")
    home.session(home.worktree(main, "w/side")), home.session(home.worktree(main, "w/my side")), home.session(main)
    items = {i.name: i for i in scan(home)}
    assert items["side"].lock == items["my side"].lock == "this is a git worktree"
    assert items["side"].extra["command"] == "git -C ~/w/a worktree remove ~/w/side"
    assert items["my side"].extra["command"] == f"git -C ~/w/a worktree remove '{home.at('w/my side')}'"
    assert items["a"].lock == "other git worktrees depend on it" and "command" not in items["a"].extra


def test_a_worktree_with_a_relative_link(home):
    main = home.repo("w/a")
    side = home.worktree(main, "w/side")
    home.session(side)
    (side / ".git").write_text("gitdir: ../a/.git/worktrees/side\n")
    (item,) = [i for i in scan(home) if i.path == side]
    assert item.extra["command"] == "git -C ~/w/a worktree remove ~/w/side" and "worktree of a" in item.labels
