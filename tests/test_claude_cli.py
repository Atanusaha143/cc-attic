import json
import time
from dataclasses import replace
from datetime import UTC, datetime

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


def test_a_command_that_takes_too_long_ends_with_all_it_started(home, tmp_path):
    script, sign = tmp_path / "slow", tmp_path / "sign"
    script.write_text(f"#!/bin/sh\n(sleep 1; touch {sign})\ntrue\n")
    script.chmod(0o755)
    started = time.monotonic()
    result = ClaudeCli(replace(home.env, claude_cmd=str(script))).run("mcp", "remove", "x", timeout=0.3)
    assert not result.ok and "did not answer" in result.err and time.monotonic() - started < 0.9
    time.sleep(1)
    assert not sign.exists()


def test_what_changes_something_is_noted_while_it_runs(home, tmp_path):
    script, seen = tmp_path / "claude", tmp_path / "seen"
    script.write_text(f"#!/bin/sh\nsleep 0.2\ncp {home.env.attic_dir}/running.json {seen}\n")
    script.chmod(0o755)
    cli = ClaudeCli(replace(home.env, claude_cmd=str(script)))
    assert cli.change("mcp", "remove", "x").ok and json.loads(seen.read_text())["pid"] > 0
    assert not (home.env.attic_dir / "running.json").exists() and not cli.still_running()


def test_a_number_that_no_process_can_have(home):
    home.write_file(".cc-attic/running.json", json.dumps({"at": datetime.now(UTC).isoformat(), "pid": 10**30}))
    assert not ClaudeCli(home.env).still_running()
