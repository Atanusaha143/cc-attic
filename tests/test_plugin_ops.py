import dataclasses
import json
import os
import subprocess
import threading
from datetime import UTC, datetime

import pytest

from cc_attic import trash as trash_module
from cc_attic.claude_cli import ClaudeCli
from cc_attic.files import Unreadable
from cc_attic.inventory import scan
from cc_attic.model import Kind
from cc_attic.plugin_ops import PluginOps, borrowed_folder
from cc_attic.removal import move_all
from cc_attic.scan.plugins import is_on
from cc_attic.store import Store
from cc_attic.trash import UNFINISHED, Refused, Trash, Unsure
from tests.fakehome import NOW, SECRET, snapshot
from tests.test_trash import Crash


class Desk:
    def __init__(self, home):
        self.home, self.env, self.store = home, home.env, Store(home.env)
        self.cli = ClaudeCli(home.env)
        self.trash = Trash(home.env, self.store, lambda: NOW)
        self.ops = PluginOps(home.env, self.cli, self.trash, self.store)

    def scan(self):
        self.inv = scan(self.env, self.store, NOW)
        return self.inv.items

    def install(self, name, scope="user", project=None):
        """One install of a plugin, as the list shows it."""
        rows = [c for i in self.scan() if i.kind is Kind.PLUGIN for c in i.children]
        return next(
            c
            for c in rows
            if c.extra["plugin_id"].startswith(f"{name}@")
            and c.scope == scope
            and (not project or c.project == project)
        )

    def item(self, kind, name):
        return next(i for i in self.scan() if i.kind is kind and i.name == name)

    def installs(self, plugin_id="p@m"):
        data = json.loads((self.home.claude / "plugins/installed_plugins.json").read_text())
        return [(r["scope"], r.get("projectPath")) for r in data["plugins"].get(plugin_id, [])]

    def servers(self, project=None):
        data = json.loads((self.home.root / ".claude.json").read_text())
        return (data["projects"][str(project)] if project else data).get("mcpServers", {})

    def calls(self):
        """What was asked of `claude`, without the questions the scan asks."""
        return [c for c in self.home.claude_calls() if c["args"][1] not in ("list", "details")]


@pytest.fixture
def desk(home):
    return Desk(home)


@pytest.fixture
def app(home):
    return home.repo("w/app", remote="me/app", files={"main.py": "x", ".gitignore": ".claude/settings.local.json\n"})


# plugins


def test_local_uninstall_runs_in_its_project_and_keeps_data(home, desk, app):
    home.plugin("p@m", [("local", app)])
    home.write_file(".claude/plugins/data/p-m/state.json", "saved")
    entry = desk.ops.remove(desk.install("p", "local"))
    (call,) = desk.calls()
    assert call["cwd"] == str(app)
    assert call["args"] == ["plugin", "uninstall", "p@m", "--scope", "local", "--keep-data"]
    assert [i.src for i in entry.items] == [home.claude / "plugins/data/p-m"]
    assert not (home.claude / "plugins/data/p-m").exists() and desk.installs() == []
    assert desk.trash.entries()[0].state == "done" and not entry.only_copy
    assert entry.title == "p in app"


def test_data_stays_while_another_install_uses_it(home, desk, app):
    home.plugin("p@m", [("user", None), ("local", app)])
    home.write_file(".claude/plugins/data/p-m/state.json", "saved")
    entry = desk.ops.remove(desk.install("p"))
    assert entry.items == [] and (home.claude / "plugins/data/p-m/state.json").exists()
    assert desk.installs() == [("local", str(app))]


@pytest.mark.parametrize("scope", ["user", "local"])
def test_restore_reinstalls_in_the_same_scope(home, desk, app, scope):
    project = app if scope == "local" else None
    home.plugin("p@m", [(scope, project)])
    home.write_file(".claude/plugins/data/p-m/state.json", "saved")
    entry = desk.ops.remove(desk.install("p", scope))
    said = desk.ops.restore(entry)
    assert desk.installs() == [(scope, str(app) if project else None)]
    assert desk.calls()[-1]["args"] == ["plugin", "install", "p@m", "--scope", scope]
    assert (home.claude / "plugins/data/p-m/state.json").read_text() == "saved"
    assert "9.9.9" in said and "1.0.0" in said and desk.trash.entries() == []


def test_a_plugin_that_was_off_comes_back_off(home, desk):
    home.plugin("p@m", [("user", None)], enabled=False)
    entry = desk.ops.remove(desk.install("p"))
    said = desk.ops.restore(entry)
    assert is_on(home.env, "p@m", None) is False and "off" in said


def test_failed_uninstall_leaves_no_entry(home, desk):
    home.plugin("p@m", [("user", None)])
    home.write_file(".claude/plugins/data/p-m/state.json", "saved")
    item = desk.install("p")
    home.stub_fails("Something is wrong")
    with pytest.raises(Refused, match="Something is wrong"):
        desk.ops.remove(item)
    assert desk.trash.entries() == [] and (home.claude / "plugins/data/p-m/state.json").exists()
    assert desk.installs() == [("user", None)]


def test_success_is_checked_in_the_files(home, desk):
    home.plugin("p@m", [("user", None)])
    item = desk.install("p")
    home.stub_pretends()
    with pytest.raises(Refused, match="still there"):
        desk.ops.remove(item)
    assert desk.trash.entries() == []


def test_when_the_files_cannot_be_read_afterwards_the_record_stays(home, desk, monkeypatch):
    home.plugin("p@m", [("user", None)])
    item, run = desk.install("p"), desk.cli.run

    def breaks(*args, **kwargs):
        result = run(*args, **kwargs)
        (home.claude / "plugins/installed_plugins.json").write_text("{half")
        return result

    monkeypatch.setattr(desk.cli, "run", breaks)
    with pytest.raises(Refused, match="can't tell"):
        desk.ops.remove(item)
    assert [e.state for e in desk.trash.entries()] == ["moving"]


def test_only_own_installs_can_be_removed(home, desk, app):
    home.plugin("p@m", [("project", app)])
    item = desk.install("p", "project")
    item.lock = None
    with pytest.raises(Refused):
        desk.ops.remove(item)
    assert desk.calls() == []


def test_an_install_that_is_gone_already(home, desk):
    home.plugin("p@m", [("user", None)])
    item = desk.install("p")
    desk.ops.remove(item)
    with pytest.raises(Refused, match="no longer installed"):
        desk.ops.remove(item)


def test_restore_when_it_already_exists_does_nothing(home, desk):
    home.plugin("p@m", [("user", None)])
    entry = desk.ops.remove(desk.install("p"))
    home.plugin("p@m", [("user", None)])
    before = len(desk.calls())
    assert "already" in desk.ops.restore(entry)
    assert len(desk.calls()) == before and len(desk.trash.entries()) == 1


def test_failed_restore_keeps_the_entry(home, desk):
    home.plugin("p@m", [("user", None)])
    home.write_file(".claude/plugins/data/p-m/state.json", "saved")
    entry = desk.ops.remove(desk.install("p"))
    home.stub_fails("Marketplace not found")
    with pytest.raises(Refused, match="Marketplace not found"):
        desk.ops.restore(entry)
    (left,) = desk.trash.entries()
    assert left.state == "done" and len(left.items) == 1


def test_a_plugin_comes_back_when_the_mac_deleted_its_data(home, desk):
    home.plugin("p@m", [("user", None)])
    home.write_file(".claude/plugins/data/p-m/state.json", "saved")
    entry = desk.ops.remove(desk.install("p"))
    (data,) = home.binned().values()
    data.rename(home.at("deleted-by-the-mac"))
    said = desk.ops.restore(entry)
    assert "Its saved data was no longer in the Mac Trash" in said
    assert desk.installs() == [("user", None)] and desk.trash.entries() == []


def test_an_interrupted_removal_says_when_the_data_is_gone(home, desk):
    home.plugin("p@m", [("user", None)])
    home.write_file(".claude/plugins/data/p-m/state.json", "saved")
    item = desk.install("p")
    with pytest.MonkeyPatch.context() as patch:
        crash_during(patch, desk, "before")
        with pytest.raises(Crash):
            desk.ops.remove(item)
    (data,) = home.binned().values()
    data.rename(home.at("deleted-by-the-mac"))
    (said,) = Desk(home).ops.recover()
    assert "p stays" in said and "Its saved data was no longer in the Mac Trash" in said


def test_restore_needs_the_project_folder(home, desk, app):
    home.plugin("p@m", [("local", app)])
    entry = desk.ops.remove(desk.install("p", "local"))
    app.rename(home.at("w/away"))
    with pytest.raises(Refused, match="project folder"):
        desk.ops.restore(entry)
    assert len(desk.trash.entries()) == 1


# turning plugins off and on


def test_turning_off_a_shared_plugin_leaves_shared_settings_alone(home, desk, app):
    home.plugin("p@m", [("project", app)])
    before = (app / ".claude/settings.json").read_bytes()
    said = desk.ops.turn(desk.install("p", "project"), on=False)
    assert (app / ".claude/settings.json").read_bytes() == before and is_on(home.env, "p@m", app) is False
    assert desk.calls()[-1] == {
        "args": ["plugin", "disable", "p@m", "--scope", "local"], "cwd": str(app), "stdin": "",
    }  # fmt: skip
    assert "new sessions" in said and "only for you" in said


def test_turning_off_and_on_for_the_user(home, desk):
    home.plugin("p@m", [("user", None)])
    desk.ops.turn(desk.install("p"), on=False)
    assert is_on(home.env, "p@m", None) is False
    desk.ops.turn(desk.install("p"), on=True)
    assert is_on(home.env, "p@m", None) is True and desk.trash.entries() == []


def test_turning_off_warns_when_git_would_show_the_file(home, desk, app):
    home.plugin("p@m", [("project", app)])
    item = desk.install("p", "project")
    assert desk.ops.before_turning(item, on=False) == []
    (app / ".gitignore").write_text("")
    (warning,) = desk.ops.before_turning(item, on=False)
    assert ".claude/settings.local.json" in warning


def test_turning_off_for_the_user_names_projects_where_it_stays_on(home, desk, app):
    home.plugin("p@m", [("user", None), ("project", app)])
    item = desk.install("p")
    (warning,) = desk.ops.before_turning(item, on=False)
    assert "stays on in app" in warning
    assert "stays on in app" in desk.ops.turn(item, on=False)
    assert desk.ops.before_turning(item, on=True) == []


def test_turning_is_checked_in_the_files(home, desk):
    home.plugin("p@m", [("user", None)])
    item = desk.install("p")
    home.stub_pretends()
    with pytest.raises(Refused):
        desk.ops.turn(item, on=False)


def test_a_plugin_set_by_the_organisation_cannot_be_turned(home, desk):
    home.plugin("p@m", [("managed", None)])
    with pytest.raises(Refused, match="organisation"):
        desk.ops.turn(desk.install("p", "enterprise"), on=False)
    assert desk.calls() == []


# installs in missing folders


@pytest.mark.parametrize("scope", ["local", "project"])
def test_stale_install_is_cleaned_and_no_folder_is_left(home, desk, scope):
    gone = home.at("gone/deep/app")
    home.plugin("p@m", [(scope, gone)])
    item = desk.install("p", scope)
    (outcome,) = desk.ops.clean_stale([item])
    assert outcome.error is None and outcome.entry is None
    assert desk.calls()[-1]["cwd"] == str(gone) and desk.installs() == []
    assert not home.at("gone").exists() and desk.trash.entries() == []
    assert json.loads(home.at(".cc-attic/log.jsonl").read_text().splitlines()[-1])["action"] == "clean"


def test_stale_installs_go_through_the_same_door_as_everything_else(home, desk):
    home.plugin("p@m", [("user", None), ("local", home.at("gone/a")), ("project", home.at("gone/b"))])
    items = [desk.install("p", "local"), desk.install("p", "project")]
    done = move_all(items, desk.inv, desk.env, desk.store, desk.trash, desk.ops)
    assert [o.error for o in done] == [None, None] and desk.installs() == [("user", None)]


def test_a_stale_install_marked_to_keep_stays(home, desk):
    home.plugin("p@m", [("local", home.at("gone/a"))])
    item = desk.install("p", "local")
    desk.store.keep(item.id, True)
    (outcome,) = move_all([item], desk.inv, desk.env, desk.store, desk.trash, desk.ops)
    assert outcome.error == "you marked it to keep" and len(desk.installs()) == 1


def test_an_install_of_a_plugin_marked_to_keep_stays(home, desk):
    home.plugin("p@m", [("user", None)])
    item = desk.install("p")
    desk.store.keep("plugin:p@m", True)
    (outcome,) = move_all([item], desk.inv, desk.env, desk.store, desk.trash, desk.ops)
    assert outcome.error == "you marked it to keep" and len(desk.installs()) == 1


def test_borrowed_folder_keeps_anything_that_appeared_in_it(home):
    path = home.at("gone/deep/app")
    with borrowed_folder(path, home.env):
        home.write_file("gone/deep/new.txt")
    assert home.at("gone/deep/new.txt").exists() and not path.exists()


def test_borrowed_folder_leaves_what_was_there(home):
    home.at("there").mkdir()
    with borrowed_folder(home.at("there/a/b"), home.env) as path:
        assert path.is_dir()
    assert home.at("there").is_dir() and not home.at("there/a").exists()


def test_borrowed_folder_is_taken_away_after_an_error(home):
    with pytest.raises(ZeroDivisionError), borrowed_folder(home.at("gone/a"), home.env):
        raise ZeroDivisionError
    assert not home.at("gone").exists()


def test_stale_install_outside_home_or_on_a_missing_disk_is_refused(home, desk, monkeypatch):
    home.plugin("p@m", [("local", "/Volumes/not-plugged-in/app"), ("local", home.root.parent / "outside/app")])
    for item in [c for i in desk.scan() if i.kind is Kind.PLUGIN for c in i.children]:
        item.lock = None
        (outcome,) = desk.ops.clean_stale([item])
        assert outcome.error and outcome.entry is None
    assert desk.calls() == [] and len(desk.installs()) == 2
    assert not (home.root.parent / "outside").exists()


def test_a_folder_that_is_there_again_is_refused(home, desk):
    home.plugin("p@m", [("local", home.at("gone/app"))])
    item = desk.install("p", "local")
    home.at("gone/app").mkdir(parents=True)
    (outcome,) = desk.ops.clean_stale([item])
    assert outcome.error == "its project folder is there again" and desk.calls() == []


def test_a_link_in_the_missing_path_is_refused(home, desk):
    home.plugin("p@m", [("local", home.at("door/app"))])
    item = desk.install("p", "local")
    outside = home.root.parent / "outside"
    outside.mkdir()
    home.link("door", outside)
    (outcome,) = desk.ops.clean_stale([item])
    assert outcome.error and list(outside.iterdir()) == [] and desk.calls() == []


# marketplaces


def test_marketplace_round_trip(home, desk):
    home.marketplace("empty", "someone/empty")
    entry = desk.ops.remove(desk.item(Kind.MARKETPLACE, "empty"))
    known = home.claude / "plugins/known_marketplaces.json"
    assert json.loads(known.read_text()) == {} and entry.title == "empty"
    desk.ops.restore(entry)
    assert desk.calls()[-1]["args"] == ["plugin", "marketplace", "add", "someone/empty"]
    assert "empty" in json.loads(known.read_text()) and desk.trash.entries() == []


def test_marketplace_that_gained_a_plugin_is_refused(home, desk):
    home.marketplace("empty", "someone/empty")
    item = desk.item(Kind.MARKETPLACE, "empty")
    home.plugin("p@empty", [("user", None)])
    with pytest.raises(Refused, match="p is installed from it"):
        desk.ops.remove(item)
    assert desk.calls() == [] and desk.trash.entries() == []


def test_marketplace_is_refused_when_the_installs_cannot_be_read(home, desk):
    home.marketplace("empty", "someone/empty")
    item = desk.item(Kind.MARKETPLACE, "empty")
    home.write_file(".claude/plugins/installed_plugins.json", "{half")
    with pytest.raises(Refused):
        desk.ops.remove(item)
    assert desk.calls() == []


@pytest.mark.parametrize(
    "source, added",
    [
        ({"source": "github", "repo": "a/m"}, "a/m"),
        ({"source": "github", "repo": "a/m", "ref": "v2"}, "a/m@v2"),
        ({"source": "git", "url": "https://x.test/a/m.git", "ref": "v2"}, "https://x.test/a/m.git#v2"),
        ({"source": "directory", "path": "/w/m"}, "/w/m"),
    ],
)
def test_where_a_marketplace_is_added_from_again(home, desk, source, added):
    home.write_file(".claude/plugins/known_marketplaces.json", json.dumps({"m": {"source": source}}))
    entry = desk.ops.remove(desk.item(Kind.MARKETPLACE, "m"))
    home.stub_pretends()
    with pytest.raises(Refused):
        desk.ops.restore(entry)
    assert desk.calls()[-1]["args"][-1] == added


# MCP servers

CONFIG = {"command": "npx", "args": ["--key", SECRET], "env": {"TOKEN": SECRET}}


@pytest.mark.parametrize("scope", ["user", "local"])
def test_mcp_restore_sends_secrets_through_stdin_only(home, desk, app, scope):
    project = app if scope == "local" else None
    home.claude_json(
        **({"projects": {str(app): {"mcpServers": {"db": CONFIG}}}} if project else {"mcpServers": {"db": CONFIG}})
    )
    entry = desk.ops.remove(desk.item(Kind.MCP, "db"))
    assert desk.servers(project) == {} and desk.calls()[-1]["args"] == ["mcp", "remove", "db", "-s", scope]
    said = desk.ops.restore(entry)
    call = desk.calls()[-1]
    assert SECRET not in " ".join(call["args"]) and SECRET in call["stdin"]
    assert call["args"] == ["mcp", "add-json", "db", "-", "-s", scope] and call["cwd"] == str(project or home.root)
    assert desk.servers(project) == {"db": CONFIG} and "sign in" in said and desk.trash.entries() == []
    assert SECRET not in home.at(".cc-attic/log.jsonl").read_text() + said + repr(entry.title)


def test_other_servers_stay(home, desk):
    home.claude_json(mcpServers={"db": CONFIG, "other": {"command": "x"}}, theme="dark")
    desk.ops.remove(desk.item(Kind.MCP, "db"))
    data = json.loads((home.root / ".claude.json").read_text())
    assert data["mcpServers"] == {"other": {"command": "x"}} and data["theme"] == "dark"


@pytest.mark.parametrize(
    "text", ["bad key {}", "--api-key={}", "https://me:{}@host/x", "Bearer {}", "-----\n{}\n-----", "x" * 280 + " {}"]
)
def test_an_error_about_a_server_never_shows_what_claude_said(home, desk, text):
    home.claude_json(mcpServers={"db": CONFIG})
    item = desk.item(Kind.MCP, "db")
    home.stub_fails(text.format(SECRET))
    with pytest.raises(Refused, match="claude reported a problem") as error:
        desk.ops.remove(item)
    assert not any(part in str(error.value) for part in (SECRET, SECRET[:5], "key", "host"))
    assert desk.servers() == {"db": CONFIG} and desk.trash.entries() == []


def test_restoring_a_server_inside_a_session_says_where_it_works(home, desk, monkeypatch):
    home.claude_json(mcpServers={"db": CONFIG})
    entry = desk.ops.remove(desk.item(Kind.MCP, "db"))
    home.stub_fails("refused")
    monkeypatch.setenv("CLAUDECODE", "1")
    with pytest.raises(Refused, match="Open cc-attic in a terminal of its own"):
        desk.ops.restore(entry)
    assert len(desk.trash.entries()) == 1


def test_mcp_restore_when_it_already_exists_does_nothing(home, desk):
    home.claude_json(mcpServers={"db": CONFIG})
    entry = desk.ops.remove(desk.item(Kind.MCP, "db"))
    home.claude_json(mcpServers={"db": {"command": "new"}})
    assert "already" in desk.ops.restore(entry)
    assert desk.servers() == {"db": {"command": "new"}} and len(desk.trash.entries()) == 1


@pytest.mark.parametrize("scope", ["project", "enterprise", "claude.ai"])
def test_servers_that_are_not_the_users_own_are_refused(home, desk, scope):
    home.claude_json(mcpServers={"db": CONFIG})
    item = desk.item(Kind.MCP, "db")
    item.scope = scope
    with pytest.raises(Refused):
        desk.ops.remove(item)
    assert desk.calls() == []


def test_a_name_that_looks_like_an_option_is_refused(home, desk):
    home.claude_json(mcpServers={"--help": CONFIG})
    with pytest.raises(Refused):
        desk.ops.remove(desk.item(Kind.MCP, "--help"))
    assert desk.calls() == []


# after an interruption


def crash_during(monkeypatch, desk, when):
    run = desk.cli.run

    def crashing(*args, **kwargs):
        if when == "before":
            raise Crash
        run(*args, **kwargs)
        raise Crash

    monkeypatch.setattr(desk.cli, "run", crashing)


@pytest.mark.parametrize("when, installed", [("before", True), ("after", False)])
def test_interrupted_removal_of_a_plugin(home, desk, when, installed):
    home.plugin("p@m", [("user", None)])
    home.write_file(".claude/plugins/data/p-m/state.json", "saved")
    item = desk.install("p")
    with pytest.MonkeyPatch.context() as patch:
        crash_during(patch, desk, when)
        with pytest.raises(Crash):
            desk.ops.remove(item)
    again = Desk(home)
    assert again.trash.recover() == [] and [e.state for e in again.trash.entries()] == ["moving"]
    (said,) = again.ops.recover()
    assert "p" in said and (home.claude / "plugins/data/p-m/state.json").exists() is installed
    assert [e.state for e in again.trash.entries()] == ([] if installed else ["done"])
    if not installed:
        again.ops.restore(again.trash.entries()[0])
        assert again.installs() == [("user", None)]


@pytest.mark.parametrize("when, there", [("before", True), ("after", False)])
def test_interrupted_removal_of_a_server(home, desk, when, there):
    home.claude_json(mcpServers={"db": CONFIG})
    item = desk.item(Kind.MCP, "db")
    with pytest.MonkeyPatch.context() as patch:
        crash_during(patch, desk, when)
        with pytest.raises(Crash):
            desk.ops.remove(item)
    again = Desk(home)
    again.trash.recover(), again.ops.recover()
    assert len(again.trash.entries()) == (0 if there else 1) and again.servers() == ({"db": CONFIG} if there else {})
    for entry in again.trash.entries():
        again.ops.restore(entry)
    assert again.servers() == {"db": CONFIG}


@pytest.mark.parametrize("when", ["before", "after"])
def test_interrupted_restore_of_a_plugin(home, desk, when):
    home.plugin("p@m", [("user", None)])
    home.write_file(".claude/plugins/data/p-m/state.json", "saved")
    entry = desk.ops.remove(desk.install("p"))
    with pytest.MonkeyPatch.context() as patch:
        crash_during(patch, desk, when)
        with pytest.raises(Crash):
            desk.ops.restore(entry)
    again = Desk(home)
    again.trash.recover(), again.ops.recover()
    if when == "before":
        again.ops.restore(again.trash.entries()[0])
    assert again.trash.entries() == [] and again.installs() == [("user", None)]
    assert (home.claude / "plugins/data/p-m/state.json").read_text() == "saved"


def test_a_full_disk_after_the_uninstall_keeps_the_record(home, desk, monkeypatch):
    home.plugin("p@m", [("user", None)])
    item, write, count = desk.install("p"), trash_module.write_private, []

    def full(path, data):
        count.append(path)
        if len(count) == 2:
            raise OSError(28, "No space left on device")
        write(path, data)

    monkeypatch.setattr(trash_module, "write_private", full)
    desk.ops.remove(item)
    desk.ops.recover()
    assert [e.state for e in desk.trash.entries()] == ["done"] and desk.installs() == []


def test_nothing_else_changes(full_home):
    desk = Desk(full_home)
    items = {i.id: i for i in desk.scan()}
    before = snapshot(full_home.root)
    install = next(
        c for i in items.values() if i.kind is Kind.PLUGIN for c in i.children if not c.lock and not c.extra["stale"]
    )
    entry = desk.ops.remove(install)
    after = snapshot(full_home.root)
    changed = {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    allowed = ("installed_plugins.json", "settings", "plugins/data/", ".cc-attic/", "claude-calls")
    assert all(any(part in k for part in allowed) for k in changed), changed
    desk.ops.restore(entry)


# every refusal has a reason of its own


def test_without_the_claude_command_nothing_can_be_done(home, desk):
    home.plugin("p@m", [("user", None)])
    item = desk.install("p")
    entry = desk.ops.remove(item)
    home.plugin("p@m", [("user", None), ("local", home.at("gone/a"))])
    stale = desk.install("p", "local")
    bare = PluginOps(home.env, ClaudeCli(dataclasses.replace(home.env, claude_cmd=None)), desk.trash, desk.store)
    for change in (lambda: bare.remove(item), lambda: bare.restore(entry), lambda: bare.turn(item, on=False)):
        with pytest.raises(Refused, match="claude command was not found"):
            change()
    assert "not found" in bare.clean_stale([stale])[0].error and not home.at("gone").exists()


def test_a_project_that_went_missing(home, desk, app):
    home.plugin("p@m", [("local", app)]), home.plugin("q@m", [("project", app)])
    local, shared = desk.install("p", "local"), desk.install("q", "project")
    app.rename(home.at("w/away"))
    before = desk.calls()
    for change in (
        lambda: desk.ops.remove(local),
        lambda: desk.ops.turn(local, False),
        lambda: desk.ops.turn(shared, False),
    ):
        with pytest.raises(Refused, match="project folder is missing"):
            change()
    assert desk.calls() == before


def test_files_that_cannot_be_read(home, desk):
    home.plugin("p@m", [("user", None)]), home.plugin("q@m", [("user", None)])
    entry, item = desk.ops.remove(desk.install("p")), desk.install("q")
    before = desk.calls()
    home.write_file(".claude/plugins/installed_plugins.json", "{half")
    for change in (lambda: desk.ops.remove(item), lambda: desk.ops.restore(entry)):
        with pytest.raises(Refused, match="files can't be read"):
            change()
    assert desk.calls() == before and len(desk.trash.entries()) == 1


def test_things_that_are_gone_by_now(home, desk):
    home.claude_json(mcpServers={"db": CONFIG}), home.marketplace("empty", "someone/empty")
    home.plugin("p@m", [("local", home.at("gone/a"))])
    server, market = desk.item(Kind.MCP, "db"), desk.item(Kind.MARKETPLACE, "empty")
    stale = desk.install("p", "local")
    home.at(".claude.json").write_text("{}")
    home.write_file(".claude/plugins/known_marketplaces.json", "{}")
    home.write_file(".claude/plugins/installed_plugins.json", '{"plugins": {}}')
    for item in (server, market):
        with pytest.raises(Refused, match="no longer set up"):
            desk.ops.remove(item)
    assert desk.ops.clean_stale([stale])[0].error == "it is no longer installed"
    assert desk.calls() == [] and desk.trash.entries() == []


def test_only_what_the_command_looks_after(home, desk):
    home.skill("mine"), home.plugin("p@m", [("user", None)])
    with pytest.raises(Refused, match="can't be removed with the claude command"):
        desk.ops.remove(desk.item(Kind.SKILL, "mine"))
    assert desk.ops.clean_stale([desk.install("p")])[0].error == "it isn't an install in a project"
    entry = desk.trash.move("x", "doc", [home.write_file("w/x.md")], only_copy=False)
    with pytest.raises(Refused, match="can't be restored"):
        desk.ops.restore(entry)
    assert desk.calls() == []


# found by the independent review


def test_a_server_that_came_back_incomplete_stays_in_the_trash(home, desk):
    home.claude_json(mcpServers={"db": CONFIG})
    entry = desk.ops.remove(desk.item(Kind.MCP, "db"))
    home._stub(loses="env")
    with pytest.raises(Refused, match="without all of its settings") as error:
        desk.ops.restore(entry)
    assert SECRET not in str(error.value)
    (kept,) = desk.trash.entries()
    assert kept.action["config"] == CONFIG and kept.only_copy and kept.state == "done"


def test_a_server_that_came_back_with_more_settings_is_fine(home, desk):
    home.claude_json(mcpServers={"db": CONFIG})
    entry = desk.ops.remove(desk.item(Kind.MCP, "db"))
    home._stub(adds={"type": "stdio"})
    desk.ops.restore(entry)
    assert desk.servers()["db"] == CONFIG | {"type": "stdio"} and desk.trash.entries() == []


def test_saved_data_comes_back_when_the_plugin_is_there_already(home, desk):
    home.plugin("p@m", [("user", None)])
    data = home.write_file(".claude/plugins/data/p-m/state.json", "mine")
    entry = desk.ops.remove(desk.install("p"))
    home.plugin("p@m", [("user", None)])  # installed again by hand
    said = desk.ops.restore(entry)
    assert "already there" in said and data.read_text() == "mine" and desk.trash.entries() == []
    assert desk.calls()[-1]["args"][1] == "uninstall"  # nothing more was asked of claude


@pytest.mark.parametrize("rows", [{"scope": "user"}, "x", ["x"]])
def test_an_install_in_an_unknown_format_protects_its_marketplace(home, desk, rows):
    home.marketplace("m", "someone/m")
    item = desk.item(Kind.MARKETPLACE, "m")
    file = home.claude / "plugins/installed_plugins.json"
    home.write_file(file, json.dumps({"version": 9, "plugins": {"p@m": rows}}))
    with pytest.raises(Refused, match="can't be read"):
        desk.ops.remove(item)
    assert not any(i.kind is Kind.MARKETPLACE for i in desk.scan()) and desk.calls() == []


def test_a_marketplace_with_a_password_in_its_address_stays(home, desk):
    home.marketplace("m", "someone/m")
    file = home.claude / "plugins/known_marketplaces.json"
    file.write_text(json.dumps({"m": {"source": {"source": "git", "url": f"https://me:{SECRET}@host/m.git"}}}))
    with pytest.raises(Refused, match="its address holds a password") as error:
        desk.ops.remove(desk.item(Kind.MARKETPLACE, "m"))
    assert SECRET not in str(error.value) and desk.calls() == []


def test_a_password_in_an_address_is_taken_out_of_messages(home, desk):
    home.plugin("p@m", [("user", None)])
    item = desk.install("p")
    home.stub_fails(f"could not fetch https://me:{SECRET}@host/m.git")
    with pytest.raises(Refused, match="could not fetch https://…@host/m.git"):
        desk.ops.remove(item)


# a command that goes on after cc-attic was stopped


@pytest.fixture
def halfway(home, desk):
    """A server whose removal was interrupted, with a command that is still running."""
    home.claude_json(mcpServers={"db": CONFIG})
    entry = desk.ops.remove(desk.item(Kind.MCP, "db"))
    desk.trash.mark(entry.id, "moving")
    home.claude_json(mcpServers={"db": CONFIG})
    command = subprocess.Popen(["sleep", "30"], start_new_session=True)
    note = {"at": datetime.now(UTC).isoformat(), "pid": command.pid}
    home.write_file(".cc-attic/running.json", json.dumps(note))
    yield command
    command.kill()
    command.wait()


def test_nothing_is_decided_while_the_command_still_runs(home, desk, halfway):
    (entry,) = desk.trash.entries()
    assert desk.ops.recover(patience=0.1) == [f"db: {UNFINISHED}"]
    assert desk.trash.entries() == [entry]
    for change in (desk.ops.restore, lambda e: desk.trash.delete(e.id)):
        with pytest.raises(Refused, match="still working on it"):
            change(entry)
    assert not desk.cli.change("mcp", "remove", "db", "-s", "user").ok and desk.servers() == {"db": CONFIG}


def test_it_waits_a_moment_for_the_command_to_end(home, desk, halfway):
    def ends():
        home.claude_json(mcpServers={"other": {"command": "x"}})
        data = json.loads(home.at(".claude.json").read_text())
        data["mcpServers"].pop("db", None)
        home.at(".claude.json").write_text(json.dumps(data))
        halfway.kill()
        halfway.wait()

    threading.Timer(0.5, ends).start()
    assert "is in the Trash" in desk.ops.recover(patience=20)[0]
    assert desk.trash.entries()[0].state == "done"


def test_an_old_note_about_a_command_does_not_count(home, desk, halfway):
    old = {"at": "2026-01-01T00:00:00+00:00", "pid": halfway.pid}  # its number belongs to something else by now
    home.write_file(".cc-attic/running.json", json.dumps(old))
    assert "db stays" in desk.ops.recover(patience=0)[0]


def test_a_folder_borrowed_before_a_crash_is_given_back(home, desk):
    home.write_file("old/mine.txt")
    with pytest.raises(Crash), borrowed_folder(home.at("old/deep/project"), home.env) as folder:
        os.rename(home.at(".cc-attic/borrowed.json"), home.at("note"))  # what a crash would leave
        assert folder.is_dir()
        raise Crash
    assert home.at("old/deep/project").is_dir()
    os.rename(home.at("note"), home.at(".cc-attic/borrowed.json"))
    desk.ops.recover()
    assert not home.at("old/deep").exists() and home.at("old/mine.txt").exists()
    assert not home.at(".cc-attic/borrowed.json").exists()


def test_the_saved_copy_stays_when_nobody_can_tell_what_came_back(home, desk, monkeypatch):
    home.claude_json(mcpServers={"db": CONFIG})
    entry = desk.ops.remove(desk.item(Kind.MCP, "db"))
    real, looks = desk.ops._server, []

    def third_time_fails(*args):
        looks.append(args)
        if len(looks) == 3:  # there before, there after, and now all of its settings
            raise Unreadable(".claude.json")
        return real(*args)

    monkeypatch.setattr(desk.ops, "_server", third_time_fails)
    with pytest.raises(Unsure, match="can't tell whether it worked"):
        desk.ops.restore(entry)
    (kept,) = desk.trash.entries()
    assert kept.action["config"] == CONFIG and kept.state == "restoring"


def test_a_second_borrowed_folder_does_not_hide_the_first(home, desk):
    home.at("old/first").mkdir(parents=True)
    home.write_file(
        ".cc-attic/borrowed.json", json.dumps({"folders": [str(home.at("old")), str(home.at("old/first"))]})
    )
    with borrowed_folder(home.at("new/second"), home.env):
        pass
    assert not home.at("old").exists() and not home.at("new").exists()


def test_a_note_about_a_folder_elsewhere_is_not_followed(home, desk):
    outside = home.root.parent / "outside"
    outside.mkdir()
    home.write_file(".cc-attic/borrowed.json", json.dumps({"folders": [f"{home.root}/../outside"]}))
    desk.ops.recover()
    assert outside.is_dir()
