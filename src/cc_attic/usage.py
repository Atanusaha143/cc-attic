"""What was really used, read from Claude Code's session files."""

from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cc_attic.env import Env
from cc_attic.files import Unreadable, clean, read_dict, read_jsonl
from cc_attic.model import Use

_CWD = re.compile(rb'"cwd":"((?:[^"\\]|\\.)*)"')
_CALLS = (b'"mcp__', b'"Skill"', b'"Agent"', b'"Task"')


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


@dataclass
class Usage:
    skills: dict[str, Use] = field(default_factory=dict)
    agents: dict[str, Use] = field(default_factory=dict)
    servers: dict[str, Use] = field(default_factory=dict)
    sessions: list[Session] = field(default_factory=list)
    since: datetime | None = None  # how far back the records go
    errors: list[str] = field(default_factory=list)


def server_key(name: str) -> str:
    """An MCP server's name as it appears inside tool names."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", name)


def parse_time(value: Any) -> datetime | None:
    try:
        when = datetime.fromisoformat(value) if isinstance(value, str) else datetime.fromtimestamp(value / 1000, UTC)
    except (ValueError, TypeError, OverflowError, OSError):
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def modified(path: Path) -> datetime | None:
    try:
        return datetime.fromtimestamp(path.lstat().st_mtime, UTC)
    except OSError:
        return None


def newest_change(folder: Path) -> datetime | None:
    """When anything in a folder last changed. Browsing it in Finder doesn't count."""
    times = [modified(Path(base) / name) for base, _, files in os.walk(folder) for name in files if name != ".DS_Store"]
    return max((t for t in times if t), default=modified(folder))


def _last_time(path: Path) -> datetime | None:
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


class _Calls:
    """Calls by kind and name, each counted once even when a forked chat repeats it."""

    def __init__(self) -> None:
        self.found: dict[tuple[str, str], dict[str, datetime | None]] = defaultdict(dict)

    def add(self, block: dict[str, Any], when: datetime | None) -> None:
        name, given = block.get("name"), block.get("input")
        if not isinstance(name, str) or not isinstance(given, dict):
            return
        if name.startswith("mcp__"):
            key = ("server", name.split("__")[1])
        elif name == "Skill":
            key = ("skill", str(given.get("skill", "")).lstrip("/"))
        elif name in ("Agent", "Task"):
            key = ("agent", str(given.get("subagent_type") or "general-purpose"))
        else:
            return
        self.found[key].setdefault(str(block.get("id")), when)

    def uses(self, kind: str) -> dict[str, Use]:
        return {
            name: Use(len(calls), max((t for t in calls.values() if t), default=None))
            for (k, name), calls in self.found.items()
            if k == kind
        }


def _read(path: Path, session: Session, calls: _Calls) -> None:
    seen: set[bytes] = set()

    def want(line: bytes) -> bool:
        cwd = _CWD.search(line)
        new_cwd = bool(cwd) and cwd.group(1) not in seen
        if new_cwd:
            seen.add(cwd.group(1))
        return (
            new_cwd
            or (not session.prompt and b'"type":"user"' in line)
            or (b'"tool_use"' in line and any(c in line for c in _CALLS))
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
                    calls.add(block, when)


def scan_usage(env: Env) -> Usage:
    usage, calls = Usage(), _Calls()
    projects = env.claude_dir / "projects"
    sessions: dict[Path, Session] = {}
    unread = 0
    for path in sorted(projects.glob("*/*.jsonl")):
        session = Session(path.stem, path)
        try:
            _read(path, session, calls)
            session.last = _last_time(path) or modified(path)
        except FileNotFoundError:
            continue  # Claude Code removed it just now
        except OSError:
            unread += 1
            continue
        sessions[path.with_suffix("")] = session
    for path in sorted(projects.glob("*/*/subagents/**/*.jsonl")):
        parent = projects.joinpath(*path.relative_to(projects).parts[:2])
        helper = Session(path.stem, path)
        try:
            _read(path, helper, calls)
        except OSError:
            unread += 1
            continue
        if parent in sessions:
            sessions[parent].created |= helper.created
    if unread:
        usage.errors.append(f"couldn't read {unread} session files")
    usage.sessions = list(sessions.values())
    usage.since = min((m for s in usage.sessions if (m := modified(s.path))), default=None)
    usage.agents, usage.servers, usage.skills = calls.uses("agent"), calls.uses("server"), calls.uses("skill")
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
