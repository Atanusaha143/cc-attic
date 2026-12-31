"""Runs the `claude` command. Plugin and MCP changes only ever go through it."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from cc_attic.env import Env
from cc_attic.files import Unreadable, clean, parse_time, read_dict
from cc_attic.store import write_private

_LONGEST = timedelta(minutes=15)  # no command gets this much time, so by then its number belongs to something else
NOT_FOUND = "the claude command was not found"
_COST = re.compile(r"Always-on:\s+~([\d,]+) tok")


@dataclass(frozen=True)
class Result:
    ok: bool
    out: str
    err: str


def _alive(group: int) -> bool:
    try:
        os.killpg(group, 0)
    except PermissionError:
        return True
    except (OSError, OverflowError):
        return False
    return True


def _end(process: subprocess.Popen[str]) -> None:
    """Ends a command with everything it started, first kindly."""
    for how in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, how)
        except OSError:
            break
        until = time.monotonic() + 3
        while _alive(process.pid) and time.monotonic() < until:
            process.poll()
            time.sleep(0.02)


class ClaudeCli:
    def __init__(self, env: Env) -> None:
        self._env = env
        self._costs_file = env.attic_dir / "costs.json"
        self._note = env.attic_dir / "running.json"
        self._saving = threading.Lock()

    @property
    def available(self) -> bool:
        return self._env.claude_cmd is not None

    def run(
        self,
        *args: str,
        cwd: Path | None = None,
        stdin: str | None = None,
        timeout: float = 60,
        started: Callable[[int], None] = lambda pid: None,
    ) -> Result:
        if not self._env.claude_cmd:
            return Result(False, "", NOT_FOUND)
        env = {**os.environ, "HOME": str(self._env.home), "DISABLE_AUTOUPDATER": "1", "NO_COLOR": "1"}
        env.pop("CLAUDE_CONFIG_DIR", None)
        if self._env.claude_dir != self._env.home / ".claude":
            env["CLAUDE_CONFIG_DIR"] = str(self._env.claude_dir)
        pipe = subprocess.PIPE
        try:
            process = subprocess.Popen(
                [self._env.claude_cmd, *args],
                cwd=cwd or self._env.home,
                env=env,
                stdin=pipe,
                stdout=pipe,
                stderr=pipe,
                text=True,
                errors="replace",
                start_new_session=True,  # `claude` may be a script that starts the real one, so they end together
            )
        except OSError as error:
            return Result(False, "", f"claude could not be started: {error.strerror}")
        with process:
            try:
                started(process.pid)
                out, err = process.communicate(stdin or "", timeout)
            except subprocess.TimeoutExpired:
                _end(process)
                return Result(False, "", f"claude did not answer within {timeout:.0f} seconds")
            except BaseException:
                _end(process)
                raise
        return Result(process.returncode == 0, out, clean(err or out, 300))

    # what changes something

    def change(self, *args: str, cwd: Path | None = None, stdin: str | None = None, timeout: float = 60) -> Result:
        """Like run. A note says that it's running, so that after a crash nobody judges a half finished change."""
        if self.still_running():
            return Result(False, "", "an earlier claude command is still running. Try again in a moment")

        def note(pid: int | None) -> None:
            write_private(self._note, {"at": datetime.now(UTC).isoformat(), "pid": pid})

        try:
            note(None)
            return self.run(*args, cwd=cwd, stdin=stdin, timeout=timeout, started=note)
        except OSError as error:
            return Result(False, "", f"claude could not be started: {error.strerror}")
        finally:
            self._note.unlink(missing_ok=True)

    def still_running(self) -> bool:
        """Whether a command that cc-attic started before it was stopped still goes on."""
        try:
            note = read_dict(self._note)
        except Unreadable:
            return False
        at, pid = parse_time(note.get("at")), note.get("pid")
        if at is None:
            return False
        age = abs(datetime.now(UTC) - at)
        if not isinstance(pid, int):  # stopped while it was being started
            return age < timedelta(minutes=1)
        return age < _LONGEST and _alive(pid)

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
