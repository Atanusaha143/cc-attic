"""What was really used, read from Claude Code's session files."""

from __future__ import annotations

import json
import os
import re
import time
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cc_attic.env import Env
from cc_attic.files import Unreadable, clean, parse_time, read_dict, read_jsonl, read_text, walk
from cc_attic.model import Use
from cc_attic.shell import Terminal, paths, programs, read_terminal
from cc_attic.store import write_private

_CWD = re.compile(rb'"cwd":"((?:[^"\\]|\\.)*)"')
_FORMAT = 2  # change it when a cached chat holds something else
_LOOKS_AROUND = 3  # a chat that reads more skills than this is only looking through them


@dataclass
class Session:
    id: str
    path: Path
    cwd: Path | None = None
    cwds: set[Path] = field(default_factory=set)
    first: datetime | None = None
    last: datetime | None = None
    prompt: str = ""
    created: set[Path] = field(default_factory=set)  # files Claude created
    files: dict[str, float] = field(default_factory=dict)  # files and folders Claude looked at, and when it last did
    programs: dict[str, float] = field(default_factory=dict)  # programs it ran
    guides: dict[str, float] = field(default_factory=dict)  # skills, agents and commands it read itself


@dataclass
class Usage:
    skills: dict[str, Use] = field(default_factory=dict)
    agents: dict[str, Use] = field(default_factory=dict)
    servers: dict[str, Use] = field(default_factory=dict)
    sessions: list[Session] = field(default_factory=list)
    since: datetime | None = None  # how far back the records go
    looks: list[dict[str, float]] = field(default_factory=list)  # what each chat looked at, its subagents included
    files: dict[str, datetime] = field(default_factory=dict)  # the same for all chats, set once projects are known
    programs: dict[str, datetime] = field(default_factory=dict)
    guides: dict[str, datetime] = field(default_factory=dict)
    typed: dict[str, datetime] = field(default_factory=dict)  # commands such as /ship, without the /
    folders: dict[str, datetime] = field(default_factory=dict)  # where prompts were typed
    terminal: Terminal | None = None  # None when it must not be read
    errors: list[str] = field(default_factory=list)


def server_key(name: str) -> str:
    """An MCP server's name as it appears inside tool names."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", name)


def modified(path: Path) -> datetime | None:
    try:
        return datetime.fromtimestamp(path.lstat().st_mtime, UTC)
    except OSError:
        return None


def newest_file(entries: Iterable[os.DirEntry[str]]) -> datetime | None:
    """When the last of these files changed. Browsing a folder in Finder doesn't count."""
    newest = 0.0
    for entry in entries:
        if entry.name != ".DS_Store" and not entry.is_dir(follow_symlinks=False):
            try:
                newest = max(newest, entry.stat(follow_symlinks=False).st_mtime)
            except OSError:
                continue
    return datetime.fromtimestamp(newest, UTC) if newest else None


def newest_change(folder: Path) -> datetime | None:
    """When anything in a folder last changed."""
    return newest_file(walk(folder)) or modified(folder)


def last_time(path: Path) -> datetime | None:
    """The time on the last line that has one."""
    with path.open("rb") as file:
        file.seek(max(0, path.stat().st_size - 256_000))
        for line in reversed(file.read().splitlines()):
            if b'"timestamp"' in line:
                try:
                    if when := parse_time(json.loads(line).get("timestamp")):
                        return when
                except (ValueError, AttributeError):
                    continue
    return None


def _prompt(row: dict[str, Any]) -> str:
    """The text of a message the user typed, or "" for anything injected."""
    if row.get("type") != "user" or row.get("isMeta") or row.get("isCompactSummary"):
        return ""
    message = row.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):
        content = next((b.get("text") for b in content if isinstance(b, dict) and b.get("type") == "text"), None)
    return clean(content) if isinstance(content, str) and not content.lstrip().startswith("<") else ""


Call = tuple[str, str, str, float | None]  # kind, name, id, time


def _call(block: dict[str, Any], when: datetime | None) -> Call | None:
    name, given = block.get("name"), block.get("input")
    if not isinstance(name, str) or not isinstance(given, dict):
        return None
    if name.startswith("mcp__"):
        kind, name = "server", name.split("__")[1]
    elif name == "Skill":
        kind, name = "skill", str(given.get("skill", "")).lstrip("/")
    elif name in ("Agent", "Task"):
        kind, name = "agent", str(given.get("subagent_type") or "general-purpose")
    else:
        return None
    return kind, name, str(block.get("id")), when.timestamp() if when else None


_GUIDE = re.compile(r"/skills/[^/]+/SKILL\.md$|/(?:agents|commands)/.+\.md$")


def _note(session: Session, block: dict[str, Any], home: str, folder: str, when: float) -> None:
    """Which files and programs a tool call used."""
    given = block.get("input")
    if not isinstance(given, dict):
        return
    seen = {v for k in ("file_path", "notebook_path", "path") if isinstance(v := given.get(k), str)}
    seen = {os.path.normpath(os.path.join(folder, p)) for p in seen if p}
    if block.get("name") == "Read":
        session.guides |= {p: when for p in seen if _GUIDE.search(p)}
    if block.get("name") == "Bash" and isinstance(given.get("command"), str):
        seen |= paths(given["command"], home, folder)
        session.programs |= dict.fromkeys(programs(given["command"]), when)
    session.files |= dict.fromkeys(seen, when)


def _uses(calls: Iterable[Call]) -> dict[str, dict[str, Use]]:
    """Uses by kind and name. Each call counts once, even when a forked chat repeats it."""
    found: dict[tuple[str, str], dict[str, float | None]] = defaultdict(dict)
    for kind, name, call_id, when in calls:
        found[kind, name].setdefault(call_id, when)
    out: dict[str, dict[str, Use]] = defaultdict(dict)
    for (kind, name), times in found.items():
        last = max((t for t in times.values() if t is not None), default=None)
        out[kind][name] = Use(len(times), datetime.fromtimestamp(last, UTC) if last is not None else None)
    return out


def _read(path: Path, home: str) -> tuple[Session, list[Call]]:
    session, calls = Session(path.stem, path), []
    seen: set[bytes] = set()

    def want(line: bytes) -> bool:
        cwd = _CWD.search(line)
        new_cwd = bool(cwd) and cwd.group(1) not in seen
        if new_cwd:
            seen.add(cwd.group(1))
        return (
            new_cwd
            or (not session.prompt and b'"type":"user"' in line)
            or b'"tool_use"' in line
            or (b'"attachment"' in line and b'"filename"' in line)
            or (b'"toolUseResult"' in line and b'"type":"create"' in line)
        )

    for row in read_jsonl(path, want):
        when = parse_time(row.get("timestamp"))
        session.first = session.first or when
        if isinstance(row.get("cwd"), str):
            session.cwd = session.cwd or Path(row["cwd"])
            session.cwds.add(Path(row["cwd"]))
        session.prompt = session.prompt or _prompt(row)
        result = row.get("toolUseResult")
        if isinstance(result, dict) and result.get("type") == "create" and isinstance(result.get("filePath"), str):
            session.created.add(Path(result["filePath"]))
        message = row.get("message")
        if row.get("type") == "assistant" and isinstance(message, dict) and isinstance(message.get("content"), list):
            for block in message["content"]:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    if call := _call(block, when):
                        calls.append(call)
                    if when:
                        _note(session, block, home, str(row.get("cwd") or ""), when.timestamp())
        attached = row.get("attachment")
        if when and isinstance(attached, dict) and isinstance(attached.get("filename"), str):
            session.files[os.path.normpath(attached["filename"])] = when.timestamp()
    if len(session.guides) > _LOOKS_AROUND:
        session.guides = {}
    session.last = last_time(path) or modified(path)
    return session, calls


# Reading every chat takes seconds, and old ones don't change. So what was found in each is kept in the app's folder.


def _pack(session: Session, calls: list[Call]) -> dict[str, Any]:
    return {
        "id": session.id,
        "cwd": str(session.cwd) if session.cwd else None,
        "cwds": sorted(map(str, session.cwds)),
        "first": session.first.timestamp() if session.first else None,
        "last": session.last.timestamp() if session.last else None,
        "prompt": session.prompt,
        "created": sorted(map(str, session.created)),
        "files": session.files,
        "programs": session.programs,
        "guides": session.guides,
        "calls": calls,
    }


def _unpack(path: Path, row: dict[str, Any]) -> tuple[Session, list[Call]]:
    first, last = (datetime.fromtimestamp(row[k], UTC) if row[k] is not None else None for k in ("first", "last"))
    cwd = Path(row["cwd"]) if row["cwd"] else None
    cwds, created = ({Path(p) for p in row[k]} for k in ("cwds", "created"))
    seen = (row["files"], row["programs"], row["guides"])
    session = Session(row["id"], path, cwd, cwds, first, last, row["prompt"], created, *seen)
    return session, [tuple(c) for c in row["calls"]]


class _Cache:
    def __init__(self, path: Path, home: Path) -> None:
        self._path, self._home = path, str(home)
        try:
            saved = read_dict(path)
        except Unreadable:
            saved = {}
        chats = saved.get("chats") if saved.get("format") == _FORMAT else None
        self._known: dict[str, Any] = chats if isinstance(chats, dict) else {}
        self._now: dict[str, Any] = {}
        self._changed = False

    def read(self, path: Path) -> tuple[Session, list[Call]]:
        st = path.stat()
        stamp = [st.st_size, st.st_mtime_ns]
        row = self._known.get(str(path))
        try:
            if row["stamp"] == stamp:
                found = _unpack(path, row)
                self._now[str(path)] = row
                return found
        except (TypeError, KeyError, ValueError, OverflowError):
            pass  # not there, or not understood
        found = _read(path, self._home)
        self._now[str(path)] = {"stamp": stamp, **_pack(*found)}
        self._changed = True
        return found

    def save(self) -> None:
        if self._changed or self._now.keys() != self._known.keys():
            write_private(self._path, {"format": _FORMAT, "chats": self._now})


def latest(found: Iterable[dict[str, float]]) -> dict[str, datetime]:
    out: dict[str, float] = {}
    for seen in found:
        for name, when in seen.items():
            if when > out.get(name, 0):
                out[name] = when
    return {name: datetime.fromtimestamp(when, UTC) for name, when in out.items()}


def _read_prompts(env: Env, usage: Usage) -> None:
    """Claude Code's own list of what the user typed. It goes back further than the chats. Only read, never changed."""
    typed: list[dict[str, float]] = []
    folders: list[dict[str, float]] = []
    try:
        for row in read_jsonl(env.claude_dir / "history.jsonl", lambda line: b'"timestamp"' in line):
            when = parse_time(row.get("timestamp"))
            if when is None:
                continue
            if command := re.match(r"/([\w:-]+)", str(row.get("display", ""))):
                typed.append({command[1]: when.timestamp()})
            if isinstance(row.get("project"), str):
                folders.append({os.path.normpath(row["project"]): when.timestamp()})
    except OSError:
        return
    usage.typed, usage.folders = latest(typed), latest(folders)


def scan_usage(env: Env, terminal: bool = True) -> Usage:
    usage, cache = Usage(), _Cache(env.attic_dir / "chats.json", env.home)
    projects = env.claude_dir / "projects"
    sessions: dict[Path, Session] = {}
    calls: list[Call] = []
    every: list[Session] = []
    looks: dict[Path, dict[str, float]] = defaultdict(dict)
    unread = 0
    for path in [*sorted(projects.glob("*/*.jsonl")), *sorted(projects.glob("*/*/subagents/**/*.jsonl"))]:
        try:
            session, made = cache.read(path)
        except FileNotFoundError:
            continue  # Claude Code removed it just now
        except OSError:
            unread += 1
            continue
        calls += made
        every.append(session)
        inside = path.relative_to(projects).parts
        chat = looks[projects.joinpath(*inside[:2]).with_suffix("")]
        chat |= {name: max(when, chat.get(name, 0)) for name, when in session.files.items()}
        if len(inside) == 2:
            sessions[path.with_suffix("")] = session
        elif parent := sessions.get(projects.joinpath(*inside[:2])):
            parent.created |= session.created
    cache.save()
    if unread:
        usage.errors.append(f"couldn't read {unread} session files")
    usage.sessions = list(sessions.values())
    usage.since = min((m for s in usage.sessions if (m := modified(s.path))), default=None)
    usage.looks = list(looks.values())
    usage.programs, usage.guides = latest(s.programs for s in every), latest(s.guides for s in every)
    _read_prompts(env, usage)
    usage.terminal = read_terminal(env) if terminal else None
    uses = _uses(calls)
    usage.agents, usage.servers, usage.skills = uses["agent"], uses["server"], uses["skill"]
    try:
        recorded = read_dict(env.claude_json).get("skillUsage")
    except Unreadable:
        usage.errors.append(f"couldn't read {env.short(env.claude_json)}")
        recorded = None
    for name, row in recorded.items() if isinstance(recorded, dict) else ():
        if isinstance(row, dict) and isinstance(row.get("usageCount"), int):
            known = usage.skills.get(name, Use(0, None))
            times = [t for t in (known.last, parse_time(row.get("lastUsedAt"))) if t]
            usage.skills[name] = Use(max(known.count, row["usageCount"]), max(times, default=None))
    return usage


def _alive(pid: Any) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def unknown_chats(env: Env) -> bool:
    """Whether a chat may be open whose record can't be read. One from long ago doesn't count."""
    for path in (*(env.claude_dir / "sessions").glob("*.json"), env.claude_dir / "daemon/roster.json"):
        try:
            read_dict(path)
        except Unreadable:
            pid = re.search(r'"pid"\s*:\s*(\d+)', read_text(path))
            changed = modified(path)
            if _alive(int(pid[1])) if pid else changed and time.time() - changed.timestamp() < 86400:
                return True
    return False


def running(env: Env) -> list[tuple[str, Path, str]]:
    """Chats that are open right now: session id, folder, Claude Code version."""
    rows: list[Any] = []
    for path in sorted((env.claude_dir / "sessions").glob("*.json")):
        try:
            rows.append(read_dict(path))
        except Unreadable:
            continue
    try:
        workers = read_dict(env.claude_dir / "daemon/roster.json").get("workers")
        rows += workers.values() if isinstance(workers, dict) else []
    except Unreadable:
        pass
    return [
        (str(r.get("sessionId", "")), Path(str(r.get("cwd", "/"))), str(r.get("version") or r.get("cliVersion") or ""))
        for r in rows
        if isinstance(r, dict) and _alive(r.get("pid"))
    ]
