import dataclasses
import json
import os

import pytest

from cc_attic.inventory import look_inside, scan
from cc_attic.model import Kind
from cc_attic.removal import check, move_all
from cc_attic.store import Store
from cc_attic.trash import Refused, Trash, examine
from tests.fakehome import DAY, NOW, set_mtime, snapshot


class Look:
    """What the app has in hand when the user picks things."""

    def __init__(self, home):
        self.home, self.env, self.store = home, home.env, Store(home.env)
        self.inv = scan(self.env, self.store, NOW)
        self.trash = Trash(self.env, self.store, lambda: NOW)

    def item(self, name):
        found = [i for i in self.inv.items if i.name == name and i.kind is not Kind.MEMORY]
        assert len(found) == 1, [i.id for i in self.inv.items]
        return found[0]

    def inside(self, project, *names):
        groups = look_inside(self.inv, self.env, self.item(project), self.store)
        found = {i.name: i for g in groups for i in g.items}
        return [found[n] for n in names]

    def check(self, item, *together):
        return check(item, self.inv, self.env, self.store, {i.id for i in together})

    def move(self, *items):
        return move_all(items, self.inv, self.env, self.store, self.trash, None)

    def refused(self, item, *others):
        """The reason, which has to be the same before asking and when moving. Nothing may have moved."""
        before = snapshot(self.home.root)
        why = self.check(item, item, *others).refused
        (outcome, *_) = self.move(item)
        assert why and outcome.error == why and outcome.entry is None
        assert snapshot(self.home.root) == before and self.trash.entries() == []
        return why


@pytest.fixture
def a(home):
    """A project whose work is all on a remote, with two chats and a memory."""
    path = home.repo("w/a", remote="me/a", files={"main.py": "x", ".gitignore": ".env\n"})
    home.session(path, "s1", prompt="first")
    home.session(path, "s2", prompt="second")
    home.write_file(home.claude / "file-history/s1/x", "old text")
    home.data_folder(home.claude.joinpath("projects", home.session(path, "s1").parent.name), memory=["MEMORY.md"])
    return home


# whole projects


def test_whole_project_takes_its_chats_and_leaves_memory(a):
    look = Look(a)
    (outcome,) = look.move(look.item("a"))
    assert outcome.error is None and not a.at("w/a").exists()
    data = next((a.claude / "projects").glob("*w-a"))
    assert [p.name for p in data.iterdir()] == ["memory"]
    assert not (a.claude / "file-history/s1").exists()
    entry = outcome.entry
    assert {i.src.name for i in entry.items} == {"a", "s1.jsonl", "s2.jsonl", "s1"} and not entry.only_copy
    look.trash.restore(entry.id)
    assert a.at("w/a/main.py").exists() and (data / "s1.jsonl").exists() and (a.claude / "file-history/s1/x").exists()


def test_chat_count(a):
    look = Look(a)
    assert look.check(look.item("a")).chats == 2


def runs_mcp_server(home):
    home.claude_json(mcpServers={"own": {"command": "python", "args": [str(home.at("w/a/main.py"))]}})


def runs_marketplace(home):
    home.write_file(
        home.claude / "plugins/known_marketplaces.json", f'{{"m": {{"source": {{"path": "{home.at("w/a")}"}}}}}}'
    )


def runs_hook(home):
    home.settings(hooks={"Stop": [{"hooks": [{"type": "command", "command": f"{home.at('w/a')}/run.sh"}]}]})


def has_worktrees(home):
    home.worktree(home.at("w/a"), "elsewhere/tree")


def chat_running(home):
    home.running(os.getpid(), "s9", home.at("w/a/src"))


def contains_project(home):
    home.session(home.repo("w/a/inner"))


def kept_file(home):
    Store(home.env).keep(f"doc:{home.at('w/a')}/specs/x.md", True)


def kept_itself(home):
    Store(home.env).keep(f"project:{home.at('w/a')}", True)


def broken_setup(home):
    home.at(".claude.json").write_text("{half")


def new_file(home):
    set_mtime(home.write_file("w/a/new.py"), NOW + DAY)


REFUSALS = [
    (runs_mcp_server, "an MCP server runs from here"),
    (runs_marketplace, "a plugin marketplace runs from here"),
    (runs_hook, "a hook or status line runs from here"),
    (has_worktrees, "other git worktrees depend on it"),
    (chat_running, "a Claude Code session is running here"),
    (contains_project, "it contains another project"),
    (kept_file, "you marked something in it to keep: x.md"),
    (kept_itself, "you marked it to keep"),
    (broken_setup, "it can't be checked what runs from here"),
]


@pytest.mark.parametrize("change, why", REFUSALS, ids=lambda v: getattr(v, "__name__", ""))
def test_a_project_that_must_stay(a, change, why):
    change(a)
    look = Look(a)
    assert look.refused(look.item("a")) == why


@pytest.mark.parametrize(
    "change, why",
    [*REFUSALS, (new_file, "it changed after the list was made. Press r to look again")],
    ids=lambda v: getattr(v, "__name__", ""),
)
def test_changed_after_the_list_was_made(a, change, why):
    look = Look(a)
    item = look.item("a")
    change(a)
    look.store = Store(a.env)
    assert look.refused(item) == why


def test_a_worktree_must_stay(a):
    a.session(a.worktree(a.at("w/a"), "w/tree"))
    look = Look(a)
    assert look.refused(look.item("tree")) == "this is a git worktree"


def test_another_disk(a, monkeypatch):
    from cc_attic import trash

    look = Look(a)
    real = trash.disk_of
    monkeypatch.setattr(trash, "disk_of", lambda p: 7 if ".cc-attic" in str(p) else real(p))
    assert look.refused(look.item("a")) == "it is on a different disk from the Trash"


def test_a_project_that_is_gone_already(a):
    look = Look(a)
    item = look.item("a")
    a.at("w/a").rename(a.at("w/b"))
    assert look.refused(item) == "a is no longer there"


# what may be the only copy


@pytest.mark.parametrize(
    "make, why",
    [
        (lambda h: h.repo("w/p", remote="me/p"), []),
        (lambda h: h.repo("w/p"), ["no remote"]),
        (lambda h: h.repo("w/p", remote="me/p", pushed=False), ["1 commit not pushed"]),
        (lambda h: h.repo("w/p", remote="me/p", dirty=True), ["1 uncommitted file"]),
        (lambda h: h.write_file("w/p/CLAUDE.md").parent, ["it isn't in git"]),
    ],
)
def test_only_copy_of_a_project(home, make, why):
    home.session(make(home))
    look = Look(home)
    assert look.check(look.item("p")).only_copy == why
    assert look.move(look.item("p"))[0].entry.only_copy is bool(why)


def test_a_stash_is_an_only_copy(a):
    a.write_file("w/a/main.py", "changed")
    a.git(a.at("w/a"), "stash")
    look = Look(a)
    assert look.check(look.item("a")).only_copy == ["1 stash"]


def test_a_repository_hidden_inside_is_an_only_copy(a):
    a.write_file("w/a/.gitignore", "vendor/\n.env\n")
    a.commit_all(a.at("w/a"))
    a.git(a.at("w/a"), "update-ref", "refs/remotes/origin/main", "HEAD")
    a.repo("w/a/vendor/own-lib")
    look = Look(a)
    assert look.check(look.item("a")).only_copy == ["it holds the repository own-lib: no remote"]


def test_work_done_after_the_list_was_made_is_asked_about(a):
    look = Look(a)
    item = look.item("a")
    a.git(a.at("w/a"), "commit", "-q", "--allow-empty", "-m", "new")
    assert look.move(item)[0].entry.only_copy


def test_ignored_env_file_is_mentioned(a):
    a.write_file("w/a/.env", "KEY=1")
    a.write_file("w/a/node_modules/x/.env", "KEY=1")
    look = Look(a)
    found = look.check(look.item("a"))
    assert found.warnings == ["It has a .env file that isn't in git"] and found.only_copy == ["git ignores .env"]


SYNCED = "The folder is synced. It also disappears from your other devices"


@pytest.mark.parametrize("place", ["Dropbox/p", "OneDrive/p", "Google Drive/p"])
def test_synced_folder_warns(home, place):
    home.session(home.write_file(f"{place}/specs/x.md").parent.parent)
    look = Look(home)
    assert look.check(look.item("p")).warnings == [SYNCED]
    assert look.check(*look.inside("p", "x.md")).warnings == [SYNCED]


def test_a_folder_that_icloud_links_to_warns(home):
    home.session(home.repo("Documents/p", remote="me/p"))
    home.link("Library/Mobile Documents/com~apple~CloudDocs/Documents", home.at("Documents"))
    look = Look(home)
    assert look.check(look.item("p")).warnings == [SYNCED]


# inside a project


@pytest.fixture
def shop(home):
    app = home.repo("w/shop", files={"main.py": "x", "specs/shared.md": "x"})
    home.write(app, "specs/one.md", "specs/two.md", "graphify-out/graph.json", ".gstack/x.json", ".claude/rules/own.md")
    home.skill("own-skill", where=app)
    home.session(app, "s1", prompt="hello")
    home.write_file(home.claude / "file-history/s1/x", "old text")
    return home


def test_things_picked_in_one_project_are_one_entry(shop):
    look = Look(shop)
    picked = look.inside("shop", "one.md", "two.md", "graphify-out", "hello", "own-skill")
    done = look.move(*picked)
    assert [o.error for o in done] == [None] * 5
    (entry,) = look.trash.entries()
    assert entry.title == "5 things in shop" and entry.only_copy and {o.entry.id for o in done} == {entry.id}
    assert not shop.at("w/shop/specs/one.md").exists() and shop.at("w/shop/specs/shared.md").exists()
    assert not (shop.claude / "file-history/s1").exists()
    look.trash.restore(entry.id)
    assert shop.at("w/shop/specs/one.md").exists() and shop.at("w/shop/.claude/skills/own-skill/SKILL.md").exists()


def test_one_thing_keeps_its_name(shop):
    look = Look(shop)
    assert look.move(*look.inside("shop", "one.md"))[0].entry.title == "one.md in shop"


def test_only_copies_inside_a_project(shop):
    look = Look(shop)
    names = ("one.md", "graphify-out", ".gstack", "hello", "own-skill", "rules/own.md")
    found = {i.name: look.check(i).only_copy for i in look.inside("shop", *names)}
    assert found == {
        "one.md": ["it isn't in git"], "graphify-out": [], ".gstack": [], "hello": [],
        "own-skill": ["no known source"], "rules/own.md": ["it isn't in git"],
    }  # fmt: skip


def test_files_in_git_must_stay(shop):
    look = Look(shop)
    (item,) = look.inside("shop", "shared.md")
    assert look.refused(item) == "in git"


def test_a_file_added_to_git_after_the_list_was_made(shop):
    look = Look(shop)
    items = look.inside("shop", "one.md", "graphify-out", "own-skill", "rules/own.md")
    shop.git(shop.at("w/shop"), "add", "-f", ".")
    assert [o.error for o in look.move(*items)] == ["in git", "partly in git", "in git", "in git"]
    assert shop.at("w/shop/specs/one.md").exists() and look.trash.entries() == []


@pytest.mark.parametrize("name, path", [("one.md", "specs/one.md"), ("graphify-out", "graphify-out/new.json")])
def test_a_file_edited_after_the_list_was_made(shop, name, path):
    look = Look(shop)
    (item,) = look.inside("shop", name)
    set_mtime(shop.write_file(f"w/shop/{path}", "my new thoughts"), NOW + DAY)
    assert look.refused(item) == "it changed after the list was made. Press r to look again"


def test_a_file_marked_to_keep_after_it_was_picked(shop):
    look = Look(shop)
    (item,) = look.inside("shop", "one.md")
    look.store.keep(item.id, True)
    assert look.refused(item) == "you marked it to keep"


def test_a_chat_that_runs_or_goes_on_must_stay(shop):
    look = Look(shop)
    (chat,) = look.inside("shop", "hello")
    shop.running(os.getpid(), "s1", shop.at("w/shop"))
    assert look.refused(chat) == "a Claude Code session is running here"


def test_a_chat_that_went_on_must_stay(shop):
    look = Look(shop)
    (chat,) = look.inside("shop", "hello")
    shop.session(shop.at("w/shop"), "s1", prompt="hello", when=NOW + DAY)
    assert look.refused(chat) == "it changed after the list was made. Press r to look again"


def test_memory_and_settings_must_stay(shop):
    shop.write_file("w/shop/CLAUDE.md")
    look = Look(shop)
    (rules,) = look.inside("shop", "CLAUDE.md")
    assert look.refused(rules) == "protected"
    rules.lock = None  # even when a mistake elsewhere lets it through
    assert look.refused(rules) == "it's protected"


def test_one_failure_does_not_stop_the_others(shop):
    look = Look(shop)
    one, shared, two = look.inside("shop", "one.md", "shared.md", "two.md")
    assert [o.error for o in look.move(one, shared, two)] == [None, "in git", None]
    assert len(look.trash.entries()[0].items) == 2


# skills


def test_skills_move_one_by_one(home):
    home.skill("mine"), home.skill("theirs", source="a/b")
    look = Look(home)
    done = look.move(look.item("mine"), look.item("theirs"))
    assert [(o.entry.title, o.entry.only_copy) for o in done] == [("mine", True), ("theirs", False)]
    assert not (home.claude / "skills/mine").exists()


def test_only_copy_of_a_skill_is_looked_at_again(home):
    folder = home.skill("theirs", source="a/b")
    look = Look(home)
    item = look.item("theirs")
    assert look.check(item).only_copy == []
    with (folder / "SKILL.md").open("a") as f:
        f.write("my own change")
    assert look.check(item).only_copy == ["you edited it after it was installed"]
    assert look.move(item)[0].entry.only_copy


def test_installed_skill_warns_that_an_update_may_bring_it_back(home):
    home.skill("theirs", source="a/b")
    look = Look(home)
    assert look.check(look.item("theirs")).warnings == ["What installed it may bring it back on its next update"]


def test_mentioned_by_warns_unless_moved_together(home):
    home.skill("base"), home.skill("user", body="Use the `/base` skill")
    look = Look(home)
    base, user = look.item("base"), look.item("user")
    assert look.check(base).warnings == ["The skill user mentions it"]
    assert look.check(base, base, user).warnings == []


def test_pack_folder_needs_all_its_skills(home):
    home.pack("big", ["one", "two"])
    look = Look(home)
    big, one, two = (look.item(n) for n in ("big", "one", "two"))
    assert look.refused(big) == "2 skills still use this folder: one, two"
    assert look.check(big, big, one).refused == "1 skill still uses this folder: two"
    done = look.move(big, one, two)
    assert [o.error for o in done] == [None] * 3
    for outcome in done:
        look.trash.restore(outcome.entry.id)
    assert (home.claude / "skills/one/SKILL.md").read_text().startswith("---")


def test_a_pack_stays_when_one_of_its_skills_could_not_move(home):
    home.pack("big", ["one", "two"])
    look = Look(home)
    look.store.keep("skill:user:two", True)
    done = look.move(*(look.item(n) for n in ("big", "one", "two")))
    assert [o.error for o in done] == ["1 skill still uses this folder: two", None, "you marked it to keep"]
    assert (home.claude / "skills/big/two/SKILL.md").exists()


def test_a_skill_that_a_hook_or_server_runs_from_must_stay(home):
    folder = home.skill("guard")
    home.settings(hooks={"Stop": [{"hooks": [{"type": "command", "command": f"bash {folder}/run.sh"}]}]})
    look = Look(home)
    assert look.refused(look.item("guard")) == "a hook or status line runs from here"


def test_a_skill_whose_program_is_in_a_hook_warns(home):
    home.skill("graphify"), home.program("graphify")
    app = home.repo("w/app")
    home.session(app)
    home.settings(where=app, hooks={"Stop": [{"hooks": [{"type": "command", "command": "graphify update"}]}]})
    look = Look(home)
    assert look.check(look.item("graphify")).warnings == ["A hook runs its program, in app"]


# Claude Code's stored data


def test_an_old_version_moves_unless_it_became_the_current_one(home):
    home.versions("1.0.1", "1.0.2", "1.0.3", current="1.0.3")
    look = Look(home)
    old = look.item("1.0.1")
    home.env.claude_link.unlink()
    home.link(str(home.env.claude_link), home.env.versions_dir / "1.0.1")
    assert look.refused(old) == "current version"
    home.env.claude_link.unlink()
    home.link(str(home.env.claude_link), home.env.versions_dir / "1.0.3")
    (done,) = look.move(old)
    assert done.entry.title == "Claude Code 1.0.1" and not (home.env.versions_dir / "1.0.1").exists()


def test_only_pasted_text_that_is_still_unused_goes(home):
    home.paste("aaaa", referenced=False, days_old=60)
    home.paste("bbbb", referenced=False, days_old=60)
    look = Look(home)
    pasted = look.item("Pasted text")
    home.paste("bbbb", referenced=True, days_old=60)
    assert look.move(pasted)[0].error is None
    assert [p.name for p in (home.claude / "paste-cache").iterdir()] == ["bbbb.txt"]


def test_chats_of_a_missing_project(home):
    home.session(home.at("w/gone"), "s1", when=NOW - 50 * DAY)
    look = Look(home)
    item = look.item("~/w/gone")
    assert look.check(item).chats == 1
    home.repo("w/gone")
    assert look.refused(item) == "its project folder is there again"
    home.at("w/gone").rename(home.at("w/away"))
    assert look.move(item)[0].entry.title == "Chats of ~/w/gone"
    assert not list((home.claude / "projects").glob("*/s1.jsonl"))


def test_chats_of_a_project_that_may_have_moved_warn(home):
    home.repo("w/new", remote="me/x")
    home.session(home.at("w/old"), "s1")
    home.claude_json(githubRepoPaths={"me/x": [str(home.at("w/old"))]})
    look = Look(home)
    assert look.check(look.item("~/w/old")).warnings == ["Its project may only have moved"]


def test_jobs_stay_until_moving_them_was_tested(home):
    home.job("old")
    look = Look(home)
    assert look.refused(look.item("old")) == "not checked yet"


def test_nothing_outside_what_was_picked_changes(full_home):
    look = Look(full_home)
    before = snapshot(full_home.root)
    names = ("old-helper", "workshop-bot", "2.1.356", "Pasted text", "~/Developer/gone")
    done = look.move(*(look.item(n) for n in names))
    assert [o.error for o in done] == [None] * 5
    gone = {k for k in before if k not in snapshot(full_home.root)}
    after = snapshot(full_home.root)
    assert all(before[k] == v for k, v in after.items()) and gone
    allowed = ("skills/old-helper", "workshop-bot", "2.1.356", "paste-cache/aaaa", "projects/", "file-history/")
    assert all(any(part in k for part in allowed) for k in gone)
    assert not any("memory" in k for k in gone)
    for outcome in done:
        look.trash.restore(outcome.entry.id)
    assert snapshot(full_home.root) == before


# more that must stay


def test_a_project_holding_a_worktree_of_another_one(a):
    a.worktree(a.repo("w/other"), "w/a/tree")
    look = Look(a)
    assert look.refused(look.item("a")) == "it contains a git worktree"


def test_a_project_holding_one_without_chats(home):
    outer = home.repo("w", remote="me/w", files={".gitignore": "inner/\n"})
    home.session(outer)
    home.repo("w/inner", remote="me/inner", files={"CLAUDE.md": "x"})
    look = Look(home)
    assert look.item("inner") and look.refused(look.item("w")) == "it contains another project"


def test_a_skill_stays_when_the_setup_cannot_be_read(home):
    home.skill("mine")
    look = Look(home)
    item = look.item("mine")
    home.at(".claude.json").write_text("{half")
    assert look.refused(item) == "it can't be checked what runs from here"


def test_chats_of_a_missing_project_that_run_or_are_gone(home):
    home.session(home.at("w/gone"), "s1", when=NOW - 50 * DAY)
    look = Look(home)
    item = look.item("~/w/gone")
    home.running(os.getpid(), "s1", home.at("w"))
    assert look.refused(item) == "a Claude Code session is running here"
    for file in home.claude.glob("sessions/*"):
        file.unlink()
    next((home.claude / "projects").glob("*/s1.jsonl")).unlink()
    assert look.refused(item) == "there is nothing left to move"


def test_a_cache_that_is_empty_by_now(home):
    home.paste("aaaa", referenced=False, days_old=60)
    look = Look(home)
    item = look.item("Pasted text")
    (home.claude / "paste-cache/aaaa.txt").unlink()
    assert look.refused(item) == "there is nothing left to move"


def test_memory_left_behind_can_never_go(home):
    home.data_folder("-w-gone", memory=["MEMORY.md"])
    look = Look(home)
    (item,) = [i for i in look.inv.items if i.kind is Kind.MEMORY]
    item.lock = None
    assert look.refused(item) == "it can't be removed here"


# found by the independent review


def test_ignored_work_is_asked_about(a):
    a.write_file("w/a/.gitignore", ".claude/\n/docs/\n")
    a.commit_all(a.at("w/a"))
    a.git(a.at("w/a"), "update-ref", "refs/remotes/origin/main", "HEAD")
    a.skill("my-deploy", where=a.at("w/a"))
    a.write_file("w/a/docs/design.md")
    look = Look(a)
    assert look.check(look.item("a")).only_copy == ["git ignores .claude, docs"]
    assert look.move(look.item("a"))[0].entry.only_copy


def test_a_repository_inside_a_build_folder_is_an_only_copy(a):
    a.write_file("w/a/.git/info/exclude", "build/\n")
    a.repo("w/a/build/own-tool")
    look = Look(a)
    assert look.check(look.item("a")).only_copy == ["it holds the repository own-tool: no remote"]


def test_a_submodule_with_work_that_was_never_pushed_is_an_only_copy(a):
    lib, p = a.repo("else/lib", remote="me/lib"), a.at("w/a")
    a.git(p, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(lib), "lib")
    a.git(p / "lib", "remote", "set-url", "origin", "git@github.com:me/lib.git")
    a.write_file(p / "lib/fix.py")
    a.commit_all(p / "lib"), a.commit_all(p)
    a.git(p, "update-ref", "refs/remotes/origin/main", "HEAD")
    look = Look(a)
    assert look.check(look.item("a")).only_copy == ["it holds the repository lib: 1 commit not pushed"]


def linked_settings(home):
    home.link(".claude/settings.json", home.write_file("w/a/claude/settings.json", "{}"))


def linked_memory(home):
    data = next((home.claude / "projects").glob("*w-a"))
    (data / "memory").rename(home.at("w/a/memory"))
    (data / "memory").symlink_to(home.at("w/a/memory"))


def worktree_of_one_inside(home):
    home.write_file("w/a/.git/info/exclude", "vendor/\n")
    home.worktree(home.repo("w/a/vendor/lib", remote="me/lib"), "elsewhere/tree")


def shared_clone(home):
    home.git(home.root, "clone", "-q", "--shared", str(home.at("w/a")), str(home.at("w/b")))
    home.session(home.at("w/b"))


def shared_clone_without_chats(home):
    home.git(home.root, "clone", "-q", "--shared", str(home.at("w/a")), str(home.at("w/c")))


def server_of_another_project(home):
    other = home.repo("w/other")
    home.session(other)
    home.write_file(other / ".mcp.json", json.dumps({"mcpServers": {"x": {"command": f"{home.at('w/a')}/run"}}}))


def unreadable_chat(home):
    home.write_file(".claude/sessions/1.json", f'{{"pid": {os.getpid()}, "cwd": "')


@pytest.mark.parametrize(
    "change, why",
    [
        (linked_settings, "Claude Code's own files are linked from here"),
        (linked_memory, "Claude Code's own files are linked from here"),
        (worktree_of_one_inside, "other git worktrees depend on it"),
        (shared_clone, "the repository b borrows its history from here"),
        (shared_clone_without_chats, "the repository c borrows its history from here"),
        (server_of_another_project, "an MCP server runs from here"),
        (unreadable_chat, "it can't be checked whether a Claude Code session is running"),
    ],
)
def test_a_project_that_others_depend_on_must_stay(a, change, why):
    change(a)
    look = Look(a)
    assert look.refused(look.item("a")) == why


def test_the_record_of_a_chat_that_ended_long_ago_does_not_stop_anything(a):
    set_mtime(a.write_file(".claude/sessions/1.json", "{half"), NOW - 400 * DAY)
    look = Look(a)
    assert look.check(look.item("a")).refused is None


def test_a_document_that_claude_code_links_to_must_stay(shop):
    shop.link(".claude/CLAUDE.md", shop.at("w/shop/specs/one.md"))
    look = Look(shop)
    (doc,) = look.inside("shop", "one.md")
    assert look.refused(doc) == "Claude Code's own files are linked from here"


def test_a_standard_folder_in_another_spelling_must_stay(home):
    home.write_file("Documents/CLAUDE.md")
    if not home.at("documents").exists():
        pytest.skip("this disk tells upper and lower case apart")
    with pytest.raises(Refused, match="standard folders"):
        examine([home.at("documents")], home.env, home.at("documents"))


def test_a_project_inside_is_found_in_any_spelling(a):
    set_mtime(a.write_file("w/a/inner/x"), NOW - DAY)
    look = Look(a)
    other = a.at("w/A/inner")
    if not other.exists():
        pytest.skip("this disk tells upper and lower case apart")
    item = look.item("a")
    look.inv.items.append(dataclasses.replace(item, id="project:other", path=other))
    assert look.check(item).refused == "it contains another project"


# skills


def test_a_pack_the_user_wrote_is_an_only_copy(home):
    file = home.write_file(".claude/skills/my-pack/alpha/SKILL.md", "---\nname: alpha\n---\n")
    home.write_file(".claude/skills/my-pack/SKILL.md", "---\nname: my-pack\n---\n")
    home.link(".claude/skills/alpha/SKILL.md", file)
    look = Look(home)
    pack, alpha = look.item("my-pack"), look.item("alpha")
    assert look.check(pack, pack, alpha).only_copy == ["no known source"]
    assert [o.entry.only_copy for o in look.move(pack, alpha)] == [True, False]


def test_own_files_next_to_a_linked_skill_are_an_only_copy(home):
    home.pack("big-pack", ["qa", "ship"])
    home.write_file(".claude/skills/qa/notes.md"), home.write_file(".claude/skills/ship/.DS_Store")
    look = Look(home)
    assert look.item("qa").extra["only_copy"] and not look.item("ship").extra["only_copy"]
    assert look.check(look.item("qa")).only_copy == ["it has files of its own"]
    assert look.check(look.item("ship")).only_copy == []


# marks


def test_a_kept_chat_keeps_the_chats_of_a_missing_project(home):
    home.session(home.at("w/gone"), "s1"), home.session(home.at("w/gone"), "s2")
    Store(home.env).keep("chat:s1", True)
    look = Look(home)
    item = next(i for i in look.inv.items if i.kind is Kind.ORPHAN_CHATS)
    assert look.refused(item) == "you marked something in it to keep: a chat"


def test_a_mark_made_in_another_window_counts(a):
    look = Look(a)
    item = look.item("a")
    Store(a.env).keep(item.id, True)
    assert look.refused(item) == "you marked it to keep"


def test_nothing_moves_while_the_marks_cannot_be_read(a):
    look = Look(a)
    item = look.item("a")
    a.write_file(".cc-attic/marks.json", "{half")
    why = "what you marked to keep can't be read. Repair or delete ~/.cc-attic/marks.json"
    assert look.refused(item) == why
    look = Look(a)  # and it stays that way
    assert look.refused(look.item("a")) == why
