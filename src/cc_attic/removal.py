"""Decides whether something may be moved, by looking at the disk again, and moves what the user confirmed."""

from __future__ import annotations

import os
from collections.abc import Collection, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

from cc_attic.env import Env
from cc_attic.facts import full_name, only_copy, plural
from cc_attic.files import REBUILDABLE, Unreadable, clean, is_missing, is_within, walk
from cc_attic.gitinfo import Owned, Repo, borrows_from, is_worktree, repo
from cc_attic.inventory import Inventory
from cc_attic.model import BY_COMMAND, Item, Kind, Scope
from cc_attic.outcome import Outcome
from cc_attic.plugin_ops import PluginOps, saved_data
from cc_attic.scan.data import caches, versions
from cc_attic.scan.parts import chat_paths
from cc_attic.scan.projects import (
    HAS_WORKTREES,
    SKILL_LINKED,
    WORKTREE,
    Missing,
    Need,
    all_data_folders,
    encode,
    look_through,
    runs_from,
    same_name,
    setup_needs,
)
from cc_attic.scan.skills import judge_again, skills_inside
from cc_attic.store import Store
from cc_attic.trash import Refused, Trash, examine
from cc_attic.usage import last_time, modified, newest_change, running, unknown_chats

CHANGED = "it changed after the list was made. Press r to look again"
RUNNING = "a Claude Code session is running here"
NOT_IN_GIT = ["it isn't in git"]
_AFTERWARDS = {
    Kind.PLUGIN: ["Putting it back installs it again, which may bring a newer version"],
    Kind.MCP: ["After putting it back you may need to sign in to it again"],
    Kind.MARKETPLACE: [],
}
_INSIDE = (Kind.DOC, Kind.OUTPUT, Kind.CHAT, Kind.SETUP)
_SKILLS = (Kind.SKILL, Kind.AGENT, Kind.COMMAND)
_SYNCED = ("Dropbox", "OneDrive", "Google Drive")  # nothing in ~/Library is ever listed
SYNCED = "The folder is synced. It also disappears from your other devices"
_EXAMPLES = (".example", ".sample", ".template", ".dist")


@dataclass
class Check:
    """What the user has to know before confirming. `refused` says why it can't go at all."""

    item: Item
    refused: str | None = None
    warnings: list[str] = field(default_factory=list)
    only_copy: list[str] = field(default_factory=list)
    paths: list[Path] = field(default_factory=list)
    chats: int = 0
    whole_project: Path | None = None


class Looked:
    """What is the same for all the things of one move, so that it's only looked up once."""

    def __init__(self, env: Env, inv: Inventory) -> None:
        self._env = env
        self._projects = [i.path for i in inv.items if i.kind is Kind.PROJECT and i.path]
        self._owned: dict[Path, Owned] = {}
        self._needs: list[Need] | None = None

    def owned(self, project: Path) -> Owned:
        if project not in self._owned:
            self._owned[project] = Owned(project)
        return self._owned[project]

    def runs(self, path: Path) -> list[str]:
        """What needs this file or folder. Raises Refused when that can't be known."""
        try:
            if self._needs is None:
                self._needs = setup_needs(self._env, self._projects)
        except Unreadable as error:
            raise Refused("it can't be checked what runs from here") from error
        return runs_from(self._env, path, self._needs)


def _some(names: Sequence[str]) -> str:
    return ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")


def _open_chats(env: Env) -> list[tuple[str, Path, str]]:
    if unknown_chats(env):
        raise Refused("it can't be checked whether a Claude Code session is running")
    return running(env)


def _kept_inside(store: Store, project: Path, chats: Collection[str]) -> None:
    if kept := store.kept_inside(project, chats):
        raise Refused(f"you marked something in it to keep: {_some([clean(k, 60) for k in kept])}")


# whole projects


def _synced(env: Env, path: Path) -> bool:
    """Whether another device sees the same folder. iCloud links to ~/Documents and ~/Desktop when it syncs those."""
    real, cloud = Path(os.path.realpath(path)), env.home / "Library/Mobile Documents/com~apple~CloudDocs"
    places = [env.home / name for name in _SYNCED]
    try:
        places += [p for p in cloud.iterdir() if p.is_symlink()]
    except OSError:
        pass
    return any(real.is_relative_to(os.path.realpath(p)) for p in places)


def _look_into(env: Env, item: Item, found: Repo | None, check: Check) -> None:
    """Repositories hidden in the project, and files with secrets that are in no repository."""
    data = [p.name for p in all_data_folders(env)]
    secrets, owned = 0, Owned(item.path) if found else None
    for entry in walk(item.path, {".git"}):
        place = Path(entry.path)
        if entry.name == ".git" and place.parent != item.path:
            if is_worktree(place.parent):
                raise Refused("it contains a git worktree")
            if any(same_name(encode(place.parent), name) for name in data):
                raise Refused("it contains another project")
            inner = repo(place.parent)
            if inner and inner.linked:
                raise Refused(HAS_WORKTREES)
            if inner and inner.only_copy:
                name = clean(place.parent.name, 60)
                check.only_copy.append(f"it holds the repository {name}: {', '.join(inner.only_copy)}")
        elif (entry.name == ".env" or entry.name.startswith(".env.")) and not entry.name.endswith(_EXAMPLES):
            if REBUILDABLE.isdisjoint(place.relative_to(item.path).parts):
                secrets += bool(owned and owned.lock(place) is None)
    if secrets:
        many = f"{secrets} .env files that aren't" if secrets > 1 else "a .env file that isn't"
        check.warnings.append(f"It has {many} in git")


def _project(item: Item, inv: Inventory, env: Env, store: Store, looked: Looked, check: Check) -> None:
    path, chats = item.path, item.extra["sessions"]
    check.whole_project, check.chats = path, len(chats)
    check.paths = [path, *(p for s in chats for p in chat_paths(env, s))]
    if runs := looked.runs(path):
        raise Refused(runs[0])
    found = repo(path) if (path / ".git").exists() else None
    if found and found.is_worktree:
        raise Refused(WORKTREE)
    if found and found.linked:
        raise Refused(HAS_WORKTREES)
    if any(is_within(cwd, path) for _, cwd, _ in _open_chats(env)):
        raise Refused(RUNNING)
    others = [i.path for i in inv.items if i.kind is Kind.PROJECT and i is not item and i.path.exists()]
    if any(is_within(p, path) for p in others):
        raise Refused("it contains another project")
    nearby = [p for p in path.parent.iterdir() if p != path]  # a clone that Claude Code never saw is no less broken
    if borrowers := [p.name for p in (*others, *nearby) if any(is_within(b, path) for b in borrows_from(p))]:
        raise Refused(f"the repository {clean(borrowers[0], 60)} borrows its history from here")
    _kept_inside(store, path, {s.id for s in chats})
    check.only_copy = list(found.only_copy) if found else list(NOT_IN_GIT)
    _look_into(env, item, found, check)
    newest, before = look_through(path)[0], item.extra["newest"]
    if newest and (before is None or newest > before):
        raise Refused(CHANGED)
    if _synced(env, path):
        check.warnings.append(SYNCED)


# skills, agents and commands


def _skill(item: Item, env: Env, together: Collection[str], looked: Looked, check: Check) -> None:
    check.paths = [item.path]
    if runs := [why for why in looked.runs(item.path) if why != SKILL_LINKED]:
        raise Refused(runs[0])
    if item.kind is Kind.SKILL and not item.path.is_symlink():
        left = [n for n in skills_inside(env, item.path) if f"skill:user:{n}" not in together]
        if left:
            uses = "skill still uses" if len(left) == 1 else "skills still use"
            raise Refused(f"{len(left)} {uses} this folder: {_some(left)}")
    judge_again(env, item)
    check.only_copy = only_copy(item)
    names = [n for n in item.extra.get("mentioned_by", ()) if f"skill:user:{n}" not in together]
    if names:
        check.warnings.append(
            f"The skill {names[0]} mentions it" if len(names) == 1 else f"The skills {_some(names)} mention it"
        )
    for sign in item.signs:
        if sign.what.startswith("A hook runs it"):
            what = "runs its program" if env.has_program(item.name) else "runs it"
            check.warnings.append(sign.what.replace("runs it", what, 1))
    if item.source and not item.extra.get("is_link"):
        check.warnings.append("What installed it may bring it back on its next update")


# what is inside a project, and Claude Code's own data


def _file(item: Item, env: Env, looked: Looked, check: Check) -> None:
    check.paths = [item.path]
    if runs := looked.runs(item.path):
        raise Refused(runs[0])
    now = newest_change(item.path) if item.kind is Kind.OUTPUT else modified(item.path)
    if item.added and now and now > item.added:
        raise Refused(CHANGED)
    check.only_copy = [] if item.kind is Kind.OUTPUT else list(NOT_IN_GIT)
    if _synced(env, item.path):
        check.warnings.append(SYNCED)


def _chat(item: Item, env: Env, check: Check) -> None:
    session = item.extra["session"]
    check.paths, check.chats = chat_paths(env, session), 1
    if any(sid == session.id for sid, _, _ in _open_chats(env)):
        raise Refused(RUNNING)
    now = last_time(session.path) or modified(session.path)
    if now and session.last and now > session.last:
        raise Refused(CHANGED)


def _orphan(item: Item, env: Env, store: Store, check: Check) -> None:
    chats, live = item.extra["sessions"], {sid for sid, _, _ in _open_chats(env)}
    if is_missing(item.project) is False:
        raise Refused("its project folder is there again")
    if any(s.id in live for s in chats):
        raise Refused(RUNNING)
    _kept_inside(store, item.project, {s.id for s in chats})
    check.paths, check.chats = [p for s in chats for p in chat_paths(env, s)], len(chats)
    if item.extra["state"] is not Missing.GONE:
        check.warnings.append("Its project may only have moved")


def _stored(item: Item, inv: Inventory, env: Env, check: Check) -> None:
    """Versions and caches, as they are now."""
    fresh = (
        versions(env) if item.kind is Kind.VERSION else caches(env, inv.now - timedelta(days=inv.settings["data_days"]))
    )
    same = next((i for i in fresh if i.id == item.id), None)
    if same is None:
        raise Refused("there is nothing left to move")
    if same.lock:
        raise Refused(same.lock)
    known = item.extra.get("paths")
    check.paths = [item.path] if known is None else [p for p in known if p in same.extra["paths"]]


def check(
    item: Item,
    inv: Inventory,
    env: Env,
    store: Store,
    together: Collection[str] = (),
    looked: Looked | None = None,
) -> Check:
    """Looks at everything again. `together` holds the ids of all that goes at the same time."""
    found, looked = Check(item), looked or Looked(env, inv)
    try:
        store.refresh()
        if store.marks_unreadable:
            raise Refused(
                f"what you marked to keep can't be read. Repair or delete {env.short(env.attic_dir)}/marks.json"
            )
        plugin = f"plugin:{item.extra['plugin_id']}" if item.kind is Kind.PLUGIN else item.id
        if store.mark_for(item.id, item.extra.get("identity"))[0] or store.mark_for(plugin)[0]:
            raise Refused("you marked it to keep")
        if item.lock:
            raise Refused(item.lock)
        if item.kind in BY_COMMAND:
            found.warnings += [] if item.extra.get("stale") else _AFTERWARDS[item.kind]
            if item.kind is Kind.PLUGIN and not item.extra.get("stale"):
                with suppress(Unreadable):  # removing it will say so
                    found.paths = saved_data(env, item.extra["plugin_id"])
            return found
        if item.path is None or (item.kind is not Kind.ORPHAN_CHATS and not os.path.lexists(item.path)):
            raise Refused(f"{clean(item.name, 60)} is no longer there")
        if item.project and (item.kind in _INSIDE or item.scope is Scope.PROJECT) and item.kind is not Kind.CHAT:
            if why := looked.owned(item.project).lock(item.path):
                raise Refused("partly in git" if why == "in git" and item.kind is Kind.OUTPUT else why)
        if item.kind is Kind.PROJECT:
            _project(item, inv, env, store, looked, found)
        elif item.kind in _SKILLS:
            _skill(item, env, together, looked, found)
        elif item.kind is Kind.CHAT:
            _chat(item, env, found)
        elif item.kind in _INSIDE:
            _file(item, env, looked, found)
        elif item.kind is Kind.ORPHAN_CHATS:
            _orphan(item, env, store, found)
        elif item.kind in (Kind.VERSION, Kind.CACHE):
            _stored(item, inv, env, found)
        elif item.kind is Kind.JOB:
            found.paths, found.only_copy = [item.path], only_copy(item)
        else:
            raise Refused("it can't be removed here")
        if not found.paths:
            raise Refused("there is nothing left to move")
        examine(found.paths, env, found.whole_project)
    except Refused as error:
        found.refused = str(error)
    except Exception as error:  # when something can't be checked, it stays
        found.refused = f"it couldn't be checked ({type(error).__name__})"
    return found


# moving


def _groups(items: Sequence[Item]) -> list[list[Item]]:
    """Things from inside one project go together. A folder that other skills link into goes after those skills."""
    groups: dict[str, list[Item]] = {}
    for item in items:
        inside = item.project and (item.kind in _INSIDE or item.scope is Scope.PROJECT) and item.kind not in BY_COMMAND
        groups.setdefault(f"inside:{item.project}" if inside else item.id, []).append(item)
    return sorted(groups.values(), key=lambda g: bool(g[0].extra.get("pack_members")))


def _title(items: Sequence[Item]) -> str:
    first = items[0]
    if first.kind not in _INSIDE and first.scope is not Scope.PROJECT:
        return clean(full_name(first), 80)
    where = clean(first.project.name, 60)
    return f"{clean(first.name, 60)} in {where}" if len(items) == 1 else f"{plural(len(items), 'thing')} in {where}"


def _move(
    items: Sequence[Item], inv: Inventory, env: Env, store: Store, trash: Trash, agreed: Collection[str] | None
) -> list[Outcome]:
    looked = Looked(env, inv)
    checks = [check(i, inv, env, store, looked=looked) for i in items]
    for c in checks:
        if c.only_copy and not c.refused and agreed is not None and c.item.id not in agreed:
            c.refused = f"it may be the only copy now: {', '.join(c.only_copy)}. Move it again to be asked about that"
    good = [c for c in checks if not c.refused]
    entry, error = None, None
    if good:
        kind = str(good[0].item.kind) if len(good) == 1 else "several"
        try:
            entry = trash.move(
                _title([c.item for c in good]), kind, [p for c in good for p in c.paths],
                only_copy=any(c.only_copy for c in good), whole_project=good[0].whole_project,
            )  # fmt: skip
        except Refused as refused:
            error = str(refused)
        except Exception as problem:  # the others still have their turn
            error = f"it couldn't be moved ({type(problem).__name__})"
    return [Outcome(c.item, None if c.refused else entry, c.refused or error) for c in checks]


def _run(item: Item, inv: Inventory, env: Env, store: Store, ops: PluginOps) -> Outcome:
    if why := check(item, inv, env, store).refused:
        return Outcome(item, error=why)
    if item.extra.get("stale"):
        return ops.clean_stale([item])[0]
    try:
        return Outcome(item, ops.remove(item))
    except Refused as error:
        return Outcome(item, error=str(error))
    except Exception as error:
        return Outcome(item, error=f"it couldn't be removed ({type(error).__name__})")


def move_all(
    items: Sequence[Item],
    inv: Inventory,
    env: Env,
    store: Store,
    trash: Trash,
    ops: PluginOps,
    agreed: Collection[str] | None = None,
) -> list[Outcome]:
    """Moves each of them, after checking it once more. One that fails doesn't stop the others.

    `agreed` holds the possible only copies that the user was asked about. Any other one that turns up stays."""
    done: dict[str, Outcome] = {}
    for group in _groups(items):
        if group[0].kind in BY_COMMAND:
            found = [_run(i, inv, env, store, ops) for i in group]
        else:
            found = _move(group, inv, env, store, trash, agreed)
        done |= {o.item.id: o for o in found}
    return [done[i.id] for i in items]
