"""What to tell the user about an item, in plain words."""

from __future__ import annotations

from collections.abc import Iterable

from cc_attic.model import Item, Kind, Scope

EVERYWHERE = (Scope.USER, Scope.ENTERPRISE, Scope.CLAUDE_AI)
_TYPES = {
    Kind.ORPHAN_CHATS: "Chats of a missing project",
    Kind.MCP: "MCP server",
    Kind.JOB: "Background job",
    Kind.VERSION: "Claude Code version",
    Kind.CACHE: "Stored data",
    Kind.DOC: "Document",
    Kind.OUTPUT: "Tool output",
}
_SCOPES = {
    Scope.ENTERPRISE: "set by your organisation",
    Scope.USER: "in every project",
    Scope.PROJECT: "for everyone who uses the project",
    Scope.LOCAL: "only for you, in one project",
    Scope.CLAUDE_AI: "from your claude.ai account",
}
_LOCKS = {
    "in git": "It's in git, so it belongs to the repository. Remove it with git.",
    "partly in git": "Part of it is in git, so it belongs to the repository. Remove it with git.",
    "git could not be read": "Git couldn't be read here, so it may belong to the repository.",
    "shared through the repository": "It's shared through the repository, so removing it would change it for everyone.",
    "remove it on claude.ai": "It comes from your claude.ai account. Remove it on claude.ai.",
    "set by your organisation": "It's set by your organisation, so it can't be changed here.",
    "protected": "It's protected. cc-attic never removes it.",
    "not checked yet": "Moving jobs hasn't been tested with Claude Code yet, so they are only shown.",
    "running now": "It's in use right now.",
    "this is a git worktree": "It's a git worktree, a second working folder of another repository. cc-attic only reads "
    "git, so it can't remove it. Remove it in the app that made it, or with git. That can't be undone, and it also "
    "deletes files that git ignores, such as .env.",
    "other git worktrees depend on it": "It has git worktrees, and they stop working without it. Remove those first.",
}


def sentence(text: str) -> str:
    text = text.strip().rstrip(":")
    return text and text[0].upper() + text[1:] + ("" if text[-1] in ".!?…" else ".")


def plural(number: int, one: str) -> str:
    return f"{number:,} {one}" if number == 1 else f"{number:,} {one}s"


def tokens_text(items: Iterable[Item], more: str = "") -> str:
    """What items add to a session. Those in one project don't count elsewhere, hence "up to"."""
    on = [i for i in items if i.cost and i.state != "off"]
    if not on:
        return ""
    total, everywhere = sum(i.cost or 0 for i in on), all(i.scope in EVERYWHERE for i in on)
    tokens = "token" if total == 1 else "tokens"
    return f"{'' if everywhere else 'up to '}{total:,} {more}{tokens} in {'every' if everywhere else 'a'} session"


def leftover_size(item: Item) -> int:
    """What would go. In a project that is still in use, only its unused files."""
    parts = item.extra.get("unused", ()) if item.extra.get("only_parts") else None
    return (item.size or 0) if parts is None else sum(i.size or 0 for i in parts)


def type_name(item: Item) -> str:
    if item.extra.get("missing_folders"):
        return "Plugin installs"
    if len(item.children) > 1:
        return f"Plugin, installed in {len(item.children)} places"
    name = _TYPES.get(item.kind, item.kind.capitalize())
    return f"{name}, {_SCOPES[item.scope]}" if item.scope in _SCOPES else name


def only_copy(item: Item) -> list[str]:
    """Why this may be the only copy. Empty when it could be fetched or made again."""
    if item.kind is Kind.PROJECT:
        repo = item.extra.get("repo")
        return repo.only_copy if repo else ["it isn't in git"]
    if not item.extra.get("only_copy"):
        return []
    if item.kind is Kind.JOB:
        return ["it has working files of its own"]
    if item.extra.get("is_link"):
        return ["it has files of its own"]
    return ["you edited it after it was installed" if item.extra.get("edited") else "no known source"]


def full_name(item: Item) -> str:
    """The name, and after two spaces where it is, for things that belong to one project."""
    if item.kind is Kind.PLUGIN and item.project and not item.extra.get("stale"):
        return f"{item.extra['plugin_id'].partition('@')[0]}  in {item.project.name}"
    if item.kind is Kind.PLUGIN and "stale" in item.extra and not item.project:
        return str(item.extra["plugin_id"].partition("@")[0])
    if item.kind is Kind.VERSION:
        return f"Claude Code {item.name}"
    if item.kind is Kind.ORPHAN_CHATS:
        return f"Chats of {item.name}"
    if item.project and item.kind not in (Kind.PLUGIN, Kind.PROJECT):
        return f"{item.name}  in {item.project.name}"
    return item.name


def why_locked(item: Item) -> str:
    if not item.lock:
        return ""
    text = _LOCKS.get(item.lock) or sentence(item.lock)
    return f"{text} To do it yourself: {item.extra['command']}" if item.extra.get("command") else text


def if_removed(item: Item, trash_days: int) -> list[str]:
    """What moving an item to the Trash means."""
    back = f"You can restore it for {plural(trash_days, 'day')}." if trash_days else "You can restore it at any time."
    extra = item.extra
    if item.kind is Kind.PLUGIN and extra.get("missing_folders"):
        return ["Claude Code forgets these installs. There is nothing to restore."]
    if item.kind is Kind.PLUGIN:
        return ["It's uninstalled.", back, "Restoring installs it again, maybe in a newer version."]
    if item.kind is Kind.MCP:
        return [back, "You may have to sign in to it again after that."]
    if item.kind is Kind.PROJECT:
        chats = len(extra.get("sessions", ()))
        return [
            "The whole folder goes, with your code" + (f" and its {plural(chats, 'chat')}." if chats else "."),
            back,
        ]
    if item.kind is Kind.CHAT:
        return [back, "Its subagents' chats and its file history go with it."]
    if item.kind is Kind.OUTPUT:
        return [back] if item.labels else [back, "It may not be possible to make it again."]
    if item.kind is Kind.ORPHAN_CHATS:
        return [back, "After that the chats are gone for good."]
    if item.kind in (Kind.SKILL, Kind.AGENT, Kind.COMMAND):
        said = ["Only the link goes. What it points to stays."] if extra.get("is_link") else []
        said += (
            [f"Its {plural(len(extra['pack_members']), 'skill')} stop working."] if extra.get("pack_members") else []
        )
        said += ["What installed it may bring it back on its next update."] if item.source else []
        return [back, *said]
    return [back]
