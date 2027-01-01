"""Decides what is probably no longer needed, and says why. Only looks at the item it is given."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from cc_attic.model import Item, Kind, Scope
from cc_attic.scan.projects import Missing

Verdict = tuple[bool, str]
_NEEDED = ("readme.md", "agents.md", "skill.md")  # read by people and tools without leaving a trace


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
    if rule is None or (item.lock and item.kind is not Kind.PROJECT):  # files in a locked project can still go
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
    leaves, hooks = item.extra.get("leaves", "chats"), item.extra.get("has_hooks")
    window = settings["skill_days"] if leaves == "counter" else min(records or 0, settings["skill_days"])
    last, age = _days(item.use.last if item.use else None, now), _days(item.added, now)
    uses = item.use.count if item.use and last is not None and last < settings["skill_days"] else 0
    cost = item.cost or 0
    costly = cost > settings["plugin_tokens"]
    if uses >= settings["plugin_min_uses"] or (uses and not costly):
        return False, ""
    if not leaves and not costly:
        return False, "can't tell, runs by itself" if hooks else "can't tell, it leaves no record of use"
    where = "each" if item.scope in (Scope.LOCAL, Scope.PROJECT) else "every"
    costs = f", {cost:,} tokens in {where} session" if cost else ""
    if leaves != "counter" and (records or 0) < settings["plugin_days"]:
        found = f"{_plural(uses, 'use')}" if uses else "no use"
        return False, f"{found} in the last {_plural(records or 0, 'day')} of records" + (costs if uses else "")
    if age is None or age < settings["plugin_days"]:
        return False, ""
    if uses:
        reason = f"{_plural(uses, 'use')} in {window} days"
    elif last is not None:
        reason = f"last used {last} days ago"
    else:
        reason = "no use recorded" if leaves == "counter" else f"no use in {window} days"
    return True, reason + costs + (". Its hook also runs by itself" if hooks else "")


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


def whole_project(item: Item, settings: Mapping[str, Any], now: datetime) -> bool:
    """Whether the project itself is unused, and not only some files in it."""
    last = _days(item.use.last if item.use else None, now)
    return last is not None and last >= settings["project_days"] and not _blocked(item)


def _blocked(item: Item) -> str:
    """Why an unused project should stay."""
    found = item.extra.get("repo")
    if item.extra.get("runs"):
        return str(item.extra["runs"][0])
    if found and (found.is_worktree or found.linked):
        return "it is a git worktree" if found.is_worktree else "it has git worktrees"
    return "it holds other projects" if item.extra.get("holds_projects") else ""


def _project(item: Item, records: int | None, settings: Mapping[str, Any], now: datetime) -> Verdict:
    last = _days(item.use.last if item.use else None, now)
    if whole_project(item, settings, now):
        return True, f"not used for {last} days"
    unused = item.extra.get("unused")  # known a little later, and without what is kept or in git
    if unused is None:
        dates = [changed for _, changed in item.extra.get("output", ())]
    else:
        dates = [i.added for i in unused if i.kind is Kind.OUTPUT]
    old = [d for changed in dates if (d := _days(changed, now) or 0) >= settings["output_days"]]
    parts = [f"tool output that hasn't changed for {min(old)} days"] if old else []
    if documents := sum(i.kind is Kind.DOC for i in unused or ()):
        parts.append(f"{_plural(documents, 'document')} not used for {settings['doc_days']} days or more")
    if parts:
        return True, f"has {' and '.join(parts)}"
    old_project = last is not None and last >= settings["project_days"]
    return False, f"not used for {last} days, but {_blocked(item)}" if old_project else ""


def _document(item: Item, records: int | None, settings: Mapping[str, Any], now: datetime) -> Verdict:
    if item.extra.get("unknown"):
        return False, "can't tell whether Claude made it"
    last = _days(item.use.last if item.use else item.added, now)
    if last is None or last < settings["doc_days"] or item.name.lower() in _NEEDED:
        return False, ""
    if any(s.last for s in item.signs if s.since):
        return True, f"not changed or opened for {last} days"
    return (
        True,
        f"not changed for {last} days, and not opened by Claude in the {_plural(records or 0, 'day')} on record",
    )


def _output(item: Item, records: int | None, settings: Mapping[str, Any], now: datetime) -> Verdict:
    last = _days(item.added, now)
    old = last is not None and last >= settings["output_days"]
    return old, f"not changed for {last} days" if old else ""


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
    Kind.DOC: _document,
    Kind.OUTPUT: _output,
    Kind.JOB: _job,
    Kind.ORPHAN_CHATS: _orphan,
    Kind.MARKETPLACE: lambda item, *_: (True, "nothing is installed from it"),
    Kind.VERSION: lambda item, *_: (True, "a newer version is in use"),
    Kind.CACHE: lambda item, _, settings, __: (True, f"older than {settings['data_days']} days"),
}
