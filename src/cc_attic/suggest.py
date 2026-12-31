"""Decides what is probably no longer needed, and says why. Only looks at the item it is given."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from cc_attic.model import Item, Kind, Scope
from cc_attic.scan.projects import Missing

Verdict = tuple[bool, str]


def _days(since: datetime | None, now: datetime) -> int | None:
    return None if since is None else int((now - since).total_seconds() // 86400)


def _plural(number: int, one: str) -> str:
    return f"{number} {one}" if number == 1 else f"{number} {one}s"


def suggest(item: Item, since: datetime | None, settings: Mapping[str, Any], now: datetime) -> Verdict:
    """Whether to suggest an item, and the reason to show. `since` is how far back the records go."""
    if item.extra.get("unread"):
        return False, "some records couldn't be read, so this can't be judged"
    if item.kept:
        return False, "kept by you"
    rule = _RULES.get(item.kind)
    if item.lock or rule is None:
        return False, item.reason
    return rule(item, _days(since, now), settings, now)


def _skill(item: Item, records: int | None, settings: Mapping[str, Any], now: datetime) -> Verdict:
    members, busy = item.extra.get("pack_members") or [], item.extra.get("members_in_use", 0)
    if busy:
        return False, f"{busy} of its {_plural(len(members), 'skill')} {'is' if busy == 1 else 'are'} in use"
    limit = settings["skill_days"]
    last, age = _days(item.use.last if item.use else None, now), _days(item.added, now)
    if last is not None and last < limit:
        return False, ""
    if age is None or age < settings["min_age_days"]:
        return False, ""
    # Claude Code counts skill use separately. For the others there are only the chats, which may be too recent.
    if item.kind is not Kind.SKILL and last is None and (records is None or records < limit):
        return False, f"no use in the last {_plural(records or 0, 'day')} of records"
    if last is not None:
        return True, f"last used {last} days ago"
    return True, f"no use recorded for any of its {len(members)} skills" if members else "no use recorded"


def _plugin(item: Item, records: int | None, settings: Mapping[str, Any], now: datetime) -> Verdict:
    if item.extra.get("missing_folders"):
        return True, "the project folders they were installed in are gone"
    if item.state == "off":
        return False, "off"
    window = min(records or 0, settings["skill_days"])
    last, age = _days(item.use.last if item.use else None, now), _days(item.added, now)
    uses = item.use.count if item.use and last is not None and last < settings["skill_days"] else 0
    cost = item.cost or 0
    costly = cost > settings["plugin_tokens"]
    if uses >= settings["plugin_min_uses"] or (uses and not costly):
        return False, ""
    if not uses and item.extra.get("has_hooks") and not costly:
        return False, "can't tell, runs by itself"
    if (records or 0) < settings["plugin_days"]:
        return False, f"no use in the last {_plural(records or 0, 'day')} of records" if not uses else ""
    if age is None or age < settings["plugin_days"]:
        return False, ""
    where = "each" if item.scope in (Scope.LOCAL, Scope.PROJECT) else "every"
    reason = f"{_plural(uses, 'use') if uses else 'no use'} in {window} days"
    reason += f", {cost:,} tokens in {where} session" if cost else ""
    return True, reason + (". Its hook also runs by itself" if item.extra.get("has_hooks") else "")


def _mcp(item: Item, records: int | None, settings: Mapping[str, Any], now: datetime) -> Verdict:
    last = _days(item.use.last if item.use else None, now)
    if last is not None:
        return (True, f"last used {last} days ago") if last >= settings["skill_days"] else (False, "")
    if (records or 0) < settings["mcp_days"]:
        return False, f"no use in the last {_plural(records or 0, 'day')} of records"
    known = _days(item.extra.get("first_seen"), now) or 0
    if known < settings["mcp_days"]:
        return False, f"no use in {records} days, but it may be new. Known here for {_plural(known, 'day')}"
    return True, f"no use in {min(known, records or 0)} days"


def _project(item: Item, records: int | None, settings: Mapping[str, Any], now: datetime) -> Verdict:
    last = _days(item.use.last if item.use else None, now)
    unused = last is not None and last >= settings["project_days"]
    if unused:
        found = item.extra.get("repo")
        if item.extra.get("runs"):
            blocked = item.extra["runs"][0]
        elif found and (found.is_worktree or found.linked):
            blocked = "it is a git worktree" if found.is_worktree else "it has git worktrees"
        else:
            blocked = "it holds other projects" if item.extra.get("holds_projects") else ""
        if not blocked:
            return True, f"not used for {last} days"
    old = [
        d for _, changed in item.extra.get("output", ()) if (d := _days(changed, now) or 0) >= settings["output_days"]
    ]
    if old:
        return True, f"has tool output that hasn't changed for {min(old)} days"
    return False, f"not used for {last} days, but {blocked}" if unused else ""


def _job(item: Item, records: int | None, settings: Mapping[str, Any], now: datetime) -> Verdict:
    last = _days(item.use.last if item.use else None, now)
    if item.extra.get("pinned"):
        return False, "pinned"
    old = last is not None and last >= settings["data_days"]
    return old, item.reason or (f"not changed for {last} days" if old else "")


def _orphan(item: Item, records: int | None, settings: Mapping[str, Any], now: datetime) -> Verdict:
    return {
        Missing.GONE: (True, "its project folder is gone"),
        Missing.MOVED: (False, "its project looks moved"),
        Missing.CANT_TELL: (False, "can't tell what happened to this project"),
    }[item.extra["state"]]


_RULES: dict[Kind, Callable[[Item, int | None, Mapping[str, Any], datetime], Verdict]] = {
    Kind.SKILL: _skill,
    Kind.AGENT: _skill,
    Kind.COMMAND: _skill,
    Kind.PLUGIN: _plugin,
    Kind.MCP: _mcp,
    Kind.PROJECT: _project,
    Kind.JOB: _job,
    Kind.ORPHAN_CHATS: _orphan,
    Kind.MARKETPLACE: lambda item, *_: (True, "nothing is installed from it"),
    Kind.VERSION: lambda item, *_: (True, "a newer version is in use"),
    Kind.CACHE: lambda item, _, settings, __: (True, f"older than {settings['data_days']} days"),
}
