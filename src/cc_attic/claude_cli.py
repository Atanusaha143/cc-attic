"""Runs the `claude` command. Plugin and MCP changes only ever go through it."""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cc_attic.env import Env
from cc_attic.files import Unreadable, clean, read_dict
from cc_attic.store import write_private

NOT_FOUND = "the claude command was not found"
_COST = re.compile(r"Always-on:\s+~([\d,]+) tok")


@dataclass(frozen=True)
class Result:
    ok: bool
    out: str
    err: str


class ClaudeCli:
    def __init__(self, env: Env) -> None:
        self._env = env
        self._costs_file = env.attic_dir / "costs.json"
        self._saving = threading.Lock()

    @property
    def available(self) -> bool:
        return self._env.claude_cmd is not None

    def run(self, *args: str, cwd: Path | None = None, stdin: str | None = None, timeout: float = 60) -> Result:
        if not self._env.claude_cmd:
            return Result(False, "", NOT_FOUND)
        env = {**os.environ, "HOME": str(self._env.home), "DISABLE_AUTOUPDATER": "1", "NO_COLOR": "1"}
        env.pop("CLAUDE_CONFIG_DIR", None)
        if self._env.claude_dir != self._env.home / ".claude":
            env["CLAUDE_CONFIG_DIR"] = str(self._env.claude_dir)
        try:
            done = subprocess.run(
                [self._env.claude_cmd, *args],
                cwd=cwd or self._env.home,
                env=env,
                input=stdin or "",
                capture_output=True,
                text=True,
                errors="replace",
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return Result(False, "", f"claude did not answer within {timeout:.0f} seconds")
        except OSError as error:
            return Result(False, "", f"claude could not be started: {error.strerror}")
        return Result(done.returncode == 0, done.stdout, clean(done.stderr or done.stdout, 300))

    def plugin_list(self) -> list[dict[str, Any]]:
        result = self.run("plugin", "list", "--json")
        try:
            rows = json.loads(result.out) if result.ok else []
        except ValueError:
            return []
        return (
            [r for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str)] if isinstance(rows, list) else []
        )

    def plugin_cost(self, plugin_id: str, version: str, cwd: Path | None) -> int | None:
        """Tokens a plugin adds to every session. Claude Code only knows this from inside the plugin's project."""
        key = f"{plugin_id} {version}"
        known = self._costs().get(key)
        if isinstance(known, int):
            return known
        found = _COST.search(self.run("plugin", "details", plugin_id, cwd=cwd).out)
        if not found:
            return None
        cost = int(found[1].replace(",", ""))
        with self._saving:
            write_private(self._costs_file, {**self._costs(), key: cost})
        return cost

    def _costs(self) -> dict[str, Any]:
        try:
            return read_dict(self._costs_file)
        except Unreadable:
            return {}
