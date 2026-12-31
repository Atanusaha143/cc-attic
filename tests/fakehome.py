"""A made-up home folder that looks like a Claude Code user's. Used by every test.

`python -m tests.fakehome PATH` builds a full one, for trying the app by hand.
"""

from __future__ import annotations

import json
import os
import plistlib
import re
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from cc_attic.env import Env

NOW = datetime(2026, 12, 31, 12, tzinfo=UTC)
DAY = timedelta(days=1)
SECRET = "sk-very-secret"
STUB = Path(__file__).with_name("stub_claude.py")


def install_stub(bin_dir: Path) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    script = bin_dir / "claude"
    script.write_text(f'#!/bin/sh\nexec "{sys.executable}" -I "{STUB}" "$@"\n')
    script.chmod(0o755)


def ms(when: datetime) -> int:
    return int(when.timestamp() * 1000)


def iso(when: datetime) -> str:
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def set_mtime(path: Path, when: datetime) -> None:
    os.utime(path, (when.timestamp(), when.timestamp()), follow_symlinks=False)


def encoded(path: Path | str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", str(path))


def tree_state(folder: Path) -> dict[str, tuple[int, int]]:
    """Every file with its size and time of change, to prove that nothing was touched."""
    out = {}
    for base, _, files in os.walk(folder):
        for name in files:
            st = os.lstat(os.path.join(base, name))
            out[os.path.relpath(os.path.join(base, name), folder)] = (st.st_size, st.st_mtime_ns)
    return out


def snapshot(root: Path) -> dict[str, tuple[int, int]]:
    skip = (".cc-attic", ".Trash", ".stub.json", "claude-calls.jsonl")
    return {k: v for k, v in tree_state(root).items() if not k.startswith(skip)}


class FakeHome:
    mac = True  # what kind of computer it is on, whatever the tests run on

    def __init__(self, root: Path) -> None:
        self.root = root
        (root / ".claude/projects").mkdir(parents=True, exist_ok=True)

    @property
    def env(self) -> Env:
        folder = self.at(".Trash" if self.mac else ".local/share/Trash/files")
        return replace(Env.detect(home=self.root), mac=self.mac, trash_dir=folder)

    def binned(self) -> dict[str, Path]:
        """What is in the computer's own Trash: the name each thing had, and where it is now."""
        found = sorted(self.env.trash_dir.iterdir()) if self.env.trash_dir.exists() else []
        return {re.sub(r" [0-9a-f]{4}(?=\.|$)", "", p.name): p for p in found}

    def finder_empties(self, on: bool = True) -> None:
        """Finder's setting to delete what has been in the Trash for 30 days."""
        settings = self.at("Library/Preferences/com.apple.finder.plist")
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_bytes(plistlib.dumps({"FXRemoveOldTrashItems": on}, fmt=plistlib.FMT_BINARY))

    @property
    def claude(self) -> Path:
        return self.root / ".claude"

    # plain files

    def at(self, path: Path | str) -> Path:
        return self.root / path

    def _merge(self, path: Path, new: dict[str, Any]) -> None:
        data = json.loads(path.read_text()) if path.exists() else {}
        for key, value in new.items():
            if isinstance(value, dict) and isinstance(data.get(key), dict):
                data[key].update(value)
            else:
                data[key] = value
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))

    def claude_json(self, **merge: Any) -> None:
        self._merge(self.root / ".claude.json", merge)

    def settings(self, where: Path | None = None, local: bool = False, **merge: Any) -> None:
        folder = where / ".claude" if where else self.claude
        self._merge(folder / ("settings.local.json" if local else "settings.json"), merge)

    def write_file(self, rel: str | Path, text: str = "x") -> Path:
        path = self.at(rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def write(self, folder: Path, *names: str) -> None:
        for name in names:
            self.write_file(folder / name, f"# {Path(name).name}\ntext\n")

    def link(self, rel: str, target: Path) -> Path:
        path = self.at(rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(target)
        return path

    # git

    def git(self, folder: Path, *args: str, date: datetime = NOW) -> str:
        assert folder.resolve().is_relative_to(self.root.resolve()), "tests only use git inside the made-up home"
        env = {**os.environ, "GIT_AUTHOR_DATE": iso(date), "GIT_COMMITTER_DATE": iso(date)}
        who = ["-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "protocol.file.allow=always"]
        done = subprocess.run(["git", *who, "-C", str(folder), *args], env=env, capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    def repo(
        self,
        path: str | Path,
        remote: str | None = None,
        dirty: bool = False,
        pushed: bool = True,
        files: dict[str, str] | None = None,
        executable: Sequence[str] = (),
        date: datetime = NOW,
    ) -> Path:
        folder = self.at(path)
        folder.mkdir(parents=True, exist_ok=True)
        for name, text in (files if files is not None else {"main.txt": str(path)}).items():
            self.write_file(folder / name, text)
        for name in executable:
            (folder / name).chmod(0o755)
        self.git(folder, "init", "-q", "-b", "main")
        self.git(folder, "add", "-A")
        self.git(folder, "commit", "-q", "--allow-empty", "-m", "first", date=date)
        if remote:
            self.git(folder, "remote", "add", "origin", f"git@github.com:{remote}.git")
            if pushed:
                self.git(folder, "update-ref", "refs/remotes/origin/main", "HEAD")
            else:
                self.git(folder, "update-ref", "refs/remotes/origin/main", "HEAD")
                self.git(folder, "commit", "-q", "--allow-empty", "-m", "second", date=date)
        if dirty:
            first = next(iter(files or {"main.txt": ""}))
            (folder / first).write_text("changed and longer than before")
        return folder

    def commit_all(self, folder: Path) -> None:
        self.git(folder, "add", "-A", "-f")
        self.git(folder, "commit", "-q", "-m", "more")

    def worktree(self, main: Path, path: str | Path) -> Path:
        self.git(main, "worktree", "add", "-q", str(self.at(path)), "-b", uuid.uuid4().hex[:8])
        return self.at(path)

    def clone(self, source: Path, path: str | Path) -> Path:
        self.git(self.root, "clone", "-q", str(source), str(self.at(path)))
        self.git(self.at(path), "remote", "set-url", "origin", self.git(source, "remote", "get-url", "origin"))
        return self.at(path)

    # skills

    def skill(
        self,
        name: str,
        description: str = "",
        body: str = "",
        source: str | None = None,
        edited: bool = False,
        where: Path | None = None,
        tracked: bool = False,
        front: dict[str, Any] | None = None,
    ) -> Path:
        folder = (where / ".claude" if where else self.claude) / "skills" / name
        lines = {"name": name, "description": description, **(front or {})}
        text = "---\n" + "".join(f"{k}: {json.dumps(v)}\n" for k, v in lines.items()) + f"---\n{body}\n"
        self.write_file(folder / "SKILL.md", text)
        if source:
            entry = {
                "source": source,
                "sourceType": "github",
                "skillFolderHash": self.git_tree_hash(folder),
                "installedAt": iso(NOW - 200 * DAY),
            }
            self._merge(self.root / ".agents/.skill-lock.json", {"version": 3, "skills": {name: entry}})
        if edited:
            with (folder / "SKILL.md").open("a") as f:
                f.write("my own change\n")
        if tracked:
            self.git(where, "add", "-f", str(folder))
            self.git(where, "commit", "-q", "-m", "skill")
        return folder

    def git_tree_hash(self, folder: Path) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            base = ["git", "--git-dir", tmp, "--work-tree", str(folder)]
            subprocess.run(["git", "init", "-q", "--bare", tmp], check=True, capture_output=True)
            subprocess.run([*base, "add", "-A"], check=True, capture_output=True, cwd=folder)
            return subprocess.run([*base, "write-tree"], check=True, capture_output=True, text=True).stdout.strip()

    def pack(self, name: str, members: Sequence[str], remote: str = "someone/pack") -> Path:
        files = {"SKILL.md": f"---\nname: {name}\ndescription: the pack\n---\n"}
        files |= {f"{m}/SKILL.md": f"---\nname: {m}\ndescription: about {m}\n---\n" for m in members}
        folder = self.repo(self.claude / "skills" / name, remote=remote, files=files)
        for m in members:
            self.link(str(self.claude / "skills" / m / "SKILL.md"), folder / m / "SKILL.md")
        return folder

    def synced_skill(self, name: str) -> None:
        self.write_file(self.claude / "skills/synced/account-1" / name / "SKILL.md", f"---\nname: {name}\n---\n")

    def managed_skill(self, name: str) -> None:
        self.write_file(self.env.managed_dir / ".claude/skills" / name / "SKILL.md", f"---\nname: {name}\n---\n")

    # sessions

    def data_folder(self, name: str, memory: Iterable[str] = ()) -> Path:
        folder = self.claude / "projects" / name
        folder.mkdir(parents=True, exist_ok=True)
        for file in memory:
            self.write_file(folder / "memory" / file, "remember")
        return folder

    def session(
        self,
        cwd: Path | str,
        sid: str | None = None,
        calls: Sequence[tuple] = (),
        creates: Sequence = (),
        prompt: str | Sequence[str] = "hello",
        when: datetime = NOW,
        attached: Sequence[Path] = (),
    ) -> Path:
        sid = sid or str(uuid.uuid4())
        path = self.data_folder(encoded(cwd)) / f"{sid}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        common = {"cwd": str(cwd), "sessionId": sid.split("/")[0], "timestamp": iso(when)}
        rows: list[dict] = [{"type": "mode", "mode": "default"}]
        for text in [prompt] if isinstance(prompt, str) else prompt:
            rows.append({**common, "type": "user", "message": {"role": "user", "content": text}})
        for name, given, call_id in calls:
            block = {"type": "tool_use", "id": call_id, "name": name, "input": given}
            rows.append({**common, "type": "assistant", "message": {"role": "assistant", "content": [block]}})
        for file in attached:
            rows.append({**common, "type": "attachment", "attachment": {"type": "file", "filename": str(file)}})
        for file in creates:
            rows.append(
                {
                    **common,
                    "type": "user",
                    "message": {"role": "user", "content": [{"type": "tool_result"}]},
                    "toolUseResult": {"type": "create", "filePath": str(file), "content": "x"},
                }
            )
        path.write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows))
        set_mtime(path, when)
        return path

    def running(self, pid: int, sid: str, cwd: Path | str, version: str = "2.1.358") -> None:
        row = {"pid": pid, "sessionId": sid, "cwd": str(cwd), "version": version}
        self.write_file(self.claude / "sessions" / f"{pid}.json", json.dumps(row))

    # plugins

    def _stub(self, **merge: Any) -> None:
        self._merge(
            self.root / ".stub.json",
            {"tokens": {}, "extra": [], **{}} | merge if not (self.root / ".stub.json").exists() else merge,
        )

    def plugin(
        self,
        pid: str,
        installs: Sequence[tuple[str, Path | str | None]],
        enabled: bool = True,
        tokens: int = 0,
        skills: Sequence[str] = (),
        agents: Sequence[str] = (),
        hooks: bool = False,
        mcp: Sequence[str] = (),
        installed: datetime = NOW - 60 * DAY,
        what: str = "d",
    ) -> Path:
        name, _, market = pid.partition("@")
        folder = self.claude / "plugins/cache" / market / name / "1.0.0"
        self.write_file(folder / ".claude-plugin/plugin.json", json.dumps({"name": name, "description": what}))
        for s in skills:
            self.write_file(folder / "skills" / s / "SKILL.md", f"---\nname: {s}\ndescription: d\n---\n")
        for a in agents:
            self.write_file(folder / "agents" / f"{a}.md", f"---\nname: {a}\ndescription: d\n---\n")
        if hooks:
            self.write_file(folder / "hooks/hooks.json", '{"hooks": {"SessionStart": []}}')
        if mcp:
            self.write_file(folder / ".mcp.json", json.dumps({"mcpServers": {m: {"command": "x"} for m in mcp}}))
        rows = []
        for scope, project in installs:
            row = {"scope": scope, "installPath": str(folder), "version": "1.0.0", "installedAt": iso(installed)}
            if project:
                row["projectPath"] = str(project)
            rows.append(row)
            if scope == "user":
                self.settings(enabledPlugins={pid: enabled})
            elif project and Path(project).is_dir():
                self.settings(where=Path(project), local=scope == "local", enabledPlugins={pid: enabled})
        self._merge(self.claude / "plugins/installed_plugins.json", {"version": 2, "plugins": {pid: rows}})
        self._stub(tokens={pid: tokens})
        return folder

    def plugin_list_extra(self, rows: list[dict]) -> None:
        self._stub(extra=rows)

    def stub_fails(self, message: str) -> None:
        self._stub(fail=message)

    def stub_pretends(self) -> None:
        """The command says it worked but does nothing."""
        self._stub(pretend=True)

    def marketplace(self, name: str, repo: str) -> None:
        row = {"source": {"source": "github", "repo": repo}, "installLocation": "x", "lastUpdated": iso(NOW)}
        self._merge(self.claude / "plugins/known_marketplaces.json", {name: row})

    def claude_calls(self) -> list[dict]:
        log = self.root / "claude-calls.jsonl"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    # Claude Code's own data

    def versions(self, *names: str, current: str) -> None:
        for name in names:
            self.write_file(self.env.versions_dir / name, "binary")
        self.link(str(self.env.claude_link), self.env.versions_dir / current)

    def job(
        self,
        jid: str,
        state: str = "done",
        chat_copy_of: str | None = None,
        files: dict[str, str] | None = None,
        live: bool = False,
        pinned: bool = False,
        cwd: Path | str = "/w",
        days_old: int = 60,
    ) -> Path:
        folder = self.claude / "jobs" / jid
        when = NOW - days_old * DAY
        row = {
            "state": state,
            "name": jid,
            "intent": "do it",
            "cwd": str(cwd),
            "sessionId": f"s-{jid}",
            "createdAt": iso(when),
            "updatedAt": iso(when),
        }
        if chat_copy_of:
            row["forkParentSessionId"] = chat_copy_of
            self.write_file(folder / "parent-transcript.jsonl", "{}\n")
        self.write_file(folder / "state.json", json.dumps(row))
        for name, text in (files or {}).items():
            self.write_file(folder / name, text)
        for path in [p for p in folder.rglob("*") if p.is_file()]:
            set_mtime(path, when)
        if live:
            worker = {"pid": os.getpid(), "sessionId": f"s-{jid}", "cwd": str(cwd), "cliVersion": "2.1.358"}
            self._merge(self.claude / "daemon/roster.json", {"proto": 1, "workers": {jid: worker}})
        pins = self.claude / "jobs/pins.json"
        kept = json.loads(pins.read_text()) if pins.exists() else []
        pins.write_text(json.dumps(kept + [jid] if pinned else kept))
        return folder

    def paste(self, digest: str, referenced: bool, days_old: int) -> None:
        set_mtime(self.write_file(self.claude / "paste-cache" / f"{digest}.txt", "pasted"), NOW - days_old * DAY)
        row = {"display": "x", "pastedContents": {"1": {"id": 1, "contentHash": digest}} if referenced else {}}
        with (self.claude / "history.jsonl").open("a") as f:
            f.write(json.dumps(row) + "\n")

    def age(self, folder: Path, days: int) -> None:
        """Makes every file and link in a folder this old."""
        when = NOW - days * DAY
        for path in [p for p in folder.rglob("*") if p.is_file()]:
            set_mtime(path, when)
            os.utime(path, (when.timestamp(),) * 2, follow_symlinks=False)

    def program(self, name: str) -> None:
        """An installed program, next to the stand-in for `claude`."""
        path = self.root.parent / "bin" / name
        path.write_text("#!/bin/sh\n")
        path.chmod(0o755)

    def terminal(self, *rows: tuple[int, str]) -> None:
        """Commands in the terminal history, each with how many days ago it ran."""
        lines = [f": {int((NOW - days * DAY).timestamp())}:0;{command}\n" for days, command in rows]
        self.at(".zsh_history").write_text("".join(lines))

    def typed(self, text: str, project: Path | str, days_old: int = 0) -> None:
        """A prompt in Claude Code's own list of prompts."""
        row = {"display": text, "project": str(project), "timestamp": int((NOW - days_old * DAY).timestamp() * 1000)}
        with (self.claude / "history.jsonl").open("a") as f:
            f.write(json.dumps(row) + "\n")

    # one of everything

    def fill(self) -> FakeHome:
        old = NOW - 300 * DAY
        self.skill("write-tests", "Test-driven development", source="someone/skills")
        self.skill("old-helper", "Moves files to a new style", source="someone/skills")
        self.skill("my-own", "Written by hand")
        self.pack("big-pack", ["qa", "ship"])
        self.synced_skill("from-account")
        app = self.repo("Developer/shop-basket", remote="me/shop-basket", files={"README.md": "# Shop\n\nA basket.\n"})
        self.write(app, "docs/superpowers/specs/rules.md", "plans/rules-plan.md", "graphify-out/graph.json")
        self.skill("deploy", "Deploys the shop", where=app, tracked=True)
        self.session(
            app,
            calls=[("Skill", {"skill": "write-tests"}, "c1"), ("mcp__db__query", {}, "c2")],
            prompt="Build a basket",
            creates=[app / "notes/idea.md"],
        )
        self.write(app, "notes/idea.md")
        bot = self.repo("Developer/workshop-bot", files={"bot.py": "x"}, date=old)
        self.session(bot, prompt="Make a bot for the workshop", when=old)
        for base, _, files in os.walk(bot):
            for name in files:
                set_mtime(Path(base) / name, old)
        self.session(self.root / "Developer/gone", when=NOW - 100 * DAY)
        self.claude_json(
            githubRepoPaths={"me/gone": [str(self.root / "Developer/gone")]},
            mcpServers={
                "db": {"command": "db-server", "args": [SECRET], "env": {"KEY": SECRET}},
                "web": {"type": "http", "url": f"https://example.com/{SECRET}", "headers": {"A": SECRET}},
            },
            projects={str(app): {"mcpServers": {"pg": {"command": "pg", "env": {"PASSWORD": SECRET}}}}},
            claudeAiMcpEverConnected=["claude.ai Slack"],
        )
        self.plugin(
            "api-toolkit@tools", [("user", None)], tokens=2806, skills=["design-api"], what="Designs and checks APIs"
        )
        self.plugin(
            "cloud-core@tools",
            [("local", app), ("local", self.root / "Developer/gone")],
            tokens=8877,
            what="Cloud commands",
        )
        self.plugin("team-flow@tools", [("project", app)], tokens=300, skills=["flow"], what="How our team works")
        self.marketplace("tools", "someone/tools")
        self.marketplace("empty", "someone/empty")
        self.versions("2.1.356", "2.1.357", "2.1.358", current="2.1.358")
        self.job("old-job", chat_copy_of="missing-chat")
        self.job("working-job", state="blocked", files={"tmp/out.py": "x" * 5000})
        self.paste("aaaa", referenced=False, days_old=60)
        self.data_folder(encoded(self.root / "Developer/gone"), memory=["notes.md"])
        return self


if __name__ == "__main__":
    target = Path(sys.argv[1]).absolute()
    if target.exists():
        sys.exit(f"{target} already exists")
    target.mkdir(parents=True)
    FakeHome(target).fill()
    print(f"Built {target}")
