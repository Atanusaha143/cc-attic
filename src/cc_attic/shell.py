"""Which programs and files a shell command uses. For chats, hooks and the terminal history."""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime

from cc_attic.env import Env
from cc_attic.files import parse_time

_LONGEST = 20_000  # characters of a command that are looked at
_HEREDOC = re.compile(r"<<-?[ \t]*(['\"]?)(\w+)\1")
_QUOTED = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\])*\"", re.DOTALL)
_INNER = re.compile(r"\$\(([^()]*)\)")
_COMMENT = re.compile(r"(?:^|(?<=\s))#[^\n]*")
_PROGRAM = re.compile(
    r"(?:^|[;&|(\n{!])\s*"
    r"(?:(?:then|do|else|if|while|until|exec|time|nohup|sudo|env|xargs|command(?=\s+[^-\s]))\s+|\w+=[^\s(]*\s+)*"
    r"(?:[\w.~$/{}-]*/)?([A-Za-z][\w.+-]{0,39})(?=[\s;&|)<>]|$)"
)
_ABSOLUTE = re.compile(r"(?<![\w.:/~}\-$])(?:~|\$HOME|\$\{HOME\})?/[^\s\"'`<>|;:,()\\*?$\[\]{}]+")
_WITH_SPACES = re.compile(r"([\"'])((?:~|\$HOME|\$\{HOME\})?/(?:(?! [/~$-])[^\"'\n*?])*)\1")
_MARKDOWN = re.compile(r"(?<![\w./~}@+-])[\w.@+-][\w./@+-]*\.md\b")
_SETUP = re.compile(r"(?<![\w./~}@+-])(?:[\w.@+-][\w./@+-]*/)?\.claude/[\w./@+-]+")
_GOES = re.compile(r"(?:^|&&|;|\n)\s*(?:cd|pushd)\s+(?:--\s+)?(\"[^\"\n]+\"|'[^'\n]+'|[^\s;&|\"']+)")
_NAMED = re.compile(r"(?:^|[\s;&|(])\w+=(\"[^\"\n]+\"|'[^'\n]+'|[^\s;&|\"']+)")
_NOT_WORK = re.compile(r"/(?:dev|proc|sys|usr|bin|sbin|etc|opt|tmp|var|private|System|Library)(?:/|$)")
_SPACE = "\x00"


def _without_text(command: str) -> str:
    """The command without what it only passes on: here-documents, quoted text and comments."""
    out, at = [], 0
    while start := _HEREDOC.search(command, at):
        line_end = command.find("\n", start.end())
        out.append(command[at : start.start()])
        if line_end < 0:
            at = len(command)
            break
        end = re.compile(rf"^\s*{start[2]}\s*$", re.MULTILINE).search(command, line_end + 1)
        at = end.end() if end else len(command)
    out.append(command[at:])

    def quoted(found: re.Match[str]) -> str:
        inner = _INNER.findall(found[0]) if found[0][0] == '"' else []
        return '""' + "".join(f"\n({text})" for text in inner)

    return _COMMENT.sub("", _QUOTED.sub(quoted, "".join(out)))


def programs(command: str) -> set[str]:
    """The names at the places where a program's name goes."""
    return {found[1] for found in _PROGRAM.finditer(_without_text(command[:_LONGEST]))}


def _at_home(path: str, home: str) -> str:
    return re.sub(r"^(?:~|\$HOME|\$\{HOME\})(?=/|$)", lambda _: home, path.replace(_SPACE, " "))


def _full(path: str, home: str) -> str:
    return os.path.normpath(_at_home(path, home).rstrip("/.:,") or "/")


def _targets(command: str) -> Iterator[str]:
    for found in _GOES.finditer(command.replace("\\ ", _SPACE)):
        yield found[1].strip("\"'").replace(_SPACE, " ")


def entered(command: str, home: str, folder: str = "") -> set[str]:
    """The folders it works in: where each `cd` goes, and those it gives a name, as in `S=~/tools; $S/run`."""
    command = command[:_LONGEST]
    found = {_at_home(m[1].strip("\"'"), home) for m in _NAMED.finditer(command)}
    for target in _targets(command):
        folder = os.path.join(folder, _at_home(target, home))
        found.add(folder)
    return {os.path.normpath(p) for p in found if p.startswith("/")}


def paths(command: str, home: str, folder: str = "") -> set[str]:
    """The files and folders it names. Markdown files, and what is in a .claude folder, count from `folder` too, or from
    where a first `cd` goes."""
    text = command[:_LONGEST].replace("\\ ", _SPACE)
    first = _GOES.match(text)
    found = {_full(m[2], home) for m in _WITH_SPACES.finditer(text)}
    text = _WITH_SPACES.sub(" ", text)
    found |= {_full(m[0], home) for m in _ABSOLUTE.finditer(text)}
    if first:
        folder = os.path.join(folder, _at_home(first[1].strip("\"'"), home))
    if folder:
        named = [m[0] for look in (_MARKDOWN, _SETUP) for m in look.finditer(text)]
        found |= {os.path.normpath(os.path.join(folder, name)) for name in named}
    return {p for p in found if p.startswith(home + "/") or not _NOT_WORK.match(p) and p != "/"}


# the terminal history


@dataclass
class Terminal:
    """What the user did in the terminal, and when it was last done. Only kept in memory."""

    programs: dict[str, datetime] = field(default_factory=dict)
    files: dict[str, datetime] = field(default_factory=dict)
    went: dict[str, datetime] = field(default_factory=dict)  # targets of `cd` that don't say from where
    since: datetime | None = None


def _zsh(text: str) -> Iterator[tuple[str, str]]:
    for row in re.split(r"(?<!\\)\n", text):
        if found := re.match(r": (\d+):\d+;(.*)", row, re.DOTALL):
            yield found[1], found[2].replace("\\\n", "\n")


def _bash(text: str) -> Iterator[tuple[str, str]]:
    for found in re.finditer(r"^#(\d{9,11})\n((?:(?!#\d{9,11}\n).*\n?)*)", text, re.MULTILINE):
        yield found[1], found[2]


def _fish(text: str) -> Iterator[tuple[str, str]]:
    for found in re.finditer(r"^- cmd: (.*)\n\s+when: (\d+)", text, re.MULTILINE):
        yield found[2], found[1].replace("\\n", "\n")


def _plain(data: bytes) -> str:
    """zsh writes some bytes as two: a mark, and the byte with one bit turned."""
    return re.sub(rb"\x83(.)", lambda m: bytes([m[1][0] ^ 32]), data, flags=re.DOTALL).decode("utf-8", "replace")


def read_terminal(env: Env) -> Terminal:
    """Commands without a date can't tell anything, so they are left out."""
    out, home = Terminal(), str(env.home)
    for path in env.histories:
        try:
            data = path.read_bytes()
        except OSError:
            continue
        rows = [*_fish(data.decode("utf-8", "replace"))] if path.name == "fish_history" else [*_zsh(_plain(data))]
        for stamp, command in rows or _bash(data.decode("utf-8", "replace")):
            when = parse_time(int(stamp) * 1000)
            if when is None:
                continue
            out.since = min(out.since or when, when)
            gone = {t for t in _targets(command) if not t.startswith(("/", "~", "$", "-", "."))}
            for seen, names in ((out.programs, programs(command)), (out.files, paths(command, home)), (out.went, gone)):
                for name in names:
                    seen[name] = max(seen.get(name, when), when)
    return out
