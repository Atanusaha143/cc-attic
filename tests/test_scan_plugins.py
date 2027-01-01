import json
import shutil
from dataclasses import replace

import pytest

from cc_attic.claude_cli import ClaudeCli
from cc_attic.model import Kind, Scope
from cc_attic.scan.plugins import is_on, scan_plugins
from cc_attic.usage import scan_usage
from tests.fakehome import NOW, ms


def scan(home, env=None):
    env = env or home.env
    return scan_plugins(env, scan_usage(env), ClaudeCli(env))


def only(items):
    items = list(items)
    assert len(items) == 1, items
    return items[0]


def test_one_row_per_plugin_with_every_install(home):
    a = home.repo("w/a")
    home.plugin("cloud@m", [("local", a), ("local", home.at("gone/b")), ("user", None)])
    row = only(scan(home))
    assert row.name == "cloud" and len(row.children) == 3 and row.id == "plugin:cloud@m"
    assert [c.extra["stale"] for c in row.children] == [False, True, False]
    assert [c.scope for c in row.children] == [Scope.LOCAL, Scope.LOCAL, Scope.USER]


def test_project_install_is_locked_but_user_and_local_are_not(home):
    a = home.repo("w/a")
    home.plugin("p@m", [("project", a), ("local", a), ("user", None)])
    assert [bool(c.lock) for c in only(scan(home)).children] == [True, False, False]


def test_a_plugin_with_only_locked_installs_is_locked(home):
    home.plugin("p@m", [("project", home.repo("w/a"))])
    row = only(scan(home))
    assert row.lock == "shared through the repository"
    assert row.children[0].extra["command"].endswith("claude plugin uninstall p@m --scope project")


def test_a_project_install_in_a_missing_folder_is_not_locked(home):
    home.plugin("p@m", [("project", home.at("gone/b"))])
    assert only(scan(home)).children[0].lock is None


def test_folder_on_an_unplugged_disk_is_not_stale(home):
    home.plugin("p@m", [("local", "/Volumes/Not Plugged In/app")])
    child = only(scan(home)).children[0]
    assert not child.extra["stale"] and child.lock == "its project folder can't be reached"


def test_on_off_follows_local_then_project_then_user(home):
    a = home.repo("w/a")
    home.plugin("p@m", [("user", None), ("project", a)])
    home.settings(enabledPlugins={"p@m": False})
    assert is_on(home.env, "p@m", None) is False
    assert is_on(home.env, "p@m", a) is True
    home.settings(where=a, local=True, enabledPlugins={"p@m": False})
    assert is_on(home.env, "p@m", a) is False


def test_state_of_each_install(home):
    a = home.repo("w/a")
    home.plugin("p@m", [("user", None), ("project", a)])
    home.settings(enabledPlugins={"p@m": False})
    row = only(scan(home))
    assert [c.state for c in row.children] == ["off", "on"] and row.state == "on"


def test_use_counts_skills_agents_and_servers_and_ignores_plugin_usage(home):
    home.plugin("p@m", [("user", None)], skills=["s"], agents=["helper"], mcp=["srv"])
    home.claude_json(
        pluginUsage={"p@m": {"usageCount": 8000}}, skillUsage={"p:s": {"usageCount": 2, "lastUsedAt": ms(NOW)}}
    )
    home.session("/w", calls=[("Agent", {"subagent_type": "p:helper"}, "a"), ("mcp__plugin_p_srv__go", {}, "b")])
    row = only(scan(home))
    assert row.use.count == 4 and row.use.last == NOW


def test_facts_from_the_plugin_folder(home):
    home.plugin("p@m", [("user", None)], hooks=True, mcp=["srv"], installed=NOW)
    row = only(scan(home))
    assert (
        row.extra["has_hooks"] and row.extra["has_mcp"] and row.added == NOW and row.source == "m" and row.what == "d"
    )


def test_also_installed_in_projects(home):
    a = home.repo("w/a")
    home.plugin("p@m", [("user", None), ("project", a), ("project", home.at("gone"))])
    assert "also installed in 1 project" in only(scan(home)).labels


def test_built_in_and_session_plugins_are_hidden_and_synced_are_locked(home):
    rows = [("x@builtin", "user"), ("y@inline", "session"), ("z@skills-dir", "user"), ("w@synced", "synced")]
    home.plugin_list_extra([{"id": i, "scope": s} for i, s in rows])
    assert [(i.name, i.scope, i.lock) for i in scan(home)] == [("w", Scope.CLAUDE_AI, "remove it on claude.ai")]


def test_marketplace_without_plugins(home):
    home.marketplace("empty", repo="a/b")
    home.marketplace("used", repo="c/d")
    home.marketplace("claude-plugins-official", repo="anthropics/claude-plugins-official")
    home.plugin("p@used", [("user", None)])
    item = only(i for i in scan(home) if i.kind is Kind.MARKETPLACE)
    assert item.name == "empty" and item.source == "a/b"


def test_without_the_command_everything_is_listed_and_locked(home):
    home.plugin("p@m", [("user", None)])
    home.marketplace("empty", repo="a/b")
    items = scan(home, replace(home.env, claude_cmd=None))
    assert len(items) == 2 and all(i.lock == "the claude command was not found" for i in items)
    assert items[0].children[0].lock == "the claude command was not found"


def test_two_plugins_with_one_name_say_that_they_share_a_count(home):
    home.plugin("p@m", [("user", None)])
    home.plugin_list_extra([{"id": "p@synced", "scope": "synced"}])
    assert all("uses are counted together with the other p" in i.labels for i in scan(home))


@pytest.mark.parametrize(
    "parts, leaves",
    [
        ({"skills": ["s"]}, "counter"),
        ({"skills": ["s"], "hooks": True}, "counter"),
        ({"skills": ["s"], "agents": ["a"]}, "chats"),
        ({"skills": ["s"], "mcp": ["m"]}, "chats"),
        ({"mcp": ["m"]}, "chats"),
        ({"hooks": True}, ""),
        ({}, ""),
    ],
)
def test_where_the_use_of_a_plugin_is_recorded(home, parts, leaves):
    home.plugin("p@m", [("user", None)], **parts)
    assert only(scan(home)).extra["leaves"] == leaves


def test_commands_are_counted_like_skills(home):
    folder = home.plugin("p@m", [("user", None)])
    home.write_file(folder / "commands/go.md", "do it")
    assert only(scan(home)).extra["leaves"] == "counter"


@pytest.mark.parametrize("key, leaves", [("skills", "counter"), ("commands", "counter"), ("agents", "chats")])
def test_parts_in_an_unusual_place_count_too(home, key, leaves):
    folder = home.plugin("p@m", [("user", None)])
    home.write_file(folder / ".claude-plugin/plugin.json", json.dumps({"name": "p", key: ["./elsewhere"]}))
    assert only(scan(home)).extra["leaves"] == leaves


def test_a_plugin_that_cannot_be_looked_into_is_not_called_silent(home):
    folder = home.plugin("p@m", [("user", None)])
    shutil.rmtree(folder)
    assert only(scan(home)).extra["leaves"] == "chats"


def test_servers_of_a_synced_plugin_are_known(home):
    folder = home.at("synced/w")
    home.write_file(folder / ".mcp.json", json.dumps({"mcpServers": {"browser": {"command": "x"}}}))
    home.plugin_list_extra([{"id": "w@synced", "scope": "synced", "installPath": str(folder)}])
    assert only(scan(home)).extra["servers"] == ["browser"]


@pytest.mark.parametrize("hooks", ["./elsewhere/hooks.json", ["./a.json"], {"Stop": []}])
def test_hooks_in_an_unusual_place_are_found(home, hooks):
    folder = home.plugin("p@m", [("user", None)], skills=["s"])
    home.write_file(folder / ".claude-plugin/plugin.json", json.dumps({"name": "p", "hooks": hooks}))
    assert only(scan(home)).extra["has_hooks"]


def test_a_synced_plugin_that_is_not_loaded_has_no_folder(home, monkeypatch):
    here = home.at("here")
    home.write_file(here / ".mcp.json", '{"mcpServers": {"mine": {"command": "x"}}}')
    monkeypatch.chdir(here)
    home.plugin("p@m", [("user", None)], skills=["s"])
    home.claude_json(skillUsage={"p:s": {"usageCount": 2, "lastUsedAt": ms(NOW)}})
    home.plugin_list_extra([{"id": "p@synced", "scope": "synced", "enabled": True, "installPath": ""}])
    own, synced = scan(home)
    assert (synced.path, synced.use, synced.extra["servers"]) == (None, None, [])
    assert synced.labels == ["not loaded, because your own p plugin is used instead"]
    assert own.labels == [] and own.use.count == 2


def test_a_synced_plugin_without_a_folder_or_an_own_copy_only_says_that_it_is_not_loaded(home):
    home.plugin_list_extra([{"id": "p@synced", "scope": "synced", "installPath": ""}])
    assert only(scan(home)).labels == ["not loaded"]
