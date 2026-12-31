"""Finds the projects that have something to do with Claude Code, and what became of the missing ones."""

from __future__ import annotations

import os
import re
import tempfile
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from cc_attic.describe import describe_project
from cc_attic.env import Env
from cc_attic.files import Unreadable, clean, is_missing, read_dict, read_text, walk
from cc_attic.gitinfo import Repo, repo, repo_key
from cc_attic.model import Item, Kind, Use
from cc_attic.scan.plugins import dict_or_empty
from cc_attic.usage import Session, Usage, newest_change, newest_file

TOOL_OUTPUT = ("graphify-out", ".playwright-mcp", ".gstack")
REBUILDABLE = frozenset(
    ("node_modules", ".venv", "venv", "__pycache__", "dist", "build", "target", ".next", ".tox", ".gradle", "Pods")
)
_NOT_WORK = REBUILDABLE | {".git", *TOOL_OUTPUT}
_STANDARD = frozenset(
    ("Applications", "Desktop", "Documents", "Downloads", "Library", "Movies", "Music", "Pictures", "Public", "Videos")
)
_SYSTEM = tuple(
    Path(p) for p in ("/usr", "/etc", "/bin", "/sbin", "/opt", "/var", "/private", "/tmp", "/System", "/Library",
                      "/Applications", tempfile.gettempdir())
)  # fmt: skip
_WEAK = {"wrote", "runs", "moved"}  # on their own, not enough for a folder that only holds other projects
_NAME_LIMIT = 200


class Missing(StrEnum):
    MOVED = "moved"
    GONE = "gone"
    CANT_TELL = "can't tell"


def encode(path: Path) -> str:
    """The name Claude Code gives a project's data folder. It can't be turned back into a path."""
    return "".join(c if c.isascii() and c.isalnum() else "-" * (1 + (ord(c) > 0xFFFF)) for c in str(path))


def same_name(a: str, b: str) -> bool:
    """Whether two data folder names can belong together. Claude Code shortens long ones and adds a code."""
    return a == b if len(a) <= _NAME_LIMIT else a[:_NAME_LIMIT] == b[:_NAME_LIMIT]


def _listable(env: Env, path: Path) -> bool:
    """Whether a folder may ever be shown as a project."""
    if path in (env.home, *env.home.parents) or any(path.is_relative_to(p) for p in (env.claude_dir, env.attic_dir)):
        return False
    if path.is_relative_to(env.home):
        below = path.relative_to(env.home).parts
        hidden = any(part.startswith(".") for part in below)
        return not hidden and below[0] != "Library" and not (len(below) == 1 and below[0] in _STANDARD)
    return not any(path.is_relative_to(p) for p in _SYSTEM) and not any(p.startswith(".") for p in path.parts)


def root_of(env: Env, path: Path) -> Path | None:
    """The project a path belongs to: its repository, or else the folder itself. None if that's gone or off limits."""
    real = Path(os.path.realpath(path))
    for parent in real.parents:
        if parent.name == "worktrees" and parent.parent.name == ".claude":
            real = parent.parent.parent
            break
    for folder in (real, *real.parents):
        if folder == env.home or env.home.is_relative_to(folder):
            break
        if (folder / ".git").exists():
            return folder if _listable(env, folder) else None
    return real if _listable(env, real) and real.is_dir() else None


def _subfolders(folder: Path) -> list[Path]:
    try:
        with os.scandir(folder) as entries:
            names = [e.name for e in entries if e.is_dir(follow_symlinks=False)]
    except OSError:
        return []
    return [folder / n for n in sorted(names) if not n.startswith(".") and n not in _NOT_WORK]


def _nearby(env: Env, settings: Mapping[str, Any]) -> list[Path]:
    """Folders worth a look that Claude Code may have no record of: two levels below home, and the user's own places."""
    first = [p for p in _subfolders(env.home) if p.name not in _STANDARD]
    for place in settings["extra_places"]:
        folder = env.home / str(place).removeprefix("~/")
        first += [folder, *_subfolders(folder)] if folder.is_dir() else []
    found = dict.fromkeys(Path(os.path.realpath(p)) for folder in first for p in (folder, *_subfolders(folder)))
    return [p for p in found if _listable(env, p)]


# what Claude Code runs


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict | list):
        for inner in value.values() if isinstance(value, dict) else value:
            yield from _strings(inner)


def setup_texts(env: Env) -> list[tuple[str, str]]:
    """Every text in Claude Code's setup that may name a folder, with what it's for. Raises Unreadable."""
    data = read_dict(env.claude_json)
    recorded = data.get("projects")
    servers = [data.get("mcpServers"), dict_or_empty(env.managed_dir / "managed-mcp.json").get("mcpServers")]
    servers += [p.get("mcpServers") for p in (recorded.values() if isinstance(recorded, dict) else ()) if p]
    found = [("an MCP server runs from here", s) for s in _strings(servers)]
    markets = read_dict(env.claude_dir / "plugins/known_marketplaces.json")
    found += [("a plugin marketplace runs from here", s) for s in _strings(markets)]
    for folder in ("skills", "agents", "commands"):
        base = env.claude_dir / folder
        links = [p for p in (base, *base.glob("*"), *base.glob("*/SKILL.md")) if p.is_symlink()]
        found += [(f"a {folder[:-1]} is linked from here", os.path.realpath(p)) for p in links]
    for name in ("settings.json", "settings.local.json"):
        settings = read_dict(env.claude_dir / name)
        own = [settings.get("hooks"), settings.get("statusLine")]
        found += [("a hook or status line runs from here", s) for s in _strings(own)]
    home = str(env.home)
    tidy = [(why, re.sub(r"(?:~|\$HOME|\$\{HOME\})(?=/)", lambda _: home, text)) for why, text in found]
    return [(why, text.replace("\\ ", " ")) for why, text in tidy if "/" in text]


def _names(text: str, folder: Path) -> bool:
    return re.search(re.escape(str(folder)) + r"(?=[/\"'\s:;,)&|]|$)", text) is not None


def runs_from(env: Env, folder: Path, setup: list[tuple[str, str]] | None = None) -> list[str]:
    """What stops working when this folder is moved. Raises Unreadable when that can't be known."""
    texts = setup_texts(env) if setup is None else setup
    return list(dict.fromkeys(why for why, text in texts if _names(text, folder)))


# missing projects


def _repos_on_record(env: Env) -> dict[str, list[Path]]:
    recorded = dict_or_empty(env.claude_json).get("githubRepoPaths")
    rows = recorded.items() if isinstance(recorded, dict) else ()
    return {k.lower(): [Path(p) for p in v if isinstance(p, str)] for k, v in rows if isinstance(v, list)}


def missing_state(path: Path, env: Env, usage: Usage, projects: Sequence[Item]) -> tuple[Missing, Path | None]:
    """What became of a recorded folder that isn't there. When in doubt, say so."""
    if is_missing(path) is not True:
        return Missing.CANT_TELL, None
    on_record = _repos_on_record(env)
    key = next((k for k, held in on_record.items() if any(path.is_relative_to(p) for p in held)), None)
    last = max((s.last for s in usage.sessions if s.cwd and s.cwd.is_relative_to(path) and s.last), default=None)
    same_time = False
    for item in projects:
        remote = item.extra["repo"].remote if item.extra["repo"] else None
        same_repo = bool(key and remote and repo_key(remote) == key)
        same_name = item.path.name == path.name and not (key and remote)
        if same_repo or same_name:
            first = min((s.first for s in item.extra["sessions"] if s.first), default=None)
            if first is None or last is None or first > last:
                return Missing.MOVED, item.path
            same_time = same_time or same_repo
    if same_time or (key and all(is_missing(p) for p in on_record[key])):
        return Missing.GONE, None
    return Missing.CANT_TELL, None


# facts about one project


def _look_through(project: Path) -> tuple[datetime | None, list[tuple[Path, datetime | None]]]:
    """A project's newest file that isn't rebuildable, and the tool output in it with when that last changed."""
    output = []

    def note_output() -> Iterator[os.DirEntry[str]]:
        for entry in walk(project, _NOT_WORK):
            if entry.name in TOOL_OUTPUT and entry.is_dir(follow_symlinks=False):
                output.append(Path(entry.path))
            yield entry

    newest = newest_file(note_output())
    own = [p for p in sorted(output) if not any((q / ".git").exists() for q in _between(p, project))]
    return newest, [(p, newest_change(p)) for p in own]


def _between(path: Path, project: Path) -> list[Path]:
    return [p for p in path.parents if p != project and p.is_relative_to(project)]


def last_used(path: Path, repo: Repo | None, sessions: Sequence[Session]) -> datetime | None:
    """The latest of its last commit, its last chat, and its newest file that isn't rebuildable."""
    return _latest(_look_through(path)[0], repo, sessions)


def _latest(newest: datetime | None, repo: Repo | None, sessions: Sequence[Session]) -> datetime | None:
    times = [s.last for s in sessions] + [newest, repo.last_commit if repo else None]
    return max((t for t in times if t), default=None)


def data_folders(env: Env, usage: Usage, project: Path) -> list[Path]:
    """Claude Code's own folders for a project. Compared forwards only, so two projects may share one."""
    found = {s.path.parent for s in usage.sessions if s.cwd and root_of(env, s.cwd) == project}
    found |= {p for p in all_data_folders(env) if same_name(encode(project), p.name)}
    return sorted(found)


def all_data_folders(env: Env) -> list[Path]:
    try:
        return [p for p in (env.claude_dir / "projects").iterdir() if p.is_dir()]
    except OSError:
        return []


def _remote_key(folder: Path) -> str | None:
    found = re.search(r'\[remote "[^"]+"\][^\[]*?\burl\s*=\s*(\S+)', read_text(folder / ".git/config"))
    return repo_key(found[1]) if found else None


# the list


def opened_folders(env: Env, usage: Usage) -> set[Path]:
    """Every folder on record as opened in Claude Code, whether it still exists or not."""
    recorded = dict_or_empty(env.claude_json).get("projects")
    names = recorded if isinstance(recorded, dict) else ()
    return {Path(p) for p in names} | {s.cwd for s in usage.sessions if s.cwd}


def _links(env: Env, usage: Usage, settings: Mapping[str, Any]) -> dict[Path, set[str]]:
    """Every project folder, with why it counts as one."""
    links: dict[Path, set[str]] = defaultdict(set)
    nearby = _nearby(env, settings)
    around = set(nearby)

    def add(path: Path, why: str) -> None:
        if root := root_of(env, path):
            links[root].add(why)

    def add_file(path: Path, why: str) -> None:
        """A file says less than a folder: without a repository, use the closest folder we looked at."""
        root = root_of(env, path.parent)
        if root and not (root / ".git").exists():
            root = next((p for p in (root, *root.parents) if p in around), None)
        if root:
            links[root].add(why)

    opened = opened_folders(env, usage)
    for path in opened:
        add(path, "opened")
    data = [p.name for p in all_data_folders(env)]
    for path in {*nearby, *links}:
        if any(os.path.lexists(path / name) for name in (".claude", "CLAUDE.md", ".mcp.json")):
            add(path, "files")
        if any(same_name(encode(path), name) for name in data):
            add(path, "data")
    for path in {p for s in usage.sessions for p in s.created}:
        add_file(path, "wrote")
    try:
        setup = setup_texts(env)
    except Unreadable:
        setup = []
    for _, text in setup:
        for word in {text, *re.split(r"[\s\"';]+", text)}:
            if word.startswith("/"):
                add_file(Path(word), "runs")
    gone = [p for p in opened if root_of(env, p) is None and is_missing(p)]
    lost = {k for k, held in _repos_on_record(env).items() if any(p.is_relative_to(h) for p in gone for h in held)}
    if lost:
        for path in nearby:
            if path not in links and _remote_key(path) in lost:
                add(path, "moved")
    return links


def _same_folder_once(links: dict[Path, set[str]]) -> dict[Path, set[str]]:
    """Some disks ignore upper and lower case, so one folder can be on record under two spellings."""
    seen: dict[tuple[int, int], Path] = {}
    merged: dict[Path, set[str]] = {}
    for path in sorted(links):
        try:
            st = path.stat()
        except OSError:
            continue
        first = seen.setdefault((st.st_dev, st.st_ino), path)
        merged.setdefault(first, set()).update(links[path])
    return merged


def _rows(links: dict[Path, set[str]]) -> dict[Path, list[Path]]:
    """The folders that get a row, each with the linked folders inside it."""
    rows: dict[Path, list[Path]] = {}
    for path in sorted(links):
        holds_others = any(p != path and p.is_relative_to(path) for p in links)
        if holds_others and links[path] <= _WEAK:
            continue
        outer = [p for p in rows if path.is_relative_to(p)]
        for p in outer:
            rows[p].append(path)
        if not outer or (path / ".git").exists():
            rows[path] = []
    return rows


def _worktree_label(path: Path) -> str:
    found = re.match(r"gitdir:\s*(.+)/\.git/worktrees/", read_text(path / ".git", 4096))
    return f"worktree of {clean(Path(found[1]).name)}" if found else "worktree"


def _copies(items: Iterable[Item]) -> None:
    same: dict[str, list[Item]] = defaultdict(list)
    for item in items:
        found: Repo | None = item.extra["repo"]
        if found and not found.is_worktree:
            for key in filter(None, (found.remote and repo_key(found.remote), found.first_commit)):
                same[key].append(item)
    for group in same.values():
        for item in group:
            others = {p.path for p in group if p is not item}
            item.extra["copies"] = sorted({*item.extra["copies"], *others})
    for item in items:
        if item.extra["copies"]:
            item.labels.append(f"{len(item.extra['copies']) + 1} copies")


def _project(path: Path, links: set[str], inside: list[Path], sessions: list[Session]) -> Item:
    found = repo(path) if (path / ".git").exists() else None
    what, from_prompt = describe_project(path, sessions)
    newest, output = _look_through(path)
    item = Item(
        id=f"project:{path}",
        kind=Kind.PROJECT,
        name=clean(path.name),
        path=path,
        project=path,
        use=Use(len(sessions), _latest(newest, found, sessions)),
        what=what,
        what_from_prompt=from_prompt,
        extra={"links": links, "repo": found, "inside": inside, "copies": [], "sessions": sessions,
               "identity": found.identity if found else None, "output": output},
    )  # fmt: skip
    if found and found.is_worktree:
        item.labels.append(_worktree_label(path))
    return item


def scan_projects(env: Env, usage: Usage, settings: Mapping[str, Any]) -> list[Item]:
    links = _same_folder_once(_links(env, usage, settings))
    rows = _rows(links)
    chats: dict[Path, list[Session]] = defaultdict(list)
    for session in usage.sessions:
        root = root_of(env, session.cwd) if session.cwd else None
        if root:
            holders = [p for p in rows if root.is_relative_to(p)]
            if holders:
                chats[max(holders, key=lambda p: len(p.parts))].append(session)
    with ThreadPoolExecutor(8) as pool:
        items = list(pool.map(lambda p: _project(p, links[p], rows[p], chats[p]), sorted(rows)))
    _copies(items)
    for item in items:
        item.extra["holds_projects"] = any(p in rows for p in item.extra["inside"])
    by_path = {i.path: i for i in items}
    for path in opened_folders(env, usage):
        if root_of(env, path) is None and is_missing(path):
            state, where = missing_state(path, env, usage, items)
            if state is Missing.MOVED and where in by_path:
                by_path[where].extra["links"].add("moved")
    return items
