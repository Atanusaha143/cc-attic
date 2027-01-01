"""The same list as the app, as text or JSON."""

from __future__ import annotations

import json
from itertools import groupby
from typing import Any

from cc_attic.env import Env
from cc_attic.facts import plural
from cc_attic.files import clean
from cc_attic.inventory import HAS_USE, Inventory
from cc_attic.model import Item, Kind, Scope
from cc_attic.words import ago, day, size_text

KINDS = {
    Kind.SKILL: "Skills",
    Kind.AGENT: "Agents",
    Kind.COMMAND: "Commands",
    Kind.PLUGIN: "Plugins",
    Kind.MARKETPLACE: "Marketplaces",
    Kind.MCP: "MCP servers",
    Kind.PROJECT: "Projects",
    Kind.ORPHAN_CHATS: "Chats of missing projects",
    Kind.JOB: "Background jobs",
    Kind.VERSION: "Claude Code versions",
    Kind.CACHE: "Stored data",
    Kind.MEMORY: "Memory left behind",
}
SCOPES = {
    Scope.ENTERPRISE: "Set by your organisation",
    Scope.USER: "User, in every project",
    Scope.PROJECT: "Project, for everyone who uses it",
    Scope.LOCAL: "Local, only you in one project",
    Scope.CLAUDE_AI: "From your claude.ai account",
    Scope.NONE: "",
}


def _what(item: Item, include_prompts: bool) -> str:
    return item.what if include_prompts or not item.what_from_prompt else ""


def _row(item: Item, include_prompts: bool) -> dict[str, Any]:
    return {
        "id": item.id,
        "kind": item.kind,
        "scope": item.scope,
        "name": item.name,
        "path": str(item.path) if item.path else None,
        "project": str(item.project) if item.project else None,
        "source": item.source,
        "size": item.size,
        "last_used": item.use.last.isoformat() if item.use and item.use.last else None,
        "uses": item.use.count if item.use else 0,
        "signs": [{"what": s.what, "last": s.last.isoformat() if s.last else None} for s in item.signs],
        "suggested": item.suggested,
        "reason": item.reason,
        "lock": item.lock,
        "labels": item.labels,
        "cost": item.cost,
        "state": item.state,
        "what": _what(item, include_prompts),
    }


def _name(item: Item, env: Env) -> str:
    if item.kind is Kind.PROJECT and item.path:
        return clean(env.short(item.path))
    where = f" in {env.short(item.project)}" if item.project and item.scope in (Scope.PROJECT, Scope.LOCAL) else ""
    return clean(item.name + where)


def _status(item: Item, inv: Inventory) -> str:
    """Why it's suggested, or else when it was last used."""
    if item.reason:
        return item.reason
    if last := ago(item.use.last if item.use else None, inv.now):
        return f"{'changed' if item.kind in (Kind.JOB, Kind.CACHE) else 'used'} {last}"
    return "no use recorded" if item.kind in HAS_USE else ""


def _lines(item: Item, env: Env, inv: Inventory, include_prompts: bool) -> list[str]:
    tokens = f"{item.cost:,} tokens" if item.cost and item.kind is Kind.PLUGIN else ""
    facts = [f"{tokens} in every session"] if tokens and tokens not in item.reason else []
    facts += [f"{len(item.children)} installs"] if len(item.children) > 1 else []
    facts += ["off"] if item.state == "off" and item.reason != "off" else []
    facts += item.labels + ([f"locked: {item.lock}"] if item.lock else [])
    name = clean(_name(item, env), 58)
    size = "link" if item.extra.get("is_link") else size_text(item.size)
    first = f"  {'*' if item.suggested else ' '} {name:<58} {size:>7}  {_status(item, inv)}".rstrip()
    more = [clean(_what(item, include_prompts), 100), clean("; ".join(facts), 160)]
    return [first, *(f"      {line}" for line in more if line)]


def render(inv: Inventory, env: Env, *, as_json: bool, kind: str | None, suggested: bool, include_prompts: bool) -> str:
    items = [i for i in inv.items if (not kind or i.kind == kind) and (i.suggested or not suggested)]
    if as_json:
        return json.dumps([_row(i, include_prompts) for i in items], indent=2)
    kinds, scopes = list(KINDS), list(SCOPES)
    suggestions = sum(i.suggested for i in items)
    out = [f"{plural(len(items), 'item')}, {suggestions} suggested (marked *)" if items else "Nothing found"]
    if inv.usage.since:
        out[0] += f". Records of use go back to {day(inv.usage.since, inv.now)}"
    # sorted() keeps the order inside each group: suggested first, then the largest
    in_order = sorted(items, key=lambda i: (kinds.index(i.kind), scopes.index(i.scope)))
    for group, members in groupby(in_order, key=lambda i: i.kind):
        found = list(members)
        size = sum(i.size or 0 for i in found)
        out += ["", f"{KINDS[group]}: {len(found)}" + (f", {size_text(size)}" if size else "")]
        for scope, ones in groupby(found, key=lambda i: i.scope):
            out += [f" {SCOPES[scope]}"] if SCOPES[scope] else []
            out += [line for i in ones for line in _lines(i, env, inv, include_prompts)]
    if inv.errors:
        out += ["", "Couldn't read everything:", *(f"  {clean(e)}" for e in inv.errors)]
    return "\n".join(out)
