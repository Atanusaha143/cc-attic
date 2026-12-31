"""Facts about git repositories. Only reads, and never lets git write its index."""

from __future__ import annotations

import os
import re
import subprocess
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from cc_attic.files import REBUILDABLE, TOOL_OUTPUT, clean, read_text

_ELSEWHERE = re.compile(r"(?!file:)(?:[a-z][a-z0-9+.-]*://|[^/:]+:)", re.IGNORECASE)  # an address, not a folder here
_CACHES = frozenset(
    (".DS_Store", ".coverage", ".eggs", ".eslintcache", ".mypy_cache", ".nyc_output", ".parcel-cache", ".pytest_cache",
     ".ruff_cache", ".turbo", "Thumbs.db", "coverage")
)  # fmt: skip
_MADE = (".egg-info", ".pyc", ".tsbuildinfo")
_PERMISSIONS = "/.claude/settings.local.json"  # Claude Code writes it while the user works


def _git(path: Path, *args: str) -> bytes | None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k.startswith("GIT_CONFIG")}
    env |= {"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}  # GIT_DIR would lead elsewhere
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


def _some(names: Sequence[str]) -> str:
    more = f" and {len(names) - 3} more" if len(names) > 3 else ""
    return ", ".join(clean(n, 60) for n in names[:3]) + more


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
    ignored: tuple[str, ...] = ()  # what git ignores and can't be made again
    overlooked: int = 0
    unpushed: int = 0
    tagged: int = 0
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
            + _count(
                self.tagged if self.remote else 0,
                "commit that no branch here holds",
                "commits that no branch here holds",
            )
            + _count(self.changed, "uncommitted file", "uncommitted files")
            + _count(self.untracked, "untracked file", "untracked files")
            + _count(
                self.overlooked,
                "file whose changes git was told to overlook",
                "files whose changes git was told to overlook",
            )
            + ([f"git ignores {_some(self.ignored)}"] if self.ignored else [])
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


# what git ignores and is worth keeping


def _can_be_made(name: str) -> bool:
    return name in REBUILDABLE or name in TOOL_OUTPUT or name in _CACHES or name.endswith(_MADE)


def _holds_work(root: Path, name: str) -> bool:
    """Whether something that git ignores is more than what can be made again. Repositories in it are judged apart."""
    place = root / name

    def is_work(file: str) -> bool:
        return not _can_be_made(os.path.basename(file)) and not file.endswith(_PERMISSIONS) and not os.path.islink(file)

    def stop(error: OSError) -> None:
        raise error

    if any(_can_be_made(part) for part in Path(name).parts):
        return False
    if place.is_symlink() or not place.is_dir():
        return is_work(str(place))
    try:
        for base, folders, files in os.walk(place, onerror=stop):
            if os.path.exists(os.path.join(base, ".git")):
                folders.clear()
            elif any(is_work(os.path.join(base, f)) for f in files):
                return True
            folders[:] = [f for f in folders if not _can_be_made(f)]
    except OSError:  # what can't be read may be anything
        return True
    return False


def _changes(root: Path) -> tuple[int, int, tuple[str, ...]] | None:
    """How many files changed, how many are new, and what git ignores, whatever the user's git settings hide."""
    show = ("--untracked-files=normal", "--ignore-submodules=none", "--ignored=matching")
    out = _git(root, "status", "--porcelain=v1", "-z", *show)
    if out is None:
        return None
    changed = untracked = 0
    ignored = []
    fields = iter(out.split(b"\0"))
    for entry in fields:
        if entry[:2] == b"??":
            untracked += 1
        elif entry[:2] == b"!!":
            ignored.append(os.fsdecode(entry[3:]).rstrip("/"))
        elif entry:
            changed += 1
            if entry[:1] in (b"R", b"C"):
                next(fields, None)  # the old name
    return changed, untracked, tuple(n for n in sorted(ignored) if _holds_work(root, n))


def _overlooked(root: Path) -> int | None:
    """Files whose changes git was told not to report. In a sparse checkout they aren't on the disk."""
    out = _git(root, "ls-files", "-v", "-z")
    if out is None:
        return None
    rows = [r for r in out.split(b"\0") if r]
    return sum((r[:1] == b"S" or r[:1].islower()) and os.path.lexists(root / os.fsdecode(r[2:])) for r in rows)


def _remotes(root: Path) -> dict[str, str]:
    """The remotes that are somewhere else than on this computer, with their addresses."""
    out = os.fsdecode(_git(root, "config", "-z", "--get-regexp", r"^remote\..*\.url$") or b"")
    rows = (row.partition("\n") for row in out.split("\0") if row)
    return {key[len("remote.") : -len(".url")]: url for key, _, url in rows if _ELSEWHERE.match(url)}


def _same_place(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def repo(path: Path) -> Repo | None:
    """Everything needed to judge a repository, or None when `path` isn't in one."""
    where = _line(path, "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-dir", "--git-common-dir")
    if where is None:
        return Repo(path, broken=True) if (path / ".git").exists() else None
    top, git_dir, common = where.split("\n")
    root, is_worktree = Path(top), git_dir != common
    if (path / ".git").exists() and not _same_place(root, path):  # its own is damaged, so git found the one around it
        return Repo(path, broken=True)
    changes, overlooked = _changes(root), _overlooked(root)
    if changes is None or overlooked is None:
        return Repo(root, is_worktree, broken=True)
    linked: tuple[Path, ...] = ()
    if not is_worktree:
        listed = os.fsdecode(_git(root, "worktree", "list", "--porcelain") or b"").splitlines()
        others = [Path(row[9:]) for row in listed if row.startswith("worktree ")]
        linked = tuple(p for p in others if p not in (root, Path(common)) and p.is_dir())  # a submodule lists its data
    remotes = _remotes(root)
    commit = (_line(root, "log", "-1", "--format=%H %cI") or "").split()
    firsts = (_line(root, "rev-list", "--max-parents=0", "HEAD") or "").split()
    own = [*(["HEAD"] if commit else []), "--branches"]
    pushed = [f"--remotes={name}" for name in remotes]
    unpushed = _line(root, "rev-list", "--count", *own, "--not", *pushed)
    others = ("--exclude=refs/stash", "--exclude=refs/prefetch/*", "--all")
    tagged = _line(root, "rev-list", "--count", *others, "--not", *own, *pushed)
    return Repo(
        root=root,
        is_worktree=is_worktree,
        linked=linked,
        remote=remotes.get("origin") or next(iter(remotes.values()), None),
        first_commit=firsts[-1] if firsts else None,
        head=commit[0] if commit else None,
        last_commit=datetime.fromisoformat(commit[1]) if commit else None,
        changed=changes[0],
        untracked=changes[1],
        ignored=changes[2],
        overlooked=overlooked,
        unpushed=int(unpushed or 0),
        tagged=int(tagged or 0),
        stashes=len((_line(root, "stash", "list", "--format=%H") or "").split()),
        broken=unpushed is None or tagged is None,
    )


def borrows_from(root: Path) -> list[Path]:
    """Where a repository takes part of its history from, as after `git clone --shared`. It breaks without that."""
    objects = root / ".git/objects"
    rows = read_text(objects / "info/alternates").splitlines()
    return [objects / row for row in rows if row and not row.startswith("#")]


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
        self._any_case = _line(project, "config", "--type=bool", "--get", "core.ignorecase") == "true"
        names = _tracked(project)
        self.files = None if names is None else {self._spelled(n) for n in names}
        self.folders: set[str] = set()
        top = self._spelled(project)
        for name in self.files or ():
            folder = os.path.dirname(name)
            while folder != top and folder not in self.folders:
                self.folders.add(folder)
                folder = os.path.dirname(folder)
        self._real = Path(os.path.realpath(project))

    def _spelled(self, path: Path | str) -> str:
        """One spelling for all that the disk takes for the same name. Git may know a file by another one."""
        text = unicodedata.normalize("NFC", str(path))
        return text.casefold() if self._any_case else text

    def lock(self, path: Path) -> str | None:
        """Why a file or folder must stay, or None when git doesn't know it."""
        if self.files is None:
            return "git could not be read"
        real = Path(os.path.realpath(path.parent)) / path.name  # `.claude/skills` is often a link to another folder
        places = [path] + ([self.project / real.relative_to(self._real)] if real.is_relative_to(self._real) else [])
        for place in places:
            name = self._spelled(place)
            if name in self.files or name in self.folders or any(self._spelled(p) in self.files for p in place.parents):
                return "in git"
        return None


def is_ignored(root: Path, path: Path) -> bool:
    return _git(root, "check-ignore", "-q", "--", os.fspath(path)) is not None
