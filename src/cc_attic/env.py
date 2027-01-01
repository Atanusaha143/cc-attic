"""Where everything lives. The only module that knows real paths."""

from __future__ import annotations

import os
import pwd
import shutil
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

_MAC_TRASH = "/usr/bin/trash"  # it only knows the Trash of whoever is logged in

# Commands with names that skills have too. Running `test` says nothing about a skill called test.
_EVERYDAY = frozenset(
    (
        "at", "batch", "cat", "clear", "column", "diff", "env", "file", "find", "fold", "head", "help",
        "history", "host", "id", "install", "jobs", "join", "kill", "last", "learn", "less", "link", "login",
        "look", "mail", "make", "man", "more", "nice", "open", "patch", "paste", "pr", "reset", "review",
        "say", "script", "sort", "spell", "split", "tail", "tee", "test", "time", "top", "touch", "watch",
        "what", "which", "who", "write", "yes",
    )
)  # fmt: skip


def _is_own_home(folder: Path) -> bool:
    try:
        return folder == Path(pwd.getpwuid(os.getuid()).pw_dir)
    except KeyError:
        return False


@dataclass(frozen=True)
class Env:
    home: Path
    claude_dir: Path
    claude_json: Path
    agents_dir: Path
    managed_dir: Path
    versions_dir: Path
    claude_link: Path
    attic_dir: Path
    claude_cmd: str | None
    path: str  # where programs are
    histories: tuple[Path, ...]  # of the terminal
    mac: bool
    trash_dir: Path  # where the computer's own Trash keeps things
    trash_cmd: str | None  # the Mac's command for moving something there

    @classmethod
    def detect(cls, home: Path | None = None, environ: Mapping[str, str] = os.environ) -> Env:
        """With `home`, everything is looked up below it and the machine's own settings are ignored."""
        mac = sys.platform == "darwin"
        if home is not None:
            base, custom, managed = home, None, home / ".managed-claude-code"
        else:
            base = Path(environ["HOME"]) if environ.get("HOME") else Path.home()
            custom = environ.get("CLAUDE_CONFIG_DIR")
            managed = Path("/Library/Application Support/ClaudeCode" if mac else "/etc/claude-code")
        histories = [base / n for n in (".zsh_history", ".bash_history", ".local/share/fish/fish_history")]
        if home is None and environ.get("HISTFILE"):
            histories.insert(0, Path(environ["HISTFILE"]))
        claude_dir = Path(custom) if custom else base / ".claude"
        data = environ.get("XDG_DATA_HOME") if home is None else None
        use_command = mac and home is None and _is_own_home(base) and os.access(_MAC_TRASH, os.X_OK)
        return cls(
            home=base,
            claude_dir=claude_dir,
            claude_json=(claude_dir if custom else base) / ".claude.json",
            agents_dir=base / ".agents",
            managed_dir=managed,
            versions_dir=base / ".local/share/claude/versions",
            claude_link=base / ".local/bin/claude",
            attic_dir=base / ".cc-attic",
            claude_cmd=shutil.which("claude", path=environ.get("PATH", "")),
            path=environ.get("PATH", ""),
            histories=tuple(dict.fromkeys(histories)),
            mac=mac,
            trash_dir=base / ".Trash" if mac else (Path(data) if data else base / ".local/share") / "Trash/files",
            trash_cmd=_MAC_TRASH if use_command else None,
        )

    def says_enough(self, name: str) -> bool:
        """Whether a command with this name can only mean one thing."""
        return name.lower() not in _EVERYDAY

    def has_program(self, name: str) -> bool:
        """Whether a program with this name is installed, and its name says enough to know what was meant."""
        return self.says_enough(name) and shutil.which(name, path=self.path) is not None

    def short(self, path: Path) -> str:
        """The path as people write it, with ~ for the home folder."""
        return f"~/{path.relative_to(self.home)}" if path != self.home and path.is_relative_to(self.home) else str(path)
