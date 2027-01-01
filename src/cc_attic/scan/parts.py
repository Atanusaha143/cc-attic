"""What is inside one project, so that single chats and documents can be picked."""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from cc_attic.describe import heading
from cc_attic.env import Env
from cc_attic.files import clean, disk_size, read_text
from cc_attic.gitinfo import Owned
from cc_attic.model import Item, Kind, Scope, Use
from cc_attic.scan.projects import REBUILDABLE, TOOL_OUTPUT, data_folders
from cc_attic.scan.skills import project_skills
from cc_attic.signs import document_signs
from cc_attic.store import Store
from cc_attic.usage import Session, Usage, modified, newest_change, running

PROTECTED = "protected"
CAN_BE_REBUILT = ("graphify-out",)
_RULES = ("CLAUDE.md", "CLAUDE.local.md")


@dataclass
class Group:
    key: str
    label: str
    items: list[Item] = field(default_factory=list)
    lock: str | None = None


def chat_paths(env: Env, session: Session) -> list[Path]:
    """Everything that belongs to one chat."""
    paths = (session.path, session.path.with_suffix(""), env.claude_dir / "file-history" / session.id)
    return [p for p in paths if p.exists()]


def _skip(folder: Path) -> bool:
    return folder.name in REBUILDABLE or folder.name in (".git", ".claude") or (folder / ".git").exists()


def _walk(project: Path) -> Iterator[tuple[Path, bool]]:
    """Markdown files, and tool output folders (True). Other repositories inside the project are left out."""
    for base, folders, files in os.walk(project):
        here = Path(base)
        yield from ((here / f, True) for f in sorted(folders) if f in TOOL_OUTPUT)
        folders[:] = sorted(f for f in folders if f not in TOOL_OUTPUT and not _skip(here / f))
        yield from ((here / f, False) for f in sorted(files) if f.lower().endswith(".md"))


_SPEC_WORDS = frozenset(
    "spec specs plan plans design designs prd prds rfc rfcs adr adrs proposal proposals tasks".split()
)


def _is_spec(inside: Path, in_git: bool) -> bool:
    """In a folder for specs or plans, or named like one. What git has only counts in the best known folders:
    it can't be removed anyway, and some projects keep hundreds of files called design.md."""
    folders = [f.lower() for f in inside.parts[:-1]]
    if any(f in ("specs", "plans", ".superpowers") for f in folders):
        return True
    if ("docs", "superpowers") in zip(folders, folders[1:], strict=False):
        return True
    words = {*folders, *re.split(r"[-_. ]+", inside.stem.lower())}
    return not in_git and bool(_SPEC_WORDS & words)


def _hidden(inside: Path) -> bool:
    return any(part.startswith(".") for part in inside.parts)


def _created_by_claude(usage: Usage, project: Path) -> set[Path]:
    real = {Path(os.path.realpath(p)) for s in usage.sessions for p in s.created if p.suffix.lower() == ".md"}
    return {p for p in real if p.is_relative_to(project)}


def _chat(env: Env, session: Session, live: set[str]) -> Item:
    sizes = [disk_size(p) for p in chat_paths(env, session)]
    return Item(
        id=f"chat:{session.id}",
        kind=Kind.CHAT,
        name=clean(session.prompt) or f"Chat {session.id[:8]}",
        path=session.path,
        size=None if None in sizes else sum(sizes),
        added=session.first,
        use=Use(1, session.last),
        what=clean(session.prompt),
        lock="running now" if session.id in live else None,
        extra={"session": session},
    )


def _document(path: Path, lock: str | None, usage: Usage, unknown: bool = False) -> Item:
    item = Item(
        id=f"doc:{path}",
        kind=Kind.DOC,
        name=clean(path.name),
        path=path,
        size=disk_size(path),
        added=modified(path),
        what=heading(read_text(path, 20_000)),
        lock=lock,
        extra={"unknown": True} if unknown else {},
    )
    document_signs(item, usage)
    return item


def _output(path: Path, lock: str | None) -> Item:
    return Item(
        id=f"output:{path}",
        kind=Kind.OUTPUT,
        name=clean(path.name),
        path=path,
        size=disk_size(path),
        added=newest_change(path),
        lock="partly in git" if lock == "in git" else lock,
        labels=["can be rebuilt"] if path.name in CAN_BE_REBUILT else [],
    )


def _setup(env: Env, project: Path, usage: Usage, owned: Owned) -> list[Item]:
    items = project_skills(env, project, usage)
    for item in items:
        item.size = disk_size(item.path)

    def other(path: Path, name: str, lock: str | None) -> Item:
        return Item(f"setup:{path}", Kind.SETUP, clean(name), Scope.PROJECT, path, size=disk_size(path), lock=lock)

    base = project / ".claude"
    for path in sorted((base / "rules").rglob("*.md")):
        items.append(other(path, str(path.relative_to(base)), owned.lock(path)))
    known = ("skills", "agents", "commands", "rules", ".DS_Store")
    protected = [p for p in (*(project / n for n in _RULES), project / ".mcp.json") if p.exists()]
    protected += sorted(p for p in base.iterdir() if p.name not in known) if base.is_dir() else []
    return items + [other(path, path.name, PROTECTED) for path in protected]


def _memory(folders: list[Path]) -> list[Item]:
    files = [
        (p, p.relative_to(f / "memory")) for f in folders for p in sorted((f / "memory").rglob("*")) if p.is_file()
    ]
    return [
        Item(
            f"memory:{path}", Kind.MEMORY, clean(str(name)), path=path, size=disk_size(path), added=modified(path),
            what=heading(read_text(path, 20_000)), lock=PROTECTED,
        )
        for path, name in files
    ]  # fmt: skip


def _files(usage: Usage, root: Path, owned: Owned) -> list[Group]:
    """Documents and tool output, which can get old while the project is still in use."""
    found = list(_walk(root))
    documents = [p for p, is_folder in found if not is_folder and p.name not in _RULES]
    locks = {p: owned.lock(p) for p in documents}
    specs = {p for p in documents if _is_spec(p.relative_to(root), bool(locks[p]))}
    created = _created_by_claude(usage, root) - specs
    # the rest may be the user's own notes: only what git doesn't have, and never suggested
    rest = [p for p in documents if p not in specs | created and not locks[p] and not _hidden(p.relative_to(root))]
    return [
        Group("specs", "Specs and plans", [_document(p, locks[p], usage) for p in documents if p in specs]),
        Group("docs", "Other docs by Claude", [_document(p, locks[p], usage) for p in documents if p in created]),
        Group("other", "Other Markdown files", [_document(p, None, usage, unknown=True) for p in rest]),
        Group("output", "Tool output", [_output(p, owned.lock(p)) for p, is_folder in found if is_folder]),
    ]


def _marked(groups: list[Group], root: Path, marks: Store) -> list[Group]:
    for group in groups:
        for item in group.items:
            item.project = root
            item.kept, item.note = marks.mark_for(item.id)
    return groups


def files_inside(usage: Usage, project: Item, marks: Store) -> list[Item]:
    return [i for g in _marked(_files(usage, project.path, Owned(project.path)), project.path, marks) for i in g.items]


def project_parts(env: Env, usage: Usage, project: Item, marks: Store) -> list[Group]:
    """The project's chats, documents, tool output, setup and memory. Whatever must stay has a lock."""
    root = project.path
    owned = Owned(root)
    live = {sid for sid, _, _ in running(env)}
    groups = [
        Group("chats", "Chats", [_chat(env, s, live) for s in project.extra["sessions"]]),
        *_files(usage, root, owned),
        Group("setup", "Claude setup", _setup(env, root, usage, owned)),
        Group("memory", "Memory", _memory(data_folders(env, usage, root)), PROTECTED),
    ]
    return _marked(groups, root, marks)
