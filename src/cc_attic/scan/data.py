"""What Claude Code itself stores: versions, background jobs, caches, and what missing projects left behind."""

from __future__ import annotations

import os
import re
import sys
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from cc_attic.describe import describe_chats
from cc_attic.env import Env
from cc_attic.files import Unreadable, clean, disk_size, is_missing, read_dict, read_json, read_jsonl, walk
from cc_attic.model import Item, Kind, Use
from cc_attic.scan.parts import PROTECTED, chat_paths
from cc_attic.scan.projects import all_data_folders, encode, missing_state, opened_folders, root_of, same_name
from cc_attic.usage import Session, Usage, modified, newest_change, parse_time, running

# Whether Claude Code copes with a job folder that was moved away and put back. Not tested yet, so jobs stay locked.
JOBS_CAN_MOVE = False
NOT_CHECKED = "not checked yet"
RUNNING = "running now"


def _number(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version))


def _versions(env: Env) -> list[Item]:
    try:
        found = sorted((p for p in env.versions_dir.iterdir() if p.name[:1].isdigit()), key=lambda p: _number(p.name))
    except OSError:
        return []
    current = Path(os.path.realpath(env.claude_link))
    known = current.parent == Path(os.path.realpath(env.versions_dir)) and current.exists()
    older = [p for p in found if _number(p.name) < _number(current.name)] if known else []
    live = {version for _, _, version in running(env)}

    def lock(path: Path) -> str | None:
        if not known:
            return "can't tell which version is in use"
        if path.name == current.name:
            return "current version"
        if path.name in live:
            return RUNNING
        if path not in older:
            return "newer than the current version"
        return "kept as the previous version" if path == older[-1] else None

    return [
        Item(f"version:{p.name}", Kind.VERSION, clean(p.name), path=p, added=modified(p), lock=lock(p),
             what="An installed version of Claude Code")
        for p in found
    ]  # fmt: skip


def _pins(env: Env) -> set[str]:
    try:
        pins = read_json(env.claude_dir / "jobs/pins.json")
    except Unreadable:
        return set()
    return {str(p) for p in pins} if isinstance(pins, list | dict) else set()


def _job(folder: Path, live: set[str], pinned: bool, chats: set[str]) -> Item:
    item = Item(f"job:{folder.name}", Kind.JOB, clean(folder.name), path=folder)
    try:
        record = read_dict(folder / "state.json")
    except Unreadable:
        record, item.lock = {}, "its record can't be read"
    # A forked job is called "<name> ⑂ <request>". The request is private text.
    item.name = clean(str(record.get("name") or "").partition("⑂")[0]) or item.name
    item.what, item.what_from_prompt = clean(str(record.get("intent") or "")), True
    cwd = Path(record["cwd"]) if isinstance(record.get("cwd"), str) else None
    item.project = cwd
    item.added = parse_time(record.get("createdAt"))
    changed = [t for t in (newest_change(folder), parse_time(record.get("updatedAt"))) if t]
    item.use = Use(1, max(changed, default=None))
    copy = folder / "parent-transcript.jsonl"
    known = {str(copy), str(folder / "state.json"), str(folder / "timeline.jsonl")}
    files = [e.path for e in walk(folder) if e.path not in known and not e.is_dir(follow_symlinks=False)]
    whole, own = disk_size(folder), sum(disk_size(Path(f)) or 0 for f in files)
    origin = record.get("forkParentSessionId")
    state = str(record.get("state") or "")
    item.size = whole
    item.extra = {
        "state": state,
        "pinned": pinned,
        "has_chat_copy": copy.exists(),
        "last_copy": copy.exists() and origin not in chats,
        "own_files": own,
        "only_copy": own > 0 or whole is None,
    }
    if item.extra["last_copy"]:
        item.labels.append("last copy of the chat it was started from")
    if own:
        item.labels.append("has working files of its own")
    if state == "blocked" and item.use.last:
        item.reason = f"waiting for you since {item.use.last:%b} {item.use.last.day}"
    if record.get("sessionId") in live or folder.name in live:
        item.lock = RUNNING
    elif cwd and ".claude/worktrees/" in str(cwd) and is_missing(cwd) is not True:
        item.lock = f"it has a worktree. Use: claude rm {folder.name}"
    elif not JOBS_CAN_MOVE:
        item.lock = item.lock or NOT_CHECKED
    return item


def _jobs(env: Env, usage: Usage) -> list[Item]:
    live, pins = {sid for sid, _, _ in running(env)}, _pins(env)
    chats = {s.id for s in usage.sessions}
    folders = sorted(p for p in (env.claude_dir / "jobs").glob("[!.]*") if p.is_dir() and not p.is_symlink())
    return [_job(p, live, p.name in pins, chats) for p in folders]


def _started(env: Env) -> list[datetime]:
    """When the chats that are open now were started."""
    records = []
    for path in (env.claude_dir / "sessions").glob("*.json"):
        try:
            records.append(parse_time(read_dict(path).get("startedAt")) or modified(path))
        except Unreadable:
            records.append(modified(path))
    return [r for r in records if r]


def _pasted_and_used(env: Env) -> set[str] | None:
    """Pastes the prompt history still points to. None when the history can't be read."""
    try:
        rows = read_jsonl(env.claude_dir / "history.jsonl", lambda line: b'"contentHash"' in line)
        pasted = [
            p for row in rows if isinstance(row.get("pastedContents"), dict) for p in row["pastedContents"].values()
        ]
    except OSError:
        return None
    return {str(p.get("contentHash")) for p in pasted if isinstance(p, dict)}


def _caches(env: Env, limit: datetime) -> list[Item]:
    used = _pasted_and_used(env)
    before = min([limit, *_started(env)])
    rows = [
        ("shell-snapshots", "Shell snapshots", "Copies of your shell settings from old chats", before),
        ("telemetry", "Telemetry", "Usage reports that were never sent", limit),
        ("paste-cache", "Pasted text", "Long text you pasted, no longer in your prompt history", limit),
    ]
    items = []
    for folder, name, what, oldest in rows:
        found = sorted(p for p in (env.claude_dir / folder).glob("[!.]*") if p.is_file() and not p.is_symlink())
        old = [(p, when) for p in found if (when := modified(p)) and when < oldest]
        if folder == "paste-cache":
            old = [(p, when) for p, when in old if used is not None and p.stem not in used]
        if old:
            item = Item(f"cache:{folder}", Kind.CACHE, name, path=env.claude_dir / folder, what=what)
            item.use = Use(len(old), max(when for _, when in old))
            item.extra["paths"] = [p for p, _ in old]
            items.append(item)
    desktop = env.home / "Library/Application Support/Claude"
    if sys.platform == "darwin" and desktop.is_dir():
        what = "Data of the Claude desktop app. Manage it in that app"
        items.append(Item("cache:desktop", Kind.CACHE, "Claude desktop app", path=desktop, what=what))
        items[-1].lock = "shown for information"
    return items


def _orphan_chats(env: Env, usage: Usage, projects: Sequence[Item]) -> list[Item]:
    groups: dict[Path, list[Session]] = defaultdict(list)
    for session in usage.sessions:
        if session.cwd and root_of(env, session.cwd) is None and is_missing(session.cwd) is not False:
            groups[session.cwd].append(session)
    live = {sid for sid, _, _ in running(env)}
    items = []
    for cwd, chats in sorted(groups.items()):
        state, where = missing_state(cwd, env, usage, projects)
        item = Item(f"chats:{cwd}", Kind.ORPHAN_CHATS, clean(env.short(cwd)), path=cwd, project=cwd)
        item.use = Use(len(chats), max((s.last for s in chats if s.last), default=None))
        item.what, item.what_from_prompt = describe_chats(chats), True
        item.lock = RUNNING if any(s.id in live for s in chats) else None
        item.labels = [f"looks moved to {env.short(where)}"] if where else []
        item.extra = {"state": state, "where": where, "sessions": chats}
        item.extra["paths"] = [p for s in chats for p in chat_paths(env, s)]
        items.append(item)
    return items


def _memory_left_behind(env: Env, usage: Usage, projects: Sequence[Item]) -> list[Item]:
    on_record = {env.home, *opened_folders(env, usage), *(p.path for p in projects)}
    items = []
    for folder in all_data_folders(env):
        files = sorted(p for p in (folder / "memory").rglob("*") if p.is_file())
        owners = sorted(p for p in on_record if same_name(encode(p), folder.name))
        if files and all(is_missing(p) for p in owners):
            name = clean(env.short(owners[0])) if owners else "project unknown"
            item = Item(f"memory:{folder.name}", Kind.MEMORY, name, path=folder / "memory", lock=PROTECTED)
            item.what = f"What Claude remembered about a project that isn't there any more ({len(files)} files)"
            item.added = newest_change(folder / "memory")
            where = missing_state(owners[0], env, usage, projects)[1] if owners else None
            item.labels = [f"looks moved to {env.short(where)}"] if where else []
            item.extra["paths"] = files
            items.append(item)
    return items


def scan_data(
    env: Env, usage: Usage, projects: Sequence[Item], settings: Mapping[str, Any], now: datetime
) -> list[Item]:
    return [
        *_versions(env),
        *_jobs(env, usage),
        *_caches(env, now - timedelta(days=settings["data_days"])),
        *_orphan_chats(env, usage, projects),
        *_memory_left_behind(env, usage, projects),
    ]
