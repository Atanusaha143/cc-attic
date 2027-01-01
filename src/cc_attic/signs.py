"""Every sign that something is still in use, with its date. An item is as old as its newest sign."""

from __future__ import annotations

import os
import re
from collections import defaultdict
from collections.abc import Container, Iterable, Iterator, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from cc_attic.env import Env
from cc_attic.files import Unreadable, read_dict, read_text
from cc_attic.model import Item, Kind, Scope, Sign, Use
from cc_attic.shell import programs
from cc_attic.usage import Usage, latest

OPENED = "Opened by Claude"
TERMINAL = "In your terminal"
LOOKS_AROUND = 8  # projects. In real work a chat touched 7 at most, and those that went through all of them 12
LOOKS_THROUGH = 3  # skills, agents and commands. A chat that opens more of them is only looking through them
_IN_SKILL = re.compile(r"\.claude/skills/([^/\s\"']+)/")
_STARTED = {
    Kind.SKILL: "Started as a skill",
    Kind.AGENT: "Started as an agent",
    Kind.COMMAND: "Started as a command",
    Kind.PLUGIN: "Its skills, agents or servers used",
    Kind.MCP: "Called by Claude",
}


def newest(signs: Iterable[Sign]) -> datetime | None:
    return max((s.last for s in signs if s.last), default=None)


def _count(item: Item) -> None:
    """The last use is the newest sign."""
    last = newest(item.signs)
    if last:
        uses = item.use.count if item.use else 0
        item.use = Use(uses if item.kind in (Kind.PROJECT, Kind.DOC) else max(1, uses), last)


# hooks

Hooks = dict[str, list[tuple[str, datetime]]]  # by name: where the hook is, and when that place was last used


def _commands(settings: Any) -> Iterator[str]:
    """The commands in a settings file's hooks, however they are nested."""
    if isinstance(settings, dict):
        if isinstance(settings.get("command"), str):
            yield settings["command"]
        settings = list(settings.values())
    for inner in settings if isinstance(settings, list) else ():
        yield from _commands(inner)


def _in_settings(folder: Path) -> Iterator[str]:
    for name in ("settings.json", "settings.local.json"):
        try:
            yield from _commands(read_dict(folder / name).get("hooks"))
        except Unreadable:
            continue


def _git_hooks(project: Path) -> Iterator[str]:
    try:
        found = sorted((project / ".git/hooks").iterdir())
    except OSError:
        return
    yield from (read_text(p) for p in found if p.suffix != ".sample" and os.access(p, os.X_OK) and p.is_file())


def find_hooks(env: Env, usage: Usage, projects: Sequence[Item]) -> Hooks:
    """What runs by itself. A hook is used as long as its project is."""
    out: Hooks = defaultdict(list)

    def add(texts: Iterable[str], where: str, last: datetime | None) -> None:
        names = {n for text in texts for n in (*programs(text), *(f"skills/{s}" for s in _IN_SKILL.findall(text)))}
        for name in names if last else ():
            out[name].append((where, last))

    add(_in_settings(env.claude_dir), "every project", max((s.last for s in usage.sessions if s.last), default=None))
    for item in projects:
        texts = [*_in_settings(item.path / ".claude"), *_git_hooks(item.path)]
        add(texts, item.name, item.use.last if item.use else None)
    return out


def _hook_sign(found: list[tuple[str, datetime]]) -> Sign:
    places = dict(sorted(set(found), key=lambda f: f[1]))  # a place that is there twice counts once
    last, more = max(places, key=lambda p: places[p]), len(places) - 1
    return Sign(f"A hook runs it, in {last}{f' and {more} more' if more else ''}", places[last])


# skills, agents, commands, plugins and servers


def _place(item: Item) -> str:
    """Where a skill, agent or command really is, for example inside its pack."""
    if item.kind is not Kind.SKILL:
        return os.path.realpath(item.path)
    real, pack = os.path.dirname(os.path.realpath(item.path / "SKILL.md")), item.extra["pack"]
    if pack and real == os.path.realpath(item.path.parent / pack):  # only another name for the whole pack
        return str(item.path)
    return real


def _parts_opened(usage: Usage, items: Iterable[Item]) -> dict[str, datetime]:
    """When a file of each skill, agent and command was last opened or run, by its real place."""
    places = {place: _place(i) for i in items for place in (str(i.path), _place(i))}
    chats: list[dict[str, float]] = []
    for files in usage.looks:
        seen: dict[str, float] = {}
        for name, when in files.items():
            found = _home_of(name, places)
            if found and (found != name or not os.path.isdir(name)):  # a list of its folder is not its use
                seen[places[found]] = max(when, seen.get(places[found], 0))
        if len(seen) <= LOOKS_THROUGH:
            chats.append(seen)
    return latest(chats)


def _count_members(items: Sequence[Item]) -> None:
    """Using a skill is using the pack it comes from."""
    by_path = {i.path: i for i in items if i.kind is Kind.SKILL}
    for pack in items:
        found = [by_path.get(pack.path.parent / name) for name in pack.extra.get("pack_members", ())]
        used = {i.name: i.use for i in found if i and i.use and i.use.last}
        if used:
            name = max(used, key=lambda n: used[n].last)
            pack.signs.append(Sign(f"Its skill {name} used", used[name].last))
            own = pack.use.count if pack.use else 0
            pack.use = Use(own + sum(u.count for u in used.values()), newest(pack.signs))


def _part_signs(item: Item, env: Env, usage: Usage, hooks: Hooks, opened: dict[str, datetime]) -> list[Sign]:
    signs = [Sign(_STARTED[item.kind], item.use.last if item.use else None)]
    if item.extra.get("not_loaded"):
        return []
    if item.kind is Kind.PLUGIN:
        typed = [when for name, when in usage.typed.items() if name.startswith(f"{item.name}:")]
        return signs + ([Sign("One of its commands typed", max(typed))] if typed else [])
    if item.kind is Kind.MCP:
        return signs
    typed = usage.typed.get(item.name) if item.kind is not Kind.AGENT else None
    # Claude Code has commands of its own, and they can have the same name. Its counter knows which one it was.
    if typed and (item.use or not usage.counted_since or typed < usage.counted_since):
        signs.append(Sign(f"Typed as /{item.name}", typed))
    signs.append(Sign("Its files opened by Claude", opened.get(_place(item)), usage.since))
    if item.kind is Kind.SKILL:
        runs = list(hooks.get(f"skills/{item.name}", ())) if item.scope is Scope.USER else []
        if env.says_enough(item.name):  # the program may be somewhere this terminal doesn't look
            runs += hooks.get(item.name, ())
        if env.has_program(item.name):
            signs.append(Sign("Its program, run by Claude", usage.programs.get(item.name), usage.since))
            if usage.terminal and usage.terminal.since:
                last = usage.terminal.programs.get(item.name)
                signs.append(Sign("Its program, in your terminal", last, usage.terminal.since))
        if runs:
            signs.append(_hook_sign(runs))
    return signs


# projects and documents


def _home_of(name: str, roots: Container[str]) -> str | None:
    """The innermost of these places that holds a file."""
    while name not in roots:
        if name == (up := os.path.dirname(name)):
            return None
        name = up
    return name


def _inside(files: dict[str, datetime], roots: set[str]) -> dict[str, datetime]:
    """The newest date for each project."""
    out: dict[str, datetime] = {}
    for name, when in files.items():
        if root := _home_of(name, roots):
            out[root] = max(out.get(root, when), when)
    return out


def _opened(usage: Usage, roots: set[str]) -> dict[str, datetime]:
    """What chats looked at. One that goes through many projects is looking around, for example to clean up. What it
    really changed still counts, because the files and commits are newer."""
    return latest(files for files in usage.looks if len({_home_of(f, roots) for f in files} - {None}) <= LOOKS_AROUND)


def _went(usage: Usage, env: Env, roots: set[str]) -> dict[str, datetime]:
    """`cd shop` doesn't say from where. It counts for a project with that name, unless other projects hold such a
    folder too, as with `cd docs`."""
    around = {str(env.home), *(os.path.dirname(r) for r in roots)}
    rows = usage.terminal.went.items() if usage.terminal else ()
    found: dict[str, datetime] = {}
    for target, when in rows:
        for base in around:
            place = os.path.normpath(os.path.join(base, target))
            if place in roots and not any(os.path.isdir(os.path.join(r, target)) for r in roots):
                found[place] = max(found.get(place, when), when)
    return found


def _project_signs(projects: Sequence[Item], env: Env, usage: Usage) -> None:
    roots = {str(p.path) for p in projects}
    usage.files = _opened(usage, roots)
    opened, prompts = _inside(usage.files, roots), _inside(usage.folders, roots)
    terminal = _inside({**usage.terminal.files}, roots) if usage.terminal else {}
    for place, when in _inside(_went(usage, env, roots), roots).items():
        terminal[place] = max(terminal.get(place, when), when)
    for item in projects:
        root, repo = str(item.path), item.extra["repo"]
        chats = [s.last for s in item.extra["sessions"] if s.last] + [t for t in (prompts.get(root),) if t]
        item.signs = [Sign("Newest file", item.extra["newest"])]
        item.signs += [Sign("Last commit", repo.last_commit)] if repo else []
        item.signs.append(Sign("Last chat", max(chats, default=None)))
        item.signs.append(Sign("Opened by Claude, from any chat", opened.get(root), usage.since))
        if usage.terminal and usage.terminal.since:
            item.signs.append(Sign(TERMINAL, terminal.get(root), usage.terminal.since))
        _count(item)


def document_signs(item: Item, usage: Usage) -> None:
    name = str(item.path)
    item.signs = [Sign("Changed", item.added), Sign(OPENED, usage.files.get(name), usage.since)]
    if usage.terminal and usage.terminal.since:
        item.signs.append(Sign(TERMINAL, usage.terminal.files.get(name), usage.terminal.since))
    _count(item)


def add_signs(env: Env, usage: Usage, projects: Sequence[Item], others: Iterable[Item]) -> None:
    """Projects first, because a hook is only used as long as its project is."""
    _project_signs(projects, env, usage)
    hooks, others = find_hooks(env, usage, projects), list(others)
    opened = _parts_opened(usage, [i for i in others if i.kind in (Kind.SKILL, Kind.AGENT, Kind.COMMAND) and i.path])
    for item in others:
        if item.kind in _STARTED and not item.extra.get("missing_folders"):
            item.signs = _part_signs(item, env, usage, hooks, opened)
            _count(item)
    _count_members(others)
