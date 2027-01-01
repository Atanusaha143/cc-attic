"""The whole list: every scanner's result, with marks, labels and suggestions."""

from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from collections.abc import Callable, Container, Iterable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from cc_attic.claude_cli import ClaudeCli
from cc_attic.env import Env
from cc_attic.facts import leftover_size
from cc_attic.files import Unreadable, disk_size
from cc_attic.gitinfo import Owned, difference
from cc_attic.model import Item, Kind, Scope, Sign, Use
from cc_attic.scan.data import scan_data
from cc_attic.scan.mcp import scan_mcp
from cc_attic.scan.parts import Group, files_inside, project_parts
from cc_attic.scan.plugins import group_missing, scan_plugins, sum_up
from cc_attic.scan.projects import runs_from, scan_projects, setup_needs
from cc_attic.scan.skills import scan_skills
from cc_attic.signs import add_signs
from cc_attic.store import Store
from cc_attic.suggest import suggest, whole_project
from cc_attic.usage import Usage, scan_usage

HAS_USE = (Kind.SKILL, Kind.AGENT, Kind.COMMAND, Kind.PLUGIN, Kind.MCP)


@dataclass
class Inventory:
    items: list[Item]
    usage: Usage
    errors: list[str]
    now: datetime
    settings: dict[str, Any] = field(default_factory=dict)


def judge(inv: Inventory, item: Item) -> None:
    item.suggested, item.reason = suggest(item, inv.usage.since, inv.settings, inv.now)
    if item.kind is Kind.PROJECT:
        item.extra["only_parts"] = item.suggested and not whole_project(item, inv.settings, inv.now)


def drop(inv: Inventory, gone: Container[str]) -> None:
    """Takes away what was moved, so that the list is right without looking at everything again."""
    folders = {i.path for i in inv.items if i.kind is Kind.PROJECT and i.id in gone}
    left = []
    for item in inv.items:
        if item.id in gone or (item.project in folders and item.kind is not Kind.PLUGIN):
            continue
        if any(c.id in gone for c in item.children):
            item.children = [c for c in item.children if c.id not in gone]
            if not item.children:
                continue
            sum_up(item)
        if item.kind is Kind.PROJECT:
            item.extra["unused"] = [i for i in item.extra.get("unused", ()) if i.id not in gone]
            judge(inv, item)
        left.append(item)
    inv.items = left


def judge_files(inv: Inventory, project: Item, items: Iterable[Item]) -> None:
    for item in items:
        if item.kind in (Kind.DOC, Kind.OUTPUT) and not project.kept:
            item.extra["unread"] = bool(inv.usage.errors)
            judge(inv, item)


def look_inside(inv: Inventory, env: Env, project: Item, store: Store) -> list[Group]:
    """Everything in a project, with what looks unused in it."""
    groups = project_parts(env, inv.usage, project, store)
    judge_files(inv, project, [i for g in groups for i in g.items])
    return groups


def _unused_inside(inv: Inventory, project: Item, store: Store) -> list[Item]:
    items = files_inside(inv.usage, project, store)
    judge_files(inv, project, items)
    return [i for i in items if i.suggested]


def _order(item: Item) -> tuple[bool, int, str]:
    return not item.suggested, -(leftover_size(item) if item.suggested else item.size or 0), item.name.lower()


def _some(names: Sequence[str]) -> str:
    return ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")


def _label_skills(items: Iterable[Item], plugins: Iterable[Item], recent: datetime) -> None:
    skills = [i for i in items if i.kind is Kind.SKILL]
    by_name = {i.name: i for i in skills if i.scope is Scope.USER}
    in_plugins: dict[str, list[str]] = defaultdict(list)
    for plugin in plugins:
        for path in sorted((plugin.path / "skills").glob("*/SKILL.md")) if plugin.path else ():
            in_plugins[path.parent.name].append(plugin.name)
    same_text: dict[str, list[Item]] = defaultdict(list)
    for item in skills:
        members = item.extra["pack_members"]
        if members:
            used = [by_name[m].use for m in members if m in by_name]
            item.extra["members_in_use"] = sum(1 for u in used if u and u.last and u.last > recent)
            item.labels.append(f"{len(members)} skills")
        if item.extra["edited"]:
            item.labels.append("edited after it was installed")
        if names := item.extra["mentioned_by"]:
            item.labels.append(f"mentioned by {_some(names)}")
        if plugin := in_plugins.get(item.name):
            item.labels.append(f"also in the {_some(plugin)} plugin")
        if not item.extra["is_link"]:
            try:
                same_text[hashlib.sha256((item.path / "SKILL.md").read_bytes()).hexdigest()].append(item)
            except OSError:
                continue
    for group in same_text.values():
        for item in group:
            if others := sorted({i.name for i in group if i.name != item.name}):
                item.labels.append(f"same text as {_some(others)}")


def _project_facts(env: Env, projects: Sequence[Item], old: datetime) -> None:
    """What runs from each project, and its tool output that isn't in git. Raises Unreadable."""
    needs = setup_needs(env, [p.path for p in projects])
    by_path = {p.path: p for p in projects}
    for item in projects:
        item.extra["runs"] = runs_from(env, item.path, needs)
        copies = [by_path[c].extra["repo"] for c in item.extra["copies"]]
        item.extra["copies_say"] = [f"{env.short(c.root)} {difference(item.extra['repo'], c)}" for c in copies]
        output = item.extra["output"]
        if any(changed and changed < old for _, changed in output):
            owned = Owned(item.path)
            item.extra["output"] = [(path, changed) for path, changed in output if owned.lock(path) is None]


def _remember(store: Store, items: Iterable[Item], since: datetime | None, now: datetime) -> None:
    """Claude Code forgets old chats. This app doesn't forget when something was last used."""
    for item in items:
        if item.kind in (*HAS_USE, Kind.PROJECT):
            seen = item.use.last if item.use else None
            last = store.saw_use(item.id, seen if seen and seen <= now else None, since)
            if last and (seen is None or last > seen):
                uses = item.use.count if item.use else 0
                item.use = Use(uses if item.kind is Kind.PROJECT else max(1, uses), last)
                item.signs.append(Sign("Seen earlier by cc-attic", last))
        if item.kind is Kind.MCP:
            item.extra["first_seen"] = store.first_seen(item.id, now)
    store.save_seen()


def apply_marks(store: Store, item: Item) -> None:
    item.kept, item.note = store.mark_for(item.id, item.extra.get("identity"))
    found = item.extra.setdefault("found_what", (item.what, item.what_from_prompt))
    item.what, item.what_from_prompt = (item.note, False) if item.note else found
    if item.kind is Kind.PROJECT and item.path:
        item.extra["kept_inside"] = store.kept_inside(item.path, {s.id for s in item.extra["sessions"]})


def _unique(items: Iterable[Item]) -> None:
    """Two files can hold an agent with the same name. Each still needs its own id."""
    seen: Counter[str] = Counter()
    for item in items:
        seen[item.id] += 1
        if seen[item.id] > 1:
            item.id += f"#{seen[item.id]}"


def scan(env: Env, store: Store, now: datetime, say: Callable[[str], None] = lambda text: None) -> Inventory:
    """Everything except what takes long: sizes and the cost of plugins. Those come from fill()."""
    say("Reading your chats")
    settings = dict(store.settings)
    usage = scan_usage(env, terminal=settings["terminal_history"] == "yes")
    inv = Inventory([], usage, list(usage.errors), now, settings)

    def part(what: str, read: Callable[[], list[Item]]) -> list[Item] | None:
        try:
            return read()
        except Unreadable as error:
            inv.errors.append(f"couldn't read {what} ({error})")
        except Exception as error:  # a changed file format must never stop the rest
            inv.errors.append(f"couldn't read {what} ({type(error).__name__})")
        return None

    cli = ClaudeCli(env)
    say("Looking at your projects, skills and plugins")
    stored = "Claude Code's stored data"
    with ThreadPoolExecutor(4) as pool:
        plugins_later = pool.submit(part, "plugins", lambda: group_missing(env, scan_plugins(env, usage, cli)))
        projects = part("projects", lambda: scan_projects(env, usage, settings))
        folders = [p.path for p in projects or ()]
        skills_later = pool.submit(part, "skills", lambda: scan_skills(env, usage, folders))
        data_later = pool.submit(part, stored, lambda: scan_data(env, usage, projects or [], settings, now))
        plugins, skills, data = (later.result() or [] for later in (plugins_later, skills_later, data_later))
    servers = part("MCP servers", lambda: scan_mcp(env, usage, plugins, folders)) or []

    unsure = [*data] if projects is None else []  # without projects, a moved one looks like it is gone
    if projects:
        old = now - timedelta(days=settings["output_days"])
        if part("what runs from your projects", lambda: _project_facts(env, projects, old) or []) is None:
            unsure += projects
    everything = [*skills, *plugins, *servers, *(projects or ()), *data]
    used = [*skills, *plugins, *servers]
    if part("some signs of use", lambda: add_signs(env, usage, projects or [], used) or []) is None:
        unsure = everything
    part("skill labels", lambda: _label_skills(skills, plugins, now - timedelta(days=settings["skill_days"])) or [])
    if usage.errors:
        unsure = everything
    for item in unsure:
        item.extra["unread"] = True
    _unique(everything)
    _remember(store, everything, None if unsure else usage.since, now)
    for item in everything:
        for one in (item, *item.children):
            apply_marks(store, one)
        judge(inv, item)
    inv.items = sorted(everything, key=_order)
    return inv


def _size(item: Item, stop: Callable[[], bool]) -> int | None:
    paths: list[Path] = item.extra.get("paths") or ([item.path] if item.path else [])
    sizes = [disk_size(p, stop) for p in paths]
    return None if not sizes or None in sizes else sum(sizes)


def _cost(item: Item, cli: ClaudeCli) -> int | None:
    """Claude Code only knows a plugin's cost from inside a folder where it is installed."""
    if item.state == "off":
        return 0
    places = sorted((c for c in item.children if not c.extra.get("stale")), key=lambda c: c.project is not None)
    for install in places[:2] or [item]:
        cost = cli.plugin_cost(item.extra["plugin_id"], item.extra.get("version", ""), install.project)
        if cost is not None:
            return cost
    return None


def fill(
    inv: Inventory,
    env: Env,
    store: Store,
    cli: ClaudeCli,
    ready: Callable[[Item], None],
    stop: Callable[[], bool],
) -> None:
    """Works out sizes and plugin costs. Calls `ready` in this thread for each item that is complete."""

    def work(item: Item) -> tuple[int | None, int | None, list[Item]]:
        if stop():
            return None, None, []
        unused = _unused_inside(inv, item, store) if item.kind is Kind.PROJECT else []
        size = item.size if item.size is not None else _size(item, stop)
        costly = item.kind is Kind.PLUGIN and "plugin_id" in item.extra
        return size, _cost(item, cli) if costly else item.cost, unused

    pool = ThreadPoolExecutor(6)
    try:
        waiting: dict[Future[tuple[int | None, int | None, list[Item]]], Item] = {
            pool.submit(work, i): i for i in inv.items
        }
        for done in as_completed(waiting):
            if stop():
                return
            item = waiting[done]
            item.size, item.cost, unused = done.result()
            if item.kind is Kind.PLUGIN and "plugin_id" in item.extra:
                unknown = "unknown" if item.cost is None else ""
                item.cost_note = unknown or ("+ MCP" if item.extra.get("servers") and item.state != "off" else "")
            if len(item.children) == 1:
                item.children[0].size = item.size
            item.extra["filled"] = True
            item.extra["unused"] = unused
            judge(inv, item)
            ready(item)
    finally:
        pool.shutdown(cancel_futures=True)
    inv.items = sorted(inv.items, key=_order)  # a new list, because the app may be reading the old one
