"""Removes, restores and turns off what the `claude` command looks after: plugins, MCP servers and marketplaces.

The command's own answer isn't trusted. Claude Code's files are read again to see what really happened."""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from cc_attic.claude_cli import NOT_FOUND, ClaudeCli
from cc_attic.env import Env
from cc_attic.files import Unreadable, clean, is_missing, read_dict
from cc_attic.gitinfo import is_ignored, repo_root
from cc_attic.model import Item, Kind, Scope
from cc_attic.outcome import Outcome
from cc_attic.scan.plugins import dict_or_empty, installed, is_on
from cc_attic.store import Store, write_private
from cc_attic.trash import UNFINISHED, Entry, Refused, Trash, Unsure

_OWN = (Scope.USER, Scope.LOCAL)
_BORROWED = "borrowed.json"
_LONG = 300  # seconds. Installing downloads the plugin
_LOCAL_SETTINGS = ".claude/settings.local.json"
_NEW_SESSIONS = "It takes effect in new sessions"
THERE_AGAIN = "its project folder is there again"


class Incomplete(Refused):
    """It came back, but not all of it."""


@contextmanager
def borrowed_folder(path: Path, env: Env) -> Iterator[Path]:
    """Makes a missing folder for as long as it's needed. Afterwards the folders it made go again, if they're empty."""
    missing = [p for p in (*reversed(path.parents), path) if p.is_relative_to(env.home) and not p.exists()]
    write_private(env.attic_dir / _BORROWED, {"folders": [*_borrowed(env), *map(str, missing)]})
    try:
        for folder in missing:
            folder.mkdir()
        yield path
    finally:
        give_back(env)


def _borrowed(env: Env) -> list[str]:
    folders = dict_or_empty(env.attic_dir / _BORROWED).get("folders")
    names = [n for n in folders if isinstance(n, str)] if isinstance(folders, list) else []
    return [n for n in names if Path(n).is_relative_to(env.home) and ".." not in Path(n).parts]


def give_back(env: Env) -> None:
    """Takes away the folders that were made, also after a crash. What isn't empty stays."""
    for name in reversed(_borrowed(env)):
        with suppress(OSError):  # it's gone already, or something is in it, so it's no longer ours
            Path(name).rmdir()
    (env.attic_dir / _BORROWED).unlink(missing_ok=True)


def _project(value: Any) -> Path | None:
    return Path(value) if isinstance(value, str) else None


def _tidy(text: str) -> str:
    """A message without the names and passwords that web addresses can hold."""
    return re.sub(r"://[^/\s@]+@", "://…@", text)


def _covers(found: Any, wanted: Any) -> bool:
    """Whether everything that is wanted is in there. More is fine."""
    if isinstance(wanted, dict):
        return isinstance(found, dict) and all(k in found and _covers(found[k], v) for k, v in wanted.items())
    return bool(found == wanted)


def _origin(source: dict[str, Any]) -> str:
    """What to give `marketplace add` to get the same one again."""
    ref = source.get("ref")
    if repo := source.get("repo"):
        return f"{repo}@{ref}" if ref else str(repo)
    if url := source.get("url"):
        return f"{url}#{ref}" if ref else str(url)
    return str(source.get("path") or "")


def saved_data(env: Env, plugin_id: str) -> list[Path]:
    """What goes along with the last install of a plugin, since all of them share it. May raise Unreadable."""
    data = env.claude_dir / "plugins/data" / re.sub(r"[^A-Za-z0-9_-]", "-", plugin_id)
    return [data] if len(installed(env).get(plugin_id, [])) == 1 and data.is_dir() else []


class PluginOps:
    def __init__(self, env: Env, cli: ClaudeCli, trash: Trash, store: Store) -> None:
        self.env, self.cli, self.trash, self.store = env, cli, trash, store

    # what Claude Code has on record. All of these raise Unreadable

    def _install(self, plugin_id: str, scope: str, project: Path | None) -> dict[str, Any] | None:
        for row in installed(self.env).get(plugin_id, []):
            if row.get("scope") == scope and (scope == Scope.USER or _project(row.get("projectPath")) == project):
                return row
        return None

    def _server(self, name: str, scope: str, project: Path | None) -> dict[str, Any] | None:
        data = read_dict(self.env.claude_json)
        if scope == Scope.LOCAL:
            projects = data.get("projects")
            data = projects.get(str(project)) if isinstance(projects, dict) else None
        servers = data.get("mcpServers") if isinstance(data, dict) else None
        found = servers.get(name) if isinstance(servers, dict) else None
        return found if isinstance(found, dict) else None

    def _marketplace(self, name: str) -> dict[str, Any] | None:
        row = read_dict(self.env.claude_dir / "plugins/known_marketplaces.json").get(name)
        return row if isinstance(row, dict) else None

    def _recorded(self, action: dict[str, Any]) -> dict[str, Any] | None:
        """The thing an entry stands for, if Claude Code has it now."""
        project = _project(action.get("project"))
        if action["do"] == "plugin":
            return self._install(action["id"], action["scope"], project)
        if action["do"] == "mcp":
            return self._server(action["name"], action["scope"], project)
        return self._marketplace(action["name"])

    # running the command

    def _run(
        self, action: dict[str, Any], *args: str, there: bool, stdin: str | None = None, timeout: float = 60
    ) -> None:
        """Runs it, then looks whether the thing is there, or gone, as it should be. Raises Refused."""
        result = self.cli.change(*args, cwd=_project(action.get("project")), stdin=stdin, timeout=timeout)
        try:
            found = self._recorded(action) is not None
        except Unreadable as error:
            raise Unsure("cc-attic can't tell whether it worked, because Claude Code's files can't be read") from error
        if found is not there:
            silent = (
                "claude reported no problem, but it is still there"
                if found
                else "claude reported no problem, but nothing is there"
            )
            raise Refused(silent if result.ok else self._problem(action, result.err, there))

    def _problem(self, action: dict[str, Any], text: str, adding: bool) -> str:
        """What went wrong. What claude says about a server may hold its passwords in any form, so that isn't shown."""
        if action["do"] != "mcp":
            return _tidy(text) or "claude reported a problem"
        if adding and os.environ.get("CLAUDECODE"):
            return "claude doesn't allow this inside a Claude Code session. Open cc-attic in a terminal of its own"
        return "claude reported a problem. To keep passwords off the screen, its message isn't shown"

    def _checked(self, item: Item, name: str) -> Path | None:
        """The project it belongs to. Raises Refused when it can't be changed from here."""
        if not self.cli.available:
            raise Refused(NOT_FOUND)
        if name.startswith("-"):  # the command would take it for an option
            raise Refused("its name can't be passed to the claude command")
        if item.scope is Scope.LOCAL and (item.project is None or is_missing(item.project) is not False):
            raise Refused("its project folder is missing")
        return item.project if item.scope is not Scope.USER else None

    # removing

    def remove(self, item: Item) -> Entry:
        """Removes one install, server or marketplace, and keeps what's needed to bring it back. Raises Refused."""
        try:
            if item.kind is Kind.PLUGIN:
                return self._remove_plugin(item)
            if item.kind is Kind.MCP:
                return self._remove_server(item)
            if item.kind is Kind.MARKETPLACE:
                return self._remove_marketplace(item)
        except Unreadable as error:
            raise Refused("Claude Code's files can't be read") from error
        raise Refused("it can't be removed with the claude command")

    def _take(self, title: str, kind: Kind, paths: Sequence[Path], action: dict[str, Any], *args: str) -> Entry:
        def then() -> None:
            self._run(action, *args, there=False)

        return self.trash.move(title, kind, paths, only_copy=False, action=action, then=then)

    def _remove_plugin(self, item: Item) -> Entry:
        plugin_id = item.extra["plugin_id"]
        project = self._checked(item, plugin_id)
        if item.children or item.scope not in _OWN:
            raise Refused("only your own installs can be removed here")
        row = self._install(plugin_id, item.scope, project)
        if row is None:
            raise Refused("it is no longer installed")
        action = {
            "do": "plugin", "id": plugin_id, "scope": str(item.scope), "project": str(project) if project else None,
            "version": str(row.get("version") or ""), "on": is_on(self.env, plugin_id, project),
        }  # fmt: skip
        name = clean(plugin_id.partition("@")[0], 60)
        return self._take(
            f"{name} in {clean(project.name, 60)}" if project else name, Kind.PLUGIN,
            saved_data(self.env, plugin_id), action,
            "plugin", "uninstall", plugin_id, "--scope", str(item.scope), "--keep-data",
        )  # fmt: skip

    def _remove_server(self, item: Item) -> Entry:
        name = item.extra["server"]
        if item.scope not in _OWN:
            raise Refused("only your own servers can be removed here")
        project = self._checked(item, name)
        config = self._server(name, item.scope, project)
        if config is None:
            raise Refused("it is no longer set up")
        action = {
            "do": "mcp", "name": name, "scope": str(item.scope), "project": str(project) if project else None,
            "config": config,
        }  # fmt: skip
        title = f"{clean(name, 60)} in {clean(project.name, 60)}" if project else clean(name, 60)
        return self._take(title, Kind.MCP, [], action, "mcp", "remove", name, "-s", str(item.scope))

    def _remove_marketplace(self, item: Item) -> Entry:
        name = item.id.removeprefix("marketplace:")
        self._checked(item, name)
        row = self._marketplace(name)
        if row is None or not isinstance(row.get("source"), dict):
            raise Refused("it is no longer set up")
        # Removing a marketplace uninstalls everything from it and deletes the data, so this has to be certain
        using = sorted(
            p.partition("@")[0] for p, rows in installed(self.env).items() if rows and p.endswith(f"@{name}")
        )
        if using:
            raise Refused(f"{clean(using[0], 60)} is installed from it")
        action = {"do": "marketplace", "name": name, "source": row["source"]}
        if _tidy(_origin(row["source"])) != _origin(row["source"]):
            raise Refused("its address holds a password, which other programs could see when it's put back")
        return self._take(clean(name, 60), Kind.MARKETPLACE, [], action, "plugin", "marketplace", "remove", name)

    # restoring

    def restore(self, entry: Entry) -> str:
        """Brings it back, and says what happened. Raises Refused."""
        entry = self.trash.get(entry.id)
        action = entry.action
        if action is None or entry.state == "deleting":
            raise Refused("it can't be restored")
        if not self.cli.available:
            raise Refused(NOT_FOUND)
        if self.cli.still_running():
            raise Refused(UNFINISHED)
        project = _project(action.get("project"))
        if project and is_missing(project) is not False:
            raise Refused(f"its project folder {self.env.short(project)} is missing")
        try:
            if self._recorded(action) is not None:
                if not entry.items and not entry.gone:
                    return f"{entry.title} is already there. Nothing was changed"
                return ". ".join([f"{entry.title} is already there", *self._data_back(entry)])
        except Unreadable as error:
            raise Refused("Claude Code's files can't be read") from error
        self.trash.mark(entry.id, "restoring")
        try:
            self._bring_back(action)
        except Unsure:
            raise
        except Refused as error:
            self.trash.mark(entry.id, "done", only_copy=isinstance(error, Incomplete) or entry.only_copy)
            raise
        except Unreadable as error:
            raise Unsure("cc-attic can't tell whether it worked, because Claude Code's files can't be read") from error
        return self._finish(entry)

    def _bring_back(self, action: dict[str, Any]) -> None:
        if action["do"] == "plugin":
            args = ("plugin", "install", action["id"], "--scope", action["scope"])
            self._run(action, *args, there=True, timeout=_LONG)
        elif action["do"] == "mcp":  # through standard input, so that no secret shows up in the list of processes
            args = ("mcp", "add-json", action["name"], "-", "-s", action["scope"])
            self._run(action, *args, there=True, stdin=json.dumps(action["config"]))
            if not _covers(self._recorded(action), action["config"]):
                raise Incomplete("it's back, but without all of its settings. The Trash still has all of them")
        else:
            args = ("plugin", "marketplace", "add", _origin(action["source"]))
            self._run(action, *args, there=True, timeout=_LONG)

    def _finish(self, entry: Entry) -> str:
        """What is left to do once Claude Code has it again: the saved data, and whether it was on."""
        action, said = entry.action or {}, [f"{entry.title} is back", *self._data_back(entry, forget=False)]
        if action["do"] == "plugin":
            said += self._as_it_was(action)
        elif action["do"] == "mcp":
            said.append("You may need to sign in to it again")
        self.trash.forget(entry.id)
        return ". ".join(said)

    def _data_back(self, entry: Entry, forget: bool = True) -> list[str]:
        """Puts a plugin's saved data back, and says where it is when that isn't its old place."""
        lost = [f"Its saved data was no longer in {self.trash.bin.name}"] if entry.gone else []
        if not entry.items:
            return lost
        for item in entry.items:
            try:
                item.src.rmdir()  # an empty one that came with the install would be in the way
            except OSError:
                pass
        back = self.trash.restore(entry.id)
        if forget:
            self.trash.forget(entry.id)
        moved = [p for p, i in zip(back, entry.items, strict=True) if p != i.src]
        same = ["Its saved data is back"] if forget and not moved else []
        return same + [f"Its saved data is in {self.env.short(p)}" for p in moved]

    def _as_it_was(self, action: dict[str, Any]) -> list[str]:
        said, project = [], _project(action["project"])
        try:
            row = self._install(action["id"], action["scope"], project)
        except Unreadable:
            row = None
        version = str((row or {}).get("version") or "")
        if version and action["version"] and version != action["version"]:
            said.append(f"It is version {version} now. It was {action['version']}")
        if action["on"] is False:
            self.cli.change("plugin", "disable", action["id"], "--scope", action["scope"], cwd=project)
            still_on = is_on(self.env, action["id"], project)
            said.append("It was off before, but is on now" if still_on else "It is off, as before")
        return said

    # turning plugins off and on

    def _stays_on(self, plugin_id: str) -> list[str]:
        """Projects whose own settings turn a plugin on, whatever the user's settings say."""
        recorded = dict_or_empty(self.env.claude_json).get("projects")
        folders = {Path(p) for p in recorded} if isinstance(recorded, dict) else set()
        rows = installed(self.env).get(plugin_id, [])
        folders |= {p for r in rows if (p := _project(r.get("projectPath")))}
        found = []
        for folder in folders - {self.env.home}:
            for name in ("settings.local.json", "settings.json"):
                enabled = dict_or_empty(folder / ".claude" / name).get("enabledPlugins")
                if isinstance(enabled, dict) and plugin_id in enabled:
                    if enabled[plugin_id]:
                        found.append(clean(folder.name, 60))
                    break
        return sorted(found)

    def before_turning(self, item: Item, on: bool) -> list[str]:
        """What the user should know before confirming."""
        plugin_id, project = item.extra["plugin_id"], item.project
        said = []
        if item.scope is Scope.USER and not on:
            try:
                names = self._stays_on(plugin_id)
            except Unreadable:
                names = []
            if names:
                more = f" and {len(names) - 3} more" if len(names) > 3 else ""
                said.append(f"It stays on in {', '.join(names[:3])}{more}, where the project's own settings turn it on")
        if item.scope is Scope.PROJECT and project and (root := repo_root(project)):
            if not is_ignored(root, project / _LOCAL_SETTINGS):
                said.append(
                    f"This writes {_LOCAL_SETTINGS}, and git doesn't ignore that file in {clean(project.name, 60)}"
                )
        return said

    def turn(self, item: Item, on: bool) -> str:
        """Turns one install on or off, and says what that means. Raises Refused."""
        if item.scope not in (*_OWN, Scope.PROJECT):
            raise Refused(
                "it is set by your organisation" if item.scope is Scope.ENTERPRISE else "it can't be changed here"
            )
        plugin_id = item.extra["plugin_id"]
        self._checked(item, plugin_id)
        project = item.project if item.scope is not Scope.USER else None
        if project and is_missing(project) is not False:
            raise Refused("its project folder is missing")
        warnings = self.before_turning(item, on)
        # a shared install is only turned off for this user, so the shared settings stay the same
        scope = Scope.USER if item.scope is Scope.USER else Scope.LOCAL
        result = self.cli.change("plugin", "enable" if on else "disable", plugin_id, "--scope", str(scope), cwd=project)
        if is_on(self.env, plugin_id, project) is not on:
            raise Refused(
                _tidy(result.err) if not result.ok and result.err else "claude reported no problem, but nothing changed"
            )
        self.store.log("turn on" if on else "turn off", id=plugin_id, scope=str(scope), project=str(project or ""))
        said = [f"{clean(item.extra['plugin_id'].partition('@')[0], 60)} is {'on' if on else 'off'}"]
        said += ["This is only for you. The shared settings stay the same"] if item.scope is Scope.PROJECT else []
        said += [w for w in warnings if w.startswith("It stays on")]
        return ". ".join([*said, _NEW_SESSIONS])

    # installs in folders that no longer exist

    def clean_stale(self, installs: Sequence[Item]) -> list[Outcome]:
        """Takes away records of installs in missing folders. There is nothing to restore them to, so no Trash."""
        return [Outcome(item, error=self._clean(item)) for item in installs]

    def _clean(self, item: Item) -> str | None:
        plugin_id, project = item.extra["plugin_id"], item.project
        try:
            if item.scope not in (Scope.LOCAL, Scope.PROJECT) or project is None:
                raise Refused("it isn't an install in a project")
            if not self.cli.available:
                raise Refused(NOT_FOUND)
            missing = is_missing(project)
            if missing is False:
                raise Refused(THERE_AGAIN)
            if missing is None or not project.is_relative_to(self.env.home) or project.resolve() != project:
                raise Refused("its missing folder isn't inside your home folder")
            action = {"do": "plugin", "id": plugin_id, "scope": str(item.scope), "project": str(project)}
            if self._recorded(action) is None:
                raise Refused("it is no longer installed")
            with borrowed_folder(project, self.env):
                args = ("plugin", "uninstall", plugin_id, "--scope", str(item.scope), "--keep-data")
                self._run(action, *args, there=False)
        except Refused as error:
            return str(error)
        except Unreadable:
            return "Claude Code's files can't be read"
        except OSError as error:
            return error.strerror or type(error).__name__
        self.store.log("clean", id=plugin_id, scope=str(item.scope), project=str(project))
        return None

    # after an interruption

    def recover(self, patience: float = 10) -> list[str]:
        """Finishes or undoes what was interrupted, depending on what Claude Code has on record.

        A command that was started then may still run. Until it ends, or for `patience` seconds, this waits."""
        until = time.monotonic() + patience
        while (busy := self.cli.still_running()) and time.monotonic() < until:
            time.sleep(0.2)
        open_ones = [e for e in self.trash.entries() if e.action and e.state in ("moving", "restoring")]
        if busy:
            return [f"{e.title}: {UNFINISHED}" for e in open_ones]
        give_back(self.env)
        said = []
        for entry in open_ones:
            if entry.action is None:
                continue
            try:
                there = self._recorded(entry.action) is not None
                if there and entry.state == "restoring":
                    said.append(self._finish(self.trash.finish(entry.id)))
                elif there:
                    self.trash.cancel(entry.id)
                    lost = f". Its saved data was no longer in {self.trash.bin.name}" if entry.lost else ""
                    said.append(f"{entry.title} stays, because removing it was interrupted{lost}")
                else:
                    self.trash.finish(entry.id)
                    said.append(f"{entry.title} is in the Trash. Something was interrupted while it moved")
            except Unreadable:
                said.append(f"{entry.title}: Claude Code's files can't be read, so it's left as it is")
            except (Refused, OSError) as error:
                said.append(f"{entry.title}: {error}")
        return said
