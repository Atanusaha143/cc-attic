"""Skills, agents and commands, in every scope Claude Code reads them from."""

from __future__ import annotations

import hashlib
import math
import os
import re
from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from cc_attic.env import Env
from cc_attic.files import Unreadable, clean, dict_or_empty, parse_time, read_dict, read_text, walk
from cc_attic.gitinfo import Owned, is_worktree, repo
from cc_attic.model import Item, Kind, Scope
from cc_attic.usage import Usage, modified

SYNCED = "remove it on claude.ai"
MANAGED = "set by your organisation"
_FRONT = re.compile(r"\A\ufeff?---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)
_SIMPLE = re.compile(r"^([\w-]+):[ \t]*(.*)$", re.MULTILINE)
_MENTION = re.compile(r"(?<![\w/.~-])/([\w:-]+)(?![\w/-])|`/?([\w:-]+)`|\b([\w-]+) skill\b")
# The scope whose version Claude Code uses comes first.
_ORDER = {
    Kind.SKILL: (Scope.ENTERPRISE, Scope.USER, Scope.PROJECT),
    Kind.COMMAND: (Scope.ENTERPRISE, Scope.USER, Scope.PROJECT),
    Kind.AGENT: (Scope.ENTERPRISE, Scope.PROJECT, Scope.USER),
}


def front_matter(text: str) -> dict[str, Any]:
    """The settings at the top of a skill, agent or command. Many aren't valid YAML, so fall back to plain lines."""
    found = _FRONT.match(text)
    if not found:
        return {}
    try:
        data = yaml.safe_load(found[1])
    except yaml.YAMLError:
        data = {key: value.strip().strip("\"'") for key, value in _SIMPLE.findall(found[1])}
    return data if isinstance(data, dict) else {}


def text_cost(name: str, description: str) -> int:
    """A rough number of tokens for what every session is told about an item."""
    return math.ceil((len(name) + len(description)) / 4)


def folder_hash(path: Path) -> str:
    """The hash git gives a folder. Skill installers record it, so it shows whether a skill was edited."""
    return (_tree(path) or hashlib.sha1(b"tree 0\0").digest()).hex()


def _tree(folder: Path) -> bytes | None:
    rows = []
    for entry in os.scandir(folder):
        name = os.fsencode(entry.name)
        if entry.name in (".git", ".DS_Store"):
            continue
        if entry.is_symlink():
            rows.append((name, b"120000", _blob(os.fsencode(os.readlink(entry.path)))))
        elif entry.is_dir():
            if inner := _tree(Path(entry.path)):
                rows.append((name + b"/", b"40000", inner))
        else:
            mode = b"100755" if entry.stat().st_mode & 0o100 else b"100644"
            rows.append((name, mode, _blob(Path(entry.path).read_bytes())))
    body = b"".join(mode + b" " + name.rstrip(b"/") + b"\0" + digest for name, mode, digest in sorted(rows))
    return hashlib.sha1(b"tree %d\0" % len(body) + body).digest() if rows else None


def _blob(data: bytes) -> bytes:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).digest()


def _created(path: Path) -> datetime | None:
    try:
        born = getattr(path.stat(), "st_birthtime", None)
    except OSError:
        return None
    changed = modified(path)
    return min(changed, parse_time(born * 1000)) if born and changed else changed


def _item(kind: Kind, scope: Scope, name: str, path: Path, text: str, project: Path | None, usage: Usage) -> Item:
    front = front_matter(text)
    described = clean(str(front.get("description") or ""), 2000)
    hidden = front.get("disable-model-invocation") is True
    uses = usage.agents if kind is Kind.AGENT else usage.skills
    place = f"{scope}:{project}" if project else str(scope)
    return Item(
        id=f"{kind}:{place}:{name}",
        kind=kind,
        name=clean(name),
        scope=scope,
        path=path,
        project=project,
        use=uses.get(name) or uses.get(str(front.get("name"))),
        what=clean(described),
        cost=0 if hidden else text_cost(name, described),
        cost_note="" if hidden else "~",
        extra={
            "edited": False,
            "only_copy": True,
            "pack": None,
            "pack_members": [],
            "is_link": False,
            "mentioned_by": [],
            "wins": True,
        },
    )


def _folders(base: Path) -> Iterator[Path]:
    """Skill folders directly inside `base`, including links that point to nothing."""
    try:
        entries = sorted(base.iterdir())
    except OSError:
        return
    for path in entries:
        if not path.name.startswith(".") and path.name != "synced":
            if (path / "SKILL.md").exists() or (path / "SKILL.md").is_symlink() or path.is_symlink():
                yield path


def _skills(base: Path, scope: Scope, project: Path | None, usage: Usage, lock: dict[str, Any]) -> list[Item]:
    items: dict[str, Item] = {}
    root = Path(os.path.realpath(base))
    for path in _folders(base):
        file = path / "SKILL.md"
        item = _item(Kind.SKILL, scope, path.name, path, read_text(file), project, usage)
        item.added = _created(file)
        item.extra["is_link"] = path.is_symlink() or file.is_symlink()
        if not file.exists():
            item.labels.append("points to nothing")
        real = Path(os.path.realpath(file))
        inside = real.relative_to(root).parts[0] if real.is_relative_to(root) else path.name
        if item.extra["is_link"] and inside != path.name:
            item.source = item.extra["pack"] = inside
        items[path.name] = item
    for name, item in items.items():
        _judge(item, lock.get(name))
    for name, item in items.items():
        if (pack := item.extra["pack"]) and pack in items:
            items[pack].extra["pack_members"].append(name)
            items[pack].source = pack
    return list(items.values())


def _has_own_files(folder: Path) -> bool:
    try:
        found = [e for e in walk(folder, strict=True) if not e.is_dir(follow_symlinks=False)]
    except OSError:
        return True
    return any(not e.is_symlink() and e.name != ".DS_Store" for e in found)


def _judge(item: Item, entry: Any) -> None:
    """Where it came from, and whether losing it would lose something."""
    path = item.path
    if isinstance(entry, dict) and entry.get("source"):
        item.source = item.source or clean(str(entry["source"]))
        item.added = parse_time(entry.get("installedAt")) or item.added
        try:
            item.extra["edited"] = folder_hash(Path(os.path.realpath(path))) != entry.get("skillFolderHash")
        except OSError:
            item.extra["edited"] = True
    if path.is_symlink():
        item.extra["only_copy"] = False
    elif item.extra["is_link"]:  # only its SKILL.md is
        item.extra["only_copy"] = _has_own_files(path)
    elif (path / ".git").exists():
        own = repo(path)
        item.extra["only_copy"] = bool(own and own.only_copy)
    else:
        known = isinstance(entry, dict) and bool(entry.get("source"))  # being part of a pack says nothing
        item.extra["only_copy"] = not known or item.extra["edited"]


def _files(base: Path, kind: Kind, scope: Scope, project: Path | None, usage: Usage) -> list[Item]:
    items = []
    for path in sorted(base.rglob("*.md")):
        inside = path.relative_to(base)
        if any(part.startswith(".") for part in inside.parts):
            continue
        text = read_text(path)
        name = ":".join(inside.with_suffix("").parts)
        if kind is Kind.AGENT:
            name = str(front_matter(text).get("name") or path.stem)
        item = _item(kind, scope, name, path, text, project, usage)
        item.added = _created(path)
        item.extra["is_link"] = path.is_symlink()
        item.extra["only_copy"] = not path.is_symlink()
        items.append(item)
    return items


def _folder(base: Path, scope: Scope, project: Path | None, usage: Usage, lock: dict[str, Any]) -> list[Item]:
    return [
        *_skills(base / "skills", scope, project, usage, lock),
        *_files(base / "agents", Kind.AGENT, scope, project, usage),
        *_files(base / "commands", Kind.COMMAND, scope, project, usage),
    ]


def _apply_settings(env: Env, items: Iterable[Item]) -> None:
    """Skills can be turned off, or hidden from Claude, in the settings. The nearest settings win."""
    files = [env.managed_dir / "managed-settings.json", env.claude_dir / "settings.json"]
    known: dict[Path | None, dict[str, Any]] = {}
    for item in items:
        if item.kind is not Kind.SKILL:
            continue
        if item.project not in known:
            own = (
                [item.project / ".claude" / n for n in ("settings.local.json", "settings.json")] if item.project else []
            )
            known[item.project] = found = {}
            for file in (files[0], *own, files[1]):
                states = dict_or_empty(file).get("skillOverrides")
                for name, state in states.items() if isinstance(states, dict) else ():
                    if state in ("on", "name-only", "user-invocable-only", "off"):
                        found.setdefault(name, state)
        state = known[item.project].get(item.path.name, "on")
        if state in ("off", "user-invocable-only"):
            item.cost, item.cost_note = 0, ""
        elif state == "name-only" and item.cost:
            item.cost = text_cost(item.name, "")
        item.state = "off" if state == "off" else ""


def project_skills(env: Env, project: Path, usage: Usage) -> list[Item]:
    """What a project brings itself. Anything that belongs to its repository, or lives elsewhere, is locked."""
    found = _folder(project / ".claude", Scope.PROJECT, project, usage, {})
    owned = Owned(project) if found else None
    real = Path(os.path.realpath(project))
    for item in found:
        elsewhere = not Path(os.path.realpath(item.path.parent)).is_relative_to(real)
        item.lock = "its folder is a link to somewhere else" if elsewhere else owned.lock(item.path)
    _apply_settings(env, found)
    return found


def _mentions(items: list[Item]) -> None:
    by_name = {i.name: i for i in items if i.kind is Kind.SKILL}
    for item in list(by_name.values()):
        found = {"".join(groups) for groups in _MENTION.findall(read_text(item.path / "SKILL.md"))}
        for name in found & by_name.keys() - {item.name}:
            by_name[name].extra["mentioned_by"].append(item.name)
    for item in by_name.values():
        item.extra["mentioned_by"].sort()


def _winners(items: list[Item]) -> None:
    same: dict[tuple[Kind, str], list[Item]] = defaultdict(list)
    for item in items:
        if item.scope in _ORDER[item.kind]:
            same[item.kind, item.name].append(item)
    for (kind, _), group in same.items():
        best = min((i.scope for i in group), key=_ORDER[kind].index)
        for item in group:
            if item.scope is not best:
                item.extra["wins"] = False
                item.labels.append(f"Claude Code uses the {best} one instead")


def _skill_lock(env: Env) -> dict[str, Any]:
    """What the skill installer recorded about each skill."""
    try:
        found = read_dict(env.agents_dir / ".skill-lock.json").get("skills")
    except Unreadable:
        return {}
    return found if isinstance(found, dict) else {}


def judge_again(env: Env, item: Item) -> None:
    """Whether a skill is an only copy, as it is on the disk now."""
    if item.kind is Kind.SKILL:
        _judge(item, _skill_lock(env).get(item.name) if item.scope is Scope.USER else None)


def skills_inside(env: Env, folder: Path) -> list[str]:
    """The user's skills that are only links into this folder. Without it they stop working."""
    real = Path(os.path.realpath(folder))
    found = [p for p in _folders(env.claude_dir / "skills") if p != folder]
    return [p.name for p in found if Path(os.path.realpath(p / "SKILL.md")).is_relative_to(real)]


def scan_skills(env: Env, usage: Usage, projects: Sequence[Path]) -> list[Item]:
    user = _folder(env.claude_dir, Scope.USER, None, usage, _skill_lock(env))
    _mentions(user)
    managed = _folder(env.managed_dir / ".claude", Scope.ENTERPRISE, None, usage, {})
    for item in managed:
        item.lock = MANAGED
    synced = []
    for file in sorted((env.claude_dir / "skills/synced").glob("[!.]*/[!.]*/SKILL.md")):
        item = _item(Kind.SKILL, Scope.CLAUDE_AI, file.parent.name, file.parent, read_text(file), None, usage)
        item.use = usage.skills.get(f"anthropic-skills:{file.parent.name}") or item.use
        item.lock = SYNCED
        synced.append(item)
    own = [item for project in projects if not is_worktree(project) for item in project_skills(env, project, usage)]
    _apply_settings(env, [*managed, *user, *synced])
    items = [*managed, *user, *own, *synced]
    _winners(items)
    return items
