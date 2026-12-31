"""Finds the projects that have something to do with Claude Code, and what became of the missing ones."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import tempfile
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from cc_attic.describe import describe_project
from cc_attic.env import Env
from cc_attic.files import (
    REBUILDABLE,
    TOOL_OUTPUT,
    Unreadable,
    clean,
    identity,
    is_missing,
    is_within,
    read_dict,
    read_text,
    walk,
)
from cc_attic.gitinfo import Repo, repo, repo_key
from cc_attic.model import Item, Kind, Use
from cc_attic.scan.plugins import dict_or_empty
from cc_attic.shell import programs
from cc_attic.usage import Session, Usage, newest_change, newest_file

_NOT_WORK = REBUILDABLE | {".git", *TOOL_OUTPUT}
STANDARD = frozenset(
    ("Applications", "Desktop", "Documents", "Downloads", "Library", "Movies", "Music", "Pictures", "Public", "Videos")
)
_STANDARD = frozenset(n.casefold() for n in STANDARD)
WORKTREE, HAS_WORKTREES = "this is a git worktree", "other git worktrees depend on it"
LINKED = "Claude Code's own files are linked from here"
THEIRS_LINKED = "another project's setup is linked from here"
SKILL_LINKED = "a skill is linked from here"
_LINKED_KINDS = {
    "skills": SKILL_LINKED,
    "agents": "an agent is linked from here",
    "commands": "a command is linked from here",
}
_SERVER, _HOOK = "an MCP server runs from here", "a hook or status line runs from here"
_SETTING, _READ = "a setting names something in here", "a CLAUDE.md file reads something in here"
_RUNS = (_SERVER, _HOOK, _SETTING)
# settings that work just as well without the folders they name
_ALLOWED = ("permissions", "sandbox", "autoMode", "claudeMdExcludes")
_MEMORY_FILES = ("CLAUDE.md", "CLAUDE.local.md")
_BULK = ("projects", "plugins", "file-history", "shell-snapshots", "paste-cache", "session-env", "jobs", "todos")
_PATH_STARTS = re.compile(r"/(?=[^/\s])")
_PATH_ENDS = re.compile(r"[\s\"'`:;,)(&|<>}\]?#@*=$%!]")
_IMPORT = re.compile(r"(?:^|(?<=\s))@((?:\\ |\S)+)", re.MULTILINE)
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
        return (
            not hidden
            and below[0].casefold() != "library"
            and not (len(below) == 1 and below[0].casefold() in _STANDARD)
        )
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
    first = [p for p in _subfolders(env.home) if p.name not in STANDARD]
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


@dataclass(frozen=True)
class Need:
    """Something in Claude Code's setup that names a file or folder."""

    why: str
    text: str
    owner: Path | None = None  # the project whose own setup says so
    places: frozenset[tuple[int, int]] = frozenset()  # what it names, and the folders around that


def _named(text: str) -> Iterator[Path]:
    """The files and folders in a text, as far as they exist. A name can hold spaces, so the disk decides where it
    ends."""
    for start in _PATH_STARTS.finditer(text):
        place = Path("/")
        for part in filter(None, text[start.end() :].split("/")):
            ends = [len(part), *reversed([m.start() for m in _PATH_ENDS.finditer(part)])]
            found = next((part[:end] for end in ends if end and os.path.lexists(place / part[:end])), None)
            if found is None:
                break
            place /= found
            if found != part:
                break
        yield place


def _need(env: Env, why: str, text: str, owner: Path | None = None) -> Need:
    """`owner` is the project whose own setup says so."""
    named = [p for name in programs(text) if (p := shutil.which(name, path=env.path))] if why in _RUNS else []
    known = {"~": env.home, r"\$HOME": env.home, r"\$\{HOME\}": env.home}
    if owner:
        known |= {r"\$CLAUDE_PROJECT_DIR": owner, r"\$\{CLAUDE_PROJECT_DIR\}": owner}
    for start, folder in known.items():
        text = re.sub(start + r"[\"']?(?=/)", lambda _, to=str(folder): to, text)
    text = text.replace("\\ ", " ")
    if owner:
        text = re.sub(r"(?<![\w./-])(?=\.\.?/)", lambda _: f"{owner}/", text)
    places = {place for t in {text, unquote(text), *named} for place in _named(t)}
    around = {identity(p) for place in places for q in (place, Path(os.path.realpath(place)))
              for p in (q, *q.parents)}  # fmt: skip
    return Need(why, text, owner, frozenset(i for i in around if i))


def _links_below(folder: Path, *skip: str) -> list[Path]:
    """The links in a folder, at any depth, or the folder itself when it's one."""
    if folder.is_symlink():
        return [folder]
    return [Path(e.path) for e in walk(folder, ("node_modules", ".git", *skip)) if e.is_symlink()]


def _leads_to(link: Path) -> set[str]:
    """Where a link ends, and where it goes first when that is another link."""
    return {os.path.realpath(link), os.path.normpath(link.parent / os.readlink(link))}


def _said(settings: Mapping[str, Any]) -> list[tuple[str, str]]:
    """What the settings run or read."""
    runs = {k: v for k, v in settings.items() if k in ("hooks", "statusLine")}
    rest = {k: v for k, v in settings.items() if k not in runs and k not in _ALLOWED}
    return [(_HOOK, s) for s in _strings(runs)] + [(_SETTING, s) for s in _strings(rest)]


def _imports(env: Env, file: Path) -> set[str]:
    """The files that a CLAUDE.md reads with @, and those that these read."""
    waiting: list[Path] = [file]
    read: set[Path] = set()
    while waiting:
        now = waiting.pop()
        for name in _IMPORT.findall(read_text(now)) if now.is_file() else ():
            name = name.replace("\\ ", " ")
            found = Path(os.path.normpath(env.home / name[2:] if name.startswith("~/") else now.parent / name))
            if found not in read:
                read.add(found)
                waiting.append(found)
    return {str(p) for p in read - {file}}


def _project_needs(env: Env, project: Path) -> list[Need]:
    """What a project's own setup runs, reads and links to."""
    own = project / ".claude"
    found = [(_SERVER, s) for s in _strings(dict_or_empty(project / ".mcp.json").get("mcpServers"))]
    found += [(_READ, s) for name in _MEMORY_FILES for s in _imports(env, project / name)]
    links = [p for p in (project / name for name in (*_MEMORY_FILES, "AGENTS.md", ".mcp.json")) if p.is_symlink()]
    if identity(own) != identity(env.claude_dir):  # as it is for the home folder
        for name in ("settings.json", "settings.local.json"):
            found += _said(dict_or_empty(own / name))
        links += _links_below(own, "worktrees")
    found += [(THEIRS_LINKED, s) for link in links for s in _leads_to(link)]
    return [_need(env, why, text, project) for why, text in found]


def _own_links(env: Env) -> list[tuple[str, Path]]:
    """Claude Code's own files that are links, with what they are."""
    base = env.claude_dir
    links = [(LINKED, p) for p in (env.claude_json, base) if p.is_symlink()]
    for place in base.iterdir() if base.is_dir() else ():
        if place.name not in _BULK or place.is_symlink():
            links += [(_LINKED_KINDS.get(place.name, LINKED), p) for p in _links_below(place)]
    several = [
        p for pattern in ("projects/*", "plugins/*", "plugins/*/*") for p in base.glob(pattern) if p.is_symlink()
    ]
    several += [p for memory in base.glob("projects/*/memory") for p in _links_below(memory)]
    return links + [(LINKED, p) for p in several]


def setup_needs(env: Env, listed: Iterable[Path] = ()) -> list[Need]:
    """Everything that may name a folder in Claude Code's setup, and in that of the projects. Raises Unreadable."""
    data, base = read_dict(env.claude_json), env.claude_dir
    recorded = data.get("projects")
    projects = recorded if isinstance(recorded, dict) else {}
    servers = [data.get("mcpServers"), dict_or_empty(env.managed_dir / "managed-mcp.json").get("mcpServers")]
    servers += [p.get("mcpServers") for p in projects.values() if isinstance(p, dict)]
    found = [(_SERVER, s) for s in _strings(servers)]
    found += [
        ("a plugin marketplace runs from here", s)
        for s in _strings(read_dict(base / "plugins/known_marketplaces.json"))
    ]
    for name in ("settings.json", "settings.local.json"):
        found += _said(read_dict(base / name))
    found += [(_READ, s) for s in _imports(env, base / "CLAUDE.md")]
    found += [(why, s) for why, link in _own_links(env) for s in _leads_to(link)]
    needs = [_need(env, why, text) for why, text in found]
    for project in {*map(Path, projects), *listed}:
        needs += _project_needs(env, project)
    return needs


def runs_from(env: Env, folder: Path, needs: list[Need] | None = None) -> list[str]:
    """What stops working when this file or folder is moved. Raises Unreadable when that can't be known."""
    here = identity(folder)
    found = [n for n in (setup_needs(env) if needs is None else needs) if here in n.places]
    return list(dict.fromkeys(n.why for n in found if n.owner is None or not is_within(n.owner, folder)))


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


def look_through(project: Path) -> tuple[datetime | None, list[tuple[Path, datetime | None]]]:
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
    return _latest(look_through(path)[0], repo, sessions)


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
        needs = [n for n in setup_needs(env) if n.owner is None]
    except Unreadable:
        needs = []
    for need in needs:
        for word in {need.text, *re.split(r"[\s\"';]+", need.text)}:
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


def _worktree_of(path: Path) -> Path | None:
    found = re.match(r"gitdir:\s*(.+)/\.git/worktrees/", read_text(path / ".git", 4096))
    return Path(os.path.normpath(path / found[1])) if found else None


def _typed(env: Env, path: Path) -> str:
    """A path as it can be typed into a terminal."""
    quoted = shlex.quote(str(path))
    return env.short(path) if quoted == str(path) else quoted


def _lock_worktrees(env: Env, item: Item, found: Repo) -> None:
    """Moving one breaks its link to the repository, and only git could mend that."""
    if found.is_worktree:
        main = _worktree_of(item.path)
        item.lock = WORKTREE
        item.labels.append(f"worktree of {clean(main.name)}" if main else "worktree")
        if main:
            item.extra["command"] = f"git -C {_typed(env, main)} worktree remove {_typed(env, item.path)}"
    elif found.linked:
        item.lock = HAS_WORKTREES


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


def _project(env: Env, path: Path, links: set[str], inside: list[Path], sessions: list[Session]) -> Item:
    found = repo(path) if (path / ".git").exists() else None
    what, from_prompt = describe_project(path, sessions)
    newest, output = look_through(path)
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
               "identity": found.identity if found else None, "output": output, "newest": newest},
    )  # fmt: skip
    if found:
        _lock_worktrees(env, item, found)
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
        items = list(pool.map(lambda p: _project(env, p, links[p], rows[p], chats[p]), sorted(rows)))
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
