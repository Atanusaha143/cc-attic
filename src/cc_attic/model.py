"""The one kind of thing the whole app works with."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any


class Kind(StrEnum):
    SKILL = "skill"
    AGENT = "agent"
    COMMAND = "command"
    PLUGIN = "plugin"
    MARKETPLACE = "marketplace"
    MCP = "mcp"
    PROJECT = "project"
    CHAT = "chat"
    DOC = "doc"
    OUTPUT = "output"
    SETUP = "setup"
    MEMORY = "memory"
    VERSION = "version"
    JOB = "job"
    CACHE = "cache"
    ORPHAN_CHATS = "orphan_chats"


BY_COMMAND = (Kind.PLUGIN, Kind.MCP, Kind.MARKETPLACE)  # only the claude command can remove these


class Scope(StrEnum):
    ENTERPRISE = "enterprise"
    USER = "user"
    PROJECT = "project"
    LOCAL = "local"
    PLUGIN = "plugin"
    CLAUDE_AI = "claude.ai"
    NONE = "none"


@dataclass(frozen=True)
class Use:
    count: int
    last: datetime | None


@dataclass(frozen=True)
class Sign:
    """One way to see that something is in use, and when that was last seen."""

    what: str
    last: datetime | None
    since: datetime | None = None  # how far back this kind of record goes, when it has a limit


@dataclass
class Item:
    id: str
    kind: Kind
    name: str
    scope: Scope = Scope.NONE
    path: Path | None = None
    project: Path | None = None
    source: str | None = None
    size: int | None = None
    added: datetime | None = None
    use: Use | None = None
    signs: list[Sign] = field(default_factory=list)
    what: str = ""
    what_from_prompt: bool = False
    suggested: bool = False
    reason: str = ""
    lock: str | None = None  # why it can't be removed; None means it can
    labels: list[str] = field(default_factory=list)
    cost: int | None = None
    cost_note: str = ""  # "~", "+ MCP" or "unknown"
    state: str = ""  # "on" or "off", for plugins. Skills only say "off"
    kept: bool = False
    note: str = ""
    children: list[Item] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)
