"""Facts about git repositories. Only reads, and never lets git write its index."""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from cc_attic.files import read_text


def _git(path: Path, *args: str) -> bytes | None:
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
    try:
        done = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "-C", os.fspath(path), *args],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 else None


def _line(path: Path, *args: str) -> str | None:
    out = _git(path, *args)
    return os.fsdecode(out).strip() or None if out is not None else None


def _count(number: int, one: str, many: str) -> list[str]:
    return [f"{number} {one if number == 1 else many}"] if number else []


@dataclass(frozen=True)
class Repo:
    root: Path
    is_worktree: bool = False
    linked: tuple[Path, ...] = ()
    remote: str | None = None
    first_commit: str | None = None
    head: str | None = None
    last_commit: datetime | None = None
    changed: int = 0
    untracked: int = 0
    unpushed: int = 0
    stashes: int = 0
    broken: bool = False

    @property
    def only_copy(self) -> list[str]:
        """Why this may be the only copy, in plain words. Empty when everything is on a remote."""
        if self.broken:
            return ["git could not be read"]
        return (
            ([] if self.remote else ["no remote"])
            + _count(self.unpushed if self.remote else 0, "commit not pushed", "commits not pushed")
            + _count(self.changed, "uncommitted file", "uncommitted files")
            + _count(self.untracked, "untracked file", "untracked files")
            + _count(self.stashes, "stash", "stashes")
        )

    @property
    def identity(self) -> str | None:
        """What stays the same when the folder moves."""
        return repo_key(self.remote) if self.remote else self.first_commit


def repo_key(remote: str) -> str:
    """owner/name in lower case, whatever form the address has. Drops any password in it."""
    path = re.sub(r"^[a-z+]+://[^/]+/", "", remote.strip(), flags=re.IGNORECASE)
    path = re.sub(r"^[^/:]+:", "", path) if path == remote.strip() else path
    return "/".join(path.strip("/").removesuffix(".git").split("/")[-2:]).lower()


def repo_root(path: Path) -> Path | None:
    top = _line(path, "rev-parse", "--show-toplevel")
    return Path(top) if top else None


def _changes(root: Path) -> tuple[int, int] | None:
    out = _git(root, "status", "--porcelain=v1", "-z")
    if out is None:
        return None
    changed = untracked = 0
    fields = iter(out.split(b"\0"))
    for entry in fields:
        if entry[:2] == b"??":
            untracked += 1
        elif entry:
            changed += 1
            if entry[:1] in (b"R", b"C"):
                next(fields, None)  # the old name
    return changed, untracked


def repo(path: Path) -> Repo | None:
    """Everything needed to judge a repository, or None when `path` isn't in one."""
    where = _line(path, "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-dir", "--git-common-dir")
    if where is None:
        return Repo(path, broken=True) if (path / ".git").exists() else None
    top, git_dir, common = where.split("\n")
    root, is_worktree = Path(top), git_dir != common
    changes = _changes(root)
    if changes is None:
        return Repo(root, is_worktree, broken=True)
    linked: tuple[Path, ...] = ()
    if not is_worktree:
        listed = os.fsdecode(_git(root, "worktree", "list", "--porcelain") or b"").splitlines()
        others = [Path(row[9:]) for row in listed if row.startswith("worktree ")]
        linked = tuple(p for p in others if p != root and p.is_dir())
    remote = _line(root, "config", "--get", "remote.origin.url")
    if remote is None and (names := _line(root, "remote")):
        remote = _line(root, "config", "--get", f"remote.{names.splitlines()[0]}.url")
    commit = (_line(root, "log", "-1", "--format=%H %cI") or "").split()
    firsts = (_line(root, "rev-list", "--max-parents=0", "HEAD") or "").split()
    unpushed = _line(root, "rev-list", "--count", "HEAD", "--branches", "--not", "--remotes") if commit else "0"
    return Repo(
        root=root,
        is_worktree=is_worktree,
        linked=linked,
        remote=remote,
        first_commit=firsts[-1] if firsts else None,
        head=commit[0] if commit else None,
        last_commit=datetime.fromisoformat(commit[1]) if commit else None,
        changed=changes[0],
        untracked=changes[1],
        unpushed=int(unpushed or 0),
        stashes=len((_line(root, "stash", "list", "--format=%H") or "").split()),
        broken=unpushed is None,
    )


def difference(mine: Repo, other: Repo) -> str:
    """How another copy of a repository differs from this one, in plain words."""
    if mine.head == other.head:
        found = "is at the same commit"
    else:
        ask = ("rev-list", "--left-right", "--count", f"{mine.head}...{other.head}")
        counts = next((c for r in (mine.root, other.root) if (c := _line(r, *ask))), None)
        if counts is None:
            found = "has gone a different way"
        else:
            fewer, more = map(int, counts.split())
            parts = _count(more, "more commit", "more commits") + _count(fewer, "commit less", "commits less")
            found = "has " + " and ".join(parts)
    return f"{found}, and {', '.join(other.only_copy)}" if other.only_copy else found


def is_worktree(path: Path) -> bool:
    """A second checkout of a repository that lives elsewhere."""
    link = path / ".git"
    return link.is_file() and "/worktrees/" in read_text(link, 4096)


def _tracked(root: Path) -> list[str] | None:
    out = _git(root, "ls-files", "-z")
    if out is None:
        return None if any((p / ".git").exists() for p in (root, *root.parents)) else []
    return [f"{root}/{os.fsdecode(name)}" for name in out.split(b"\0") if name]


def tracked(root: Path) -> set[Path] | None:
    """Every file below `root` that belongs to its repository. None when git can't tell, which is not "none"."""
    names = _tracked(root)
    return None if names is None else {Path(n) for n in names}


class Owned:
    """Answers "does this belong to the repository?" for paths inside one project."""

    def __init__(self, project: Path) -> None:
        self.project = project
        names = _tracked(project)
        self.files = None if names is None else set(names)
        self.folders: set[str] = set()
        for name in names or ():
            folder = os.path.dirname(name)
            while folder != str(project) and folder not in self.folders:
                self.folders.add(folder)
                folder = os.path.dirname(folder)
        self._real = Path(os.path.realpath(project))

    def lock(self, path: Path) -> str | None:
        """Why a file or folder must stay, or None when git doesn't know it."""
        if self.files is None:
            return "git could not be read"
        real = Path(os.path.realpath(path.parent)) / path.name  # `.claude/skills` is often a link to another folder
        places = [path] + ([self.project / real.relative_to(self._real)] if real.is_relative_to(self._real) else [])
        for place in places:
            above = (str(p) for p in place.parents if p != self.project)
            if str(place) in self.files or str(place) in self.folders or any(p in self.files for p in above):
                return "in git"
        return None


def is_ignored(root: Path, path: Path) -> bool:
    return _git(root, "check-ignore", "-q", "--", os.fspath(path)) is not None
