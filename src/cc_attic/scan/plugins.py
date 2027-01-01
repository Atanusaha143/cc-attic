"""Plugins with every place they are installed, and marketplaces nothing is installed from."""

from __future__ import annotations

import re
import shlex
from collections import Counter
from collections.abc import Iterable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from cc_attic.claude_cli import NOT_FOUND, ClaudeCli
from cc_attic.env import Env
from cc_attic.files import Unreadable, clean, dict_or_empty, is_missing, parse_time, read_dict
from cc_attic.model import Item, Kind, Scope, Use
from cc_attic.scan.skills import SYNCED
from cc_attic.usage import Usage, server_key

SHARED = "shared through the repository"
UNREACHABLE = "its project folder can't be reached"
_WIDEST = (Scope.USER, Scope.LOCAL, Scope.PROJECT, Scope.ENTERPRISE)


def installed(env: Env) -> dict[str, list[dict[str, Any]]]:
    """Every install Claude Code has on record. Raises Unreadable, also for a single one in an unknown format: what is
    left out here looks as if nothing uses it."""
    plugins = read_dict(env.claude_dir / "plugins/installed_plugins.json").get("plugins", {})
    rows = plugins.values() if isinstance(plugins, dict) else [None]
    if not all(isinstance(v, list) and all(isinstance(r, dict) for r in v) for v in rows):
        raise Unreadable("installed_plugins.json: unknown format")
    return dict(plugins)


def is_on(env: Env, plugin_id: str, project: Path | None) -> bool:
    """Whether a plugin is on in a project, or for the user when there is no project."""
    files = [env.managed_dir / "managed-settings.json"]
    if project:
        files += [project / ".claude/settings.local.json", project / ".claude/settings.json"]
    for file in [*files, env.claude_dir / "settings.json"]:
        enabled = dict_or_empty(file).get("enabledPlugins")
        if isinstance(enabled, dict) and plugin_id in enabled:
            return bool(enabled[plugin_id])
    return True


def plugin_servers(folder: Path) -> list[str]:
    """Names of the MCP servers a plugin brings."""
    own = dict_or_empty(folder / ".mcp.json")
    listed = dict_or_empty(folder / ".claude-plugin/plugin.json").get("mcpServers")
    if isinstance(listed, str):
        listed = dict_or_empty(folder / listed)
    names: set[str] = set()
    for data in (own, listed):
        if isinstance(data, dict):
            inner = data.get("mcpServers", data)
            names |= set(inner) if isinstance(inner, dict) else set()
    return sorted(names)


def _leaves(folder: Path, servers: Sequence[str]) -> str:
    """Where its use is recorded: in the "chats", in Claude Code's "counter" for skills and commands, which goes back
    further, or "" when it leaves nothing, as with a plugin that only has a hook, a theme or a language server."""
    if not folder.is_dir():
        return "chats"
    listed = dict_or_empty(folder / ".claude-plugin/plugin.json")
    if servers or "agents" in listed or (folder / "agents").is_dir():
        return "chats"
    found = any((folder / "skills").glob("*/SKILL.md")) or any((folder / "commands").rglob("*.md"))
    return "counter" if found or listed.keys() & {"skills", "commands"} else ""


def plugin_use(name: str, usage: Usage) -> Use:
    """Everything Claude Code recorded under the plugin's name. Its own plugin counter is noise, so it's ignored."""
    server = f"plugin_{server_key(name)}_"
    uses: Iterable[Use] = [
        *(u for key, u in usage.skills.items() if key.startswith(f"{name}:")),
        *(u for key, u in usage.agents.items() if key.startswith(f"{name}:")),
        *(u for key, u in usage.servers.items() if key.startswith(server)),
    ]
    return Use(sum(u.count for u in uses), max((u.last for u in uses if u.last), default=None))


def _install(env: Env, plugin_id: str, row: dict[str, Any], no_cli: bool) -> Item:
    try:
        scope = Scope({"managed": "enterprise"}.get(row.get("scope"), row.get("scope")))
    except ValueError:
        scope = Scope.NONE
    project = Path(row["projectPath"]) if isinstance(row.get("projectPath"), str) else None
    missing = is_missing(project) if project else False
    item = Item(
        id=f"plugin:{scope}:{plugin_id}:{project or '-'}",
        kind=Kind.PLUGIN,
        name=env.short(project) if project else "all projects",
        scope=scope,
        path=Path(str(row.get("installPath") or "/nonexistent")),
        project=project,
        added=parse_time(row.get("installedAt")),
        state="" if missing else "on" if is_on(env, plugin_id, project) else "off",
        extra={"plugin_id": plugin_id, "version": str(row.get("version") or ""), "stale": missing is True},
    )
    if no_cli:
        item.lock = NOT_FOUND
    elif missing is None:
        item.lock = UNREACHABLE
    elif scope not in (Scope.USER, Scope.LOCAL, Scope.PROJECT):
        item.lock = "set by your organisation" if scope is Scope.ENTERPRISE else "unknown kind of install"
    elif scope is Scope.PROJECT and not missing:
        item.lock = SHARED
        item.extra["command"] = f"cd {shlex.quote(str(project))} && claude plugin uninstall {plugin_id} --scope project"
    return item


def sum_up(item: Item) -> None:
    """What a plugin's row says about its installs."""
    installs = item.children
    locks = [i.lock for i in installs]
    item.lock = None if None in locks else locks[0]
    item.scope = next((s for s in _WIDEST if any(i.scope is s for i in installs)), Scope.NONE)
    item.state = "on" if any(i.state == "on" for i in installs) else "off" if any(i.state for i in installs) else ""


def group_missing(env: Env, items: list[Item]) -> list[Item]:
    """Puts all installs whose project folder is gone together, so they can be cleaned in one go."""
    gone = Item("plugin:missing-folders", Kind.PLUGIN, "Installs in missing folders", extra={"missing_folders": True})
    gone.what = "Records of plugins in project folders that no longer exist. They cost nothing"
    rows = []
    for item in items:
        moved = []
        for install in item.children:
            if install.extra["stale"]:
                if install.project.is_relative_to(env.home) and install.project != env.home:
                    moved.append(install)
                elif install.lock is None:
                    install.lock = "its missing folder isn't inside your home folder"
        for install in moved:
            install.name = f"{item.name} in {install.name}"
        gone.children += moved
        item.children = [i for i in item.children if i not in moved]
        if item.children:
            sum_up(item)
        if moved:
            item.labels.append(f"{len(moved)} install{'s' if len(moved) > 1 else ''} in a missing folder")
        if item.children or not moved:
            rows.append(item)
    if gone.children:
        locks = [i.lock for i in gone.children]
        gone.lock = None if None in locks else locks[0]
        rows.append(gone)
    return rows


def _plugin(env: Env, plugin_id: str, rows: list[dict[str, Any]], usage: Usage, no_cli: bool) -> Item:
    installs = [_install(env, plugin_id, row, no_cli) for row in rows]
    name, _, market = plugin_id.partition("@")
    folder = next((i.path for i in installs if i.path.is_dir()), installs[0].path)
    servers, listed = plugin_servers(folder), dict_or_empty(folder / ".claude-plugin/plugin.json")
    dates: list[datetime] = [i.added for i in installs if i.added]
    item = Item(
        id=f"plugin:{plugin_id}",
        kind=Kind.PLUGIN,
        name=clean(name),
        path=folder,
        source=clean(market),
        added=min(dates, default=None),
        use=plugin_use(name, usage),
        what=clean(str(listed.get("description") or "")),
        children=installs,
        extra={
            "plugin_id": plugin_id,
            "version": installs[0].extra["version"],
            "has_hooks": bool(listed.get("hooks")) or (folder / "hooks/hooks.json").exists(),
            "servers": servers,
            "leaves": _leaves(folder, servers),
            "installs": len(installs),
        },
    )
    item.extra["has_mcp"] = bool(item.extra["servers"])
    sum_up(item)
    others = sum(1 for i in installs if i.project and not i.extra["stale"])
    if item.scope is Scope.USER and others:
        item.labels.append(f"also installed in {others} project{'s' if others > 1 else ''}")
    return item


def _marketplaces(env: Env, plugins: Iterable[str], no_cli: bool) -> list[Item]:
    used = {p.partition("@")[2] for p in plugins}
    items = []
    for name, row in sorted(dict_or_empty(env.claude_dir / "plugins/known_marketplaces.json").items()):
        source = row.get("source") if isinstance(row, dict) else None
        source = source if isinstance(source, dict) else {}
        origin = str(source.get("repo") or source.get("url") or source.get("path") or "")
        if name in used or name == "claude-plugins-official" or origin.startswith("anthropics/"):
            continue
        items.append(
            Item(
                id=f"marketplace:{name}",
                kind=Kind.MARKETPLACE,
                name=clean(name),
                scope=Scope.USER,
                source=clean(re.sub(r"//[^/@]*@", "//", origin)),  # an address can hold a password
                what="A plugin marketplace. Nothing is installed from it",
                lock=NOT_FOUND if no_cli else None,
            )
        )
    return items


def scan_plugins(env: Env, usage: Usage, cli: ClaudeCli) -> list[Item]:
    """One item per plugin, with a child per install. Raises Unreadable when the list of installs can't be read."""
    no_cli = not cli.available
    rows = {k: v for k, v in installed(env).items() if v}
    items = [_plugin(env, plugin_id, installs, usage, no_cli) for plugin_id, installs in sorted(rows.items())]
    for row in cli.plugin_list():
        if row.get("scope") == "synced":
            name = row["id"].partition("@")[0]
            place = row.get("installPath")
            folder = Path(place) if isinstance(place, str) and place else None
            items.append(
                Item(
                    id=f"plugin:claude.ai:{name}",
                    kind=Kind.PLUGIN,
                    name=clean(name),
                    scope=Scope.CLAUDE_AI,
                    path=folder,
                    use=None if place == "" else plugin_use(name, usage),
                    what=clean(str(row.get("summary") or "")),
                    lock=SYNCED,
                    state="on" if row.get("enabled", True) else "off",
                    extra={
                        "plugin_id": row["id"],
                        "version": str(row.get("version") or ""),
                        "servers": plugin_servers(folder) if folder else [],
                        "not_loaded": place == "",
                    },
                )
            )
    names = Counter(i.name for i in items if not i.extra.get("not_loaded"))
    for item in items:
        if item.extra.get("not_loaded"):
            why = f", because your own {item.name} plugin is used instead" if names[item.name] else ""
            item.labels.append(f"not loaded{why}")
        elif names[item.name] > 1:
            item.labels.append(f"uses are counted together with the other {item.name}")
    return items + _marketplaces(env, rows, no_cli)
