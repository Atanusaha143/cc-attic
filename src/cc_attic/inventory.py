"""The whole list: every scanner's result, with marks, labels and suggestions."""

from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from cc_attic.claude_cli import ClaudeCli
from cc_attic.env import Env
from cc_attic.files import Unreadable, disk_size
from cc_attic.gitinfo import Owned
from cc_attic.model import Item, Kind, Scope, Use
from cc_attic.scan.data import scan_data
from cc_attic.scan.mcp import scan_mcp
from cc_attic.scan.parts import output_folders
from cc_attic.scan.plugins import group_missing, scan_plugins
from cc_attic.scan.projects import runs_from, scan_projects, setup_texts
from cc_attic.scan.skills import scan_skills
from cc_attic.store import Store
from cc_attic.suggest import suggest
from cc_attic.usage import Usage, scan_usage

HAS_USE = (Kind.SKILL, Kind.AGENT, Kind.COMMAND, Kind.PLUGIN, Kind.MCP)


@dataclass
class Inventory:
    items: list[Item]
    usage: Usage
    errors: list[str]
    now: datetime
    settings: dict[str, Any] = field(default_factory=dict)


def _judge(inv: Inventory, item: Item) -> None:
    item.suggested, item.reason = suggest(item, inv.usage.since, inv.settings, inv.now)


def _order(item: Item) -> tuple[bool, int, str]:
    return not item.suggested, -(item.size or 0), item.name.lower()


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
    setup = setup_texts(env)

    def look(item: Item) -> None:
        item.extra["runs"] = runs_from(env, item.path, setup)
        output = output_folders(item.path)
        if any(changed and changed < old for _, changed in output):
            owned = Owned(item.path)
            output = [(path, changed) for path, changed in output if owned.lock(path) is None]
        item.extra["output"] = output

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(look, projects))


def _remember(store: Store, items: Iterable[Item], now: datetime) -> None:
    """Claude Code forgets old chats. This app doesn't forget when something was last used."""
    for item in items:
        if item.kind in HAS_USE:
            last = store.saw_use(item.id, item.use.last if item.use else None)
            if last and (item.use is None or item.use.last != last):
                item.use = Use(max(1, item.use.count if item.use else 0), last)
        if item.kind is Kind.MCP:
            item.extra["first_seen"] = store.first_seen(item.id, now)
    store.save_seen()


def apply_marks(store: Store, item: Item) -> None:
    item.kept, item.note = store.mark_for(item.id, item.extra.get("identity"))
    if item.note:
        item.what, item.what_from_prompt = item.note, False


def _unique(items: Iterable[Item]) -> None:
    """Two files can hold an agent with the same name. Each still needs its own id."""
    seen: Counter[str] = Counter()
    for item in items:
        seen[item.id] += 1
        if seen[item.id] > 1:
            item.id += f"#{seen[item.id]}"


def scan(env: Env, store: Store, now: datetime) -> Inventory:
    """Everything except what takes long: sizes and the cost of plugins. Those come from fill()."""
    usage = scan_usage(env)
    settings = dict(store.settings)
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
    projects = part("projects", lambda: scan_projects(env, usage, settings))
    folders = [p.path for p in projects or ()]
    plugins = part("plugins", lambda: group_missing(env, scan_plugins(env, usage, cli))) or []
    skills = part("skills", lambda: scan_skills(env, usage, folders)) or []
    servers = part("MCP servers", lambda: scan_mcp(env, usage, plugins, folders)) or []
    data = part("Claude Code's stored data", lambda: scan_data(env, usage, projects or [], settings, now)) or []

    unsure = [*data] if projects is None else []  # without projects, a moved one looks like it is gone
    if projects:
        old = now - timedelta(days=settings["output_days"])
        if part("what runs from your projects", lambda: _project_facts(env, projects, old) or []) is None:
            unsure += projects
    everything = [*skills, *plugins, *servers, *(projects or ()), *data]
    part("skill labels", lambda: _label_skills(skills, plugins, now - timedelta(days=settings["skill_days"])) or [])
    if usage.errors:
        unsure = everything
    for item in unsure:
        item.extra["unread"] = True
    _unique(everything)
    _remember(store, everything, now)
    for item in everything:
        for one in (item, *item.children):
            apply_marks(store, one)
        _judge(inv, item)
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

    def work(item: Item) -> tuple[int | None, int | None]:
        if stop():
            return None, None
        size = item.size if item.size is not None else _size(item, stop)
        costly = item.kind is Kind.PLUGIN and "plugin_id" in item.extra
        return size, _cost(item, cli) if costly else item.cost

    pool = ThreadPoolExecutor(6)
    try:
        waiting: dict[Future[tuple[int | None, int | None]], Item] = {pool.submit(work, i): i for i in inv.items}
        for done in as_completed(waiting):
            if stop():
                return
            item = waiting[done]
            item.size, item.cost = done.result()
            if item.kind is Kind.PLUGIN and "plugin_id" in item.extra:
                unknown = "unknown" if item.cost is None else ""
                item.cost_note = unknown or ("+ MCP" if item.extra.get("servers") and item.state != "off" else "")
            _judge(inv, item)
            ready(item)
    finally:
        pool.shutdown(cancel_futures=True)
    inv.items.sort(key=_order)
