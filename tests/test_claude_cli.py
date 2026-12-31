from dataclasses import replace

from cc_attic.claude_cli import ClaudeCli


def test_runs_in_the_given_folder_with_the_right_home(home):
    folder = home.repo("w/a")
    home.plugin("p@m", [("local", folder)], tokens=8877)
    cli = ClaudeCli(home.env)
    assert cli.plugin_cost("p@m", "1.0.0", folder) == 8877
    assert home.claude_calls()[-1]["cwd"] == str(folder)


def test_cost_is_asked_once_per_version(home):
    home.plugin("p@m", [("user", None)], tokens=848)
    for _ in range(2):
        assert ClaudeCli(home.env).plugin_cost("p@m", "1.0.0", None) == 848
    assert len(home.claude_calls()) == 1
    ClaudeCli(home.env).plugin_cost("p@m", "1.0.1", None)
    assert len(home.claude_calls()) == 2


def test_unknown_cost_is_none_and_asked_again(home):
    home.plugin("p@m", [("local", home.repo("w/a"))], tokens=5)
    assert ClaudeCli(home.env).plugin_cost("p@m", "1.0.0", None) is None
    ClaudeCli(home.env).plugin_cost("p@m", "1.0.0", None)
    assert len(home.claude_calls()) == 2


def test_failure_gives_the_message(home):
    home.stub_fails("no such plugin")
    result = ClaudeCli(home.env).run("plugin", "uninstall", "x")
    assert not result.ok and result.err == "no such plugin"


def test_without_the_command(home):
    cli = ClaudeCli(replace(home.env, claude_cmd=None))
    assert not cli.available and not cli.run("plugin", "list").ok and cli.plugin_list() == []


def test_stdin_is_passed(home):
    ClaudeCli(home.env).run("mcp", "add-json", "x", "-", "-s", "user", stdin='{"command": "y"}')
    assert home.claude_calls()[-1]["stdin"] == '{"command": "y"}'
