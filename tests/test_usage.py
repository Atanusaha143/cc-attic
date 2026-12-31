import os
from datetime import timedelta
from pathlib import Path

from cc_attic.model import Use
from cc_attic.usage import running, scan_usage, server_key
from tests.fakehome import DAY, NOW, ms, set_mtime


def test_counts_real_calls_once_across_copied_sessions(home):
    call = ("mcp__db__query", {}, "toolu_1")
    home.session("/w/a", calls=[call])
    home.session("/w/a", calls=[call])  # a forked chat repeats the call
    home.session("/w/a", prompt='the text "name":"mcp__db__query" is not a call')
    assert scan_usage(home.env).servers["db"].count == 1


def test_merges_recorded_skill_usage(home):
    home.claude_json(skillUsage={"tdd": {"usageCount": 5, "lastUsedAt": ms(NOW - timedelta(days=40))}})
    home.session("/w/a", calls=[("Skill", {"skill": "tdd"}, "t1")], when=NOW)
    assert scan_usage(home.env).skills["tdd"] == Use(5, NOW)


def test_agent_and_subagent_calls_count(home):
    sid = home.session("/w/a").stem
    home.session("/w/a", sid=f"{sid}/subagents/agent-1", calls=[("Agent", {"subagent_type": "Explore"}, "t2")])
    usage = scan_usage(home.env)
    assert usage.agents["Explore"].count == 1
    assert [s.id for s in usage.sessions] == [sid]


def test_records_start_at_the_oldest_file_not_the_oldest_message(home):
    f = home.session("/w/a", when=NOW - timedelta(days=170))
    set_mtime(f, NOW - timedelta(days=20))
    assert scan_usage(home.env).since == NOW - timedelta(days=20)


def test_no_sessions_means_no_records(home):
    usage = scan_usage(home.env)
    assert usage.since is None and usage.sessions == [] and usage.errors == []


def test_prompt_skips_injected_text(home):
    home.session("/w/a", prompt=["<system>x</system>", "build a chat app"])
    assert scan_usage(home.env).sessions[0].prompt == "build a chat app"


def test_session_facts(home):
    path = home.session("/w/a", creates=["/w/a/plan.md"], when=NOW - 3 * DAY)
    s = scan_usage(home.env).sessions[0]
    assert (s.path, s.cwd, s.last, s.created) == (path, Path("/w/a"), NOW - 3 * DAY, {Path("/w/a/plan.md")})


def test_files_written_by_a_subagent_belong_to_its_chat(home):
    sid = home.session("/w/a").stem
    home.session("/w/a", sid=f"{sid}/subagents/agent-1", creates=["/w/a/notes.md"])
    assert scan_usage(home.env).sessions[0].created == {Path("/w/a/notes.md")}


def test_broken_claude_json_is_reported_and_sessions_still_count(home):
    home.env.claude_json.write_text("{")
    home.session("/w/a", calls=[("Skill", {"skill": "tdd"}, "t1")])
    usage = scan_usage(home.env)
    assert usage.errors == ["couldn't read ~/.claude.json"] and usage.skills["tdd"].count == 1


def test_only_live_processes_are_running(home):
    home.running(pid=os.getpid(), sid="s1", cwd="/w/a")
    home.running(pid=999999, sid="s2", cwd="/w/b")
    assert [r[0] for r in running(home.env)] == ["s1"]


def test_background_workers_are_running_too(home):
    home.job("j1", live=True, cwd="/w/c")
    assert running(home.env) == [("s-j1", Path("/w/c"), "2.1.358")]


def test_server_key():
    assert server_key("claude.ai Google Drive") == "claude_ai_Google_Drive"
