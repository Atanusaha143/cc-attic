"""MCP servers. Their settings often hold secrets, so nothing from them is kept except a fingerprint."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from cc_attic.env import Env
from cc_attic.files import clean, dict_or_empty, is_missing, read_dict
from cc_attic.gitinfo import is_worktree
from cc_attic.model import Item, Kind, Scope
from cc_attic.scan.plugins import SHARED, UNREACHABLE
from cc_attic.scan.skills import MANAGED, SYNCED
from cc_attic.usage import Usage, server_key

_CONNECTOR = "claude.ai "


def fingerprint(config: Any) -> str:
    """The same for two entries that start or contact the same server. Never shown."""
    if not isinstance(config, dict):
        return ""
    if isinstance(config.get("url"), str):
        facts = [config["url"].partition("?")[0].rstrip("/")]
    elif config.get("command"):
        facts = [config["command"], config.get("args") or []]
    else:
        return ""
    return hashlib.sha256(json.dumps(facts, sort_keys=True).encode()).hexdigest()


def _what(config: Any) -> str:
    if isinstance(config, dict) and isinstance(config.get("url"), str):
        return "Connects to a server over the web"
    command = config.get("command") if isinstance(config, dict) else None
    if isinstance(command, str) and re.fullmatch(r"[\w./@-]+", command):  # anything longer may hold a secret
        return f"Runs {Path(command).name}"
    return "Runs a program on this computer"


def _servers(found: Any) -> dict[str, Any]:
    servers = found.get("mcpServers") if isinstance(found, dict) else None
    return servers if isinstance(servers, dict) else {}


def _plain(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower().removeprefix(_CONNECTOR))


def _items(servers: dict[str, Any], scope: Scope, project: Path | None, usage: Usage, lock: str | None) -> list[Item]:
    return [
        Item(
            id=f"mcp:{scope}:{project or '-'}:{name}",
            kind=Kind.MCP,
            name=clean(name),
            scope=scope,
            project=project,
            use=usage.servers.get(server_key(name)),
            what=_what(config),
            lock=lock,
            cost_note="unknown",
            extra={"fingerprint": fingerprint(config), "server": name},
        )
        for name, config in servers.items()
    ]


def _connectors(data: dict[str, Any], usage: Usage) -> list[Item]:
    names = data.get("claudeAiMcpEverConnected")
    return [
        Item(
            id=f"mcp:{Scope.CLAUDE_AI}:-:{name}",
            kind=Kind.MCP,
            name=clean(name.removeprefix(_CONNECTOR)),
            scope=Scope.CLAUDE_AI,
            use=usage.servers.get(server_key(name)),
            what="A connector you have connected at some point. It may already be gone",
            lock=SYNCED,
            cost_note="unknown",
            extra={"fingerprint": "", "server": name},
        )
        for name in (names if isinstance(names, list) else [])
        if isinstance(name, str)
    ]


def _label(items: list[Item], plugins: Sequence[Item]) -> None:
    own = [i for i in items if i.scope is not Scope.CLAUDE_AI]
    same: dict[str, list[Item]] = defaultdict(list)
    names: dict[str, list[Item]] = defaultdict(list)
    for item in own:
        names[item.name].append(item)
        if item.extra["fingerprint"]:
            same[item.extra["fingerprint"]].append(item)
    connectors = {_plain(i.name): i for i in items if i.scope is Scope.CLAUDE_AI}
    in_plugin: dict[str, list[Item]] = defaultdict(list)
    for plugin in plugins:
        for name in {_plain(s) for s in plugin.extra.get("servers", ())}:
            in_plugin[name].append(plugin)
    for name, found in in_plugin.items():
        servers = [i for i in items if _plain(i.name) == name]
        for item in servers:
            item.labels += [f"also in the {p} plugin" for p in sorted({p.name for p in found})]
        kind = {Scope.CLAUDE_AI: "claude.ai connector"}
        same_tools = [f"the {kind.get(i.scope, 'server')} {i.name}" for i in servers]
        for plugin in found:
            others = [f"the {p.name} plugin" for p in found if p.name != plugin.name]
            said = (f"same tools as {other}" for other in dict.fromkeys(same_tools + others))
            plugin.labels += [label for label in said if label not in plugin.labels]
    for item in own:
        others = sorted({i.name for i in same.get(item.extra["fingerprint"], ()) if i.name != item.name})
        item.labels += [f"same server as {other}" for other in others]
        if len(names[item.name]) > 1:
            item.labels.append(f"uses are counted together with the other {item.name}")
        if connector := connectors.get(_plain(item.name)):
            item.labels.append("also a claude.ai connector")
            connector.labels.append(f"also set up as {item.name}")


def scan_mcp(env: Env, usage: Usage, plugins: Sequence[Item], projects: Sequence[Path]) -> list[Item]:
    """Every server on record. Reads files only: asking `claude mcp list` would start and contact them all."""
    data = read_dict(env.claude_json)
    items = _items(
        _servers(dict_or_empty(env.managed_dir / "managed-mcp.json")), Scope.ENTERPRISE, None, usage, MANAGED
    )
    items += _items(_servers(data), Scope.USER, None, usage, None)
    recorded = data.get("projects")
    for folder, entry in recorded.items() if isinstance(recorded, dict) else ():
        if servers := _servers(entry):
            missing = is_missing(Path(folder))
            lock = "its project folder is missing" if missing else UNREACHABLE if missing is None else None
            items += _items(servers, Scope.LOCAL, Path(folder), usage, lock)
    for project in projects:
        if not is_worktree(project):
            items += _items(_servers(dict_or_empty(project / ".mcp.json")), Scope.PROJECT, project, usage, SHARED)
    items += _connectors(data, usage)
    _label(items, plugins)
    return items
