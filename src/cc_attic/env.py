"""Where everything lives. The only module that knows real paths."""

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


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

    @classmethod
    def detect(cls, home: Path | None = None, environ: Mapping[str, str] = os.environ) -> Env:
        """With `home`, everything is looked up below it and the machine's own settings are ignored."""
        if home is not None:
            base, custom, managed = home, None, home / ".managed-claude-code"
        else:
            base = Path(environ["HOME"]) if environ.get("HOME") else Path.home()
            custom = environ.get("CLAUDE_CONFIG_DIR")
            mac = sys.platform == "darwin"
            managed = Path("/Library/Application Support/ClaudeCode" if mac else "/etc/claude-code")
        claude_dir = Path(custom) if custom else base / ".claude"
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
        )

    def short(self, path: Path) -> str:
        """The path as people write it, with ~ for the home folder."""
        return f"~/{path.relative_to(self.home)}" if path != self.home and path.is_relative_to(self.home) else str(path)
