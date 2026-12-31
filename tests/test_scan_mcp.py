import json

from cc_attic.claude_cli import ClaudeCli
from cc_attic.model import Kind, Scope
from cc_attic.scan.mcp import scan_mcp
from cc_attic.scan.plugins import scan_plugins
from cc_attic.usage import scan_usage
from tests.fakehome import SECRET


def scan(home, *projects):
    usage = scan_usage(home.env)
    return scan_mcp(home.env, usage, scan_plugins(home.env, usage, ClaudeCli(home.env)), projects)


def by_name(items):
    return {i.name: i for i in items}


def test_scopes_and_locks(home):
    a = home.repo("w/a")
    home.claude_json(
        mcpServers={"db": {"command": "x"}},
        projects={str(a): {"mcpServers": {"pg": {"command": "y"}}}},
        claudeAiMcpEverConnected=["claude.ai Slack"],
    )
    (a / ".mcp.json").write_text('{"mcpServers": {"nats": {"command": "z"}}}')
    home.write_file(home.env.managed_dir / "managed-mcp.json", '{"mcpServers": {"corp": {"command": "z"}}}')
    assert {(i.name, i.scope, i.lock) for i in scan(home, a)} == {
        ("corp", Scope.ENTERPRISE, "set by your organisation"),
        ("db", Scope.USER, None),
        ("pg", Scope.LOCAL, None),
        ("nats", Scope.PROJECT, "shared through the repository"),
        ("Slack", Scope.CLAUDE_AI, "remove it on claude.ai"),
    }


def test_secrets_are_not_in_any_field(home):
    server = {"command": "x", "args": [SECRET], "env": {"K": SECRET}, "headers": {"A": SECRET}}
    home.claude_json(mcpServers={"db": server, "web": {"url": f"https://h/{SECRET}?k={SECRET}"}})
    assert len(scan(home)) == 2 and SECRET not in repr(scan(home))


def test_connector_use_is_matched_by_its_cleaned_name(home):
    home.claude_json(claudeAiMcpEverConnected=["claude.ai Google Drive"])
    home.session("/w/a", calls=[("mcp__claude_ai_Google_Drive__search", {}, "t")])
    assert by_name(scan(home))["Google Drive"].use.count == 1


def test_same_server_twice_is_labelled(home):
    a = home.repo("w/a")
    cfg = {"command": "npx", "args": ["pw"]}
    home.claude_json(mcpServers={"playwright": cfg}, projects={str(a): {"mcpServers": {"browser": cfg}}})
    got = by_name(scan(home, a))
    assert got["browser"].labels == ["same server as playwright"]
    assert got["playwright"].labels == ["same server as browser"]


def test_same_address_with_another_key_is_the_same_server(home):
    a = home.repo("w/a")
    home.claude_json(
        mcpServers={"one": {"url": "https://h/mcp?key=1"}},
        projects={str(a): {"mcpServers": {"two": {"url": "https://h/mcp?key=2"}}}},
    )
    assert by_name(scan(home, a))["one"].labels == ["same server as two"]


def test_same_name_in_a_plugin_and_a_connector_is_labelled(home):
    home.claude_json(mcpServers={"docs": {"command": "x"}}, claudeAiMcpEverConnected=["claude.ai Docs"])
    home.plugin("docs-lookup@m", [("user", None)], mcp=["docs"])
    labels = {(i.scope, *i.labels) for i in scan(home)}
    assert (Scope.USER, "also in the docs-lookup plugin", "also a claude.ai connector") in labels


def test_two_entries_with_one_name_share_a_count(home):
    a = home.repo("w/a")
    home.claude_json(
        mcpServers={"relic": {"command": "x"}}, projects={str(a): {"mcpServers": {"relic": {"command": "y"}}}}
    )
    assert all("uses are counted together with the other relic" in i.labels for i in scan(home, a))


def test_local_server_of_a_missing_project_is_locked(home):
    gone = home.at("gone")
    home.claude_json(projects={str(gone): {"mcpServers": {"pg": {"command": "y"}}}})
    assert by_name(scan(home))["pg"].lock == "its project folder is missing"


def test_never_asks_claude_to_contact_servers(home):
    home.claude_json(mcpServers={"db": {"command": "x"}})
    scan(home)
    assert not [c for c in home.claude_calls() if c["args"][0] == "mcp"]


def test_odd_shapes_are_skipped(home):
    a = home.repo("w/a")
    home.claude_json(mcpServers={"ok": {"command": "x"}, "odd": "text"}, projects={str(a): None})
    (a / ".mcp.json").write_text(json.dumps(["x"]))
    assert set(by_name(scan(home, a))) == {"ok", "odd"}


def with_plugins(home, *projects):
    """The labels of everything with a server, by name and scope."""
    cli = ClaudeCli(home.env)
    usage = scan_usage(home.env)
    plugins = scan_plugins(home.env, usage, cli)
    items = [*plugins, *scan_mcp(home.env, usage, plugins, projects)]
    return {(i.kind, i.name): i.labels for i in items}


def test_a_plugin_with_the_tools_of_a_connector_says_so_on_both_sides(home):
    home.claude_json(claudeAiMcpEverConnected=["claude.ai Context7"])
    home.plugin("context7@m", [("user", None)], mcp=["context7"])
    assert with_plugins(home) == {
        (Kind.PLUGIN, "context7"): ["same tools as the claude.ai connector Context7"],
        (Kind.MCP, "Context7"): ["also in the context7 plugin"],
    }


def test_a_plugin_with_the_tools_of_a_server_says_so_on_both_sides(home):
    home.claude_json(mcpServers={"browser": {"command": "x"}})
    home.plugin("web@m", [("user", None)], mcp=["browser"])
    assert with_plugins(home) == {
        (Kind.PLUGIN, "web"): ["same tools as the server browser"],
        (Kind.MCP, "browser"): ["also in the web plugin"],
    }


def test_two_plugins_with_the_same_server_say_so(home):
    home.plugin("one@m", [("user", None)], mcp=["browser"])
    home.plugin("two@m", [("user", None)], mcp=["browser"])
    assert with_plugins(home) == {
        (Kind.PLUGIN, "one"): ["same tools as the two plugin"],
        (Kind.PLUGIN, "two"): ["same tools as the one plugin"],
    }


def test_a_server_in_several_projects_is_named_once(home):
    a, b = home.repo("w/a"), home.repo("w/b")
    for project in (a, b):
        (project / ".mcp.json").write_text('{"mcpServers": {"browser": {"command": "x"}}}')
    home.plugin("web@m", [("user", None)], mcp=["browser"])
    assert with_plugins(home, a, b)[Kind.PLUGIN, "web"] == ["same tools as the server browser"]
