import os

from cc_attic.model import Kind
from cc_attic.scan.parts import chat_paths, output_folders, project_parts
from cc_attic.scan.projects import encode, scan_projects
from cc_attic.store import DEFAULTS, Store
from cc_attic.usage import scan_usage
from tests.fakehome import DAY, NOW, set_mtime


def parts(home, path):
    usage = scan_usage(home.env)
    project = next(i for i in scan_projects(home.env, usage, DEFAULTS) if i.path == path)
    return {g.key: g for g in project_parts(home.env, usage, project, Store(home.env))}


def names(group):
    return {i.name for i in group.items}


def test_groups(home):
    p = home.repo("w/a", files={"README.md": "x"})
    home.write(
        p, "docs/superpowers/specs/one.md", "plans/two.md", ".superpowers/three.md", "graphify-out/g.json",
        ".claude/skills/s/SKILL.md", "notes/idea.md", "notes/mine.md", "node_modules/x/specs/no.md",
    )  # fmt: skip
    home.session(p, creates=[p / "notes/idea.md", p / "plans/two.md", p / "gone.md", p / "code.py"])
    g = parts(home, p)
    assert list(g) == ["chats", "specs", "docs", "output", "setup", "memory"]
    assert names(g["specs"]) == {"one.md", "two.md", "three.md"} and names(g["docs"]) == {"idea.md"}
    assert names(g["output"]) == {"graphify-out"} and names(g["setup"]) == {"s"}
    assert g["output"].items[0].labels == ["can be rebuilt"]


def test_documents_have_a_title_a_date_and_a_size(home):
    p = home.repo("w/a")
    set_mtime(home.write_file("w/a/specs/x.md", "intro\n\n# The *real* title\n"), NOW - 5 * DAY)
    home.write_file("w/a/specs/y.md", "no heading")
    home.session(p)
    x, y = sorted(parts(home, p)["specs"].items, key=lambda i: i.name)
    assert (x.what, x.added, x.kind, x.id) == ("The real title", NOW - 5 * DAY, Kind.DOC, f"doc:{x.path}")
    assert x.size > 0 and y.what == ""


def test_files_in_git_are_locked(home):
    p = home.repo("w/a", files={"specs/kept.md": "x"})
    home.write(p, "specs/new.md")
    home.session(p)
    assert {i.name: i.lock for i in parts(home, p)["specs"].items} == {"kept.md": "in git", "new.md": None}


def test_folder_with_any_tracked_file_is_locked(home):
    p = home.repo("w/a", files={"graphify-out/r.md": "x"})
    home.session(p)
    assert parts(home, p)["output"].items[0].lock == "partly in git"


def test_everything_is_locked_when_git_cannot_answer(home):
    p = home.repo("w/a")
    home.write(p, "specs/new.md", "graphify-out/x")
    home.session(p)
    (p / ".git/HEAD").write_text("nonsense")
    g = parts(home, p)
    assert g["specs"].items[0].lock == g["output"].items[0].lock == "git could not be read"


def test_running_chat_is_locked(home):
    p = home.repo("w/a")
    sid = home.session(p, prompt="fix the login").stem
    home.running(pid=os.getpid(), sid=sid, cwd=p)
    chat = parts(home, p)["chats"].items[0]
    assert (chat.lock, chat.what, chat.id) == ("running now", "fix the login", f"chat:{sid}")


def test_a_chat_takes_its_folder_and_file_history_with_it(home):
    path = home.session(home.repo("w/a"))
    session = scan_usage(home.env).sessions[0]
    assert chat_paths(home.env, session) == [path]
    home.write_file(path.with_suffix("") / "tool-results/x.txt", "x" * 9000)
    history = home.write_file(home.claude / "file-history" / path.stem / "v1").parent
    assert chat_paths(home.env, session) == [path, path.with_suffix(""), history]
    assert parts(home, home.at("w/a"))["chats"].items[0].size > 9000


def test_setup_and_memory_are_always_locked(home):
    p = home.repo("w/a")
    home.write(p, ".claude/settings.local.json", "CLAUDE.md", ".mcp.json", ".claude/rules/r.md", ".claude/odd.json")
    home.data_folder(encode(p), memory=["m.md"])
    home.session(p, creates=[p / "CLAUDE.md"])
    g = parts(home, p)
    assert g["memory"].lock == "protected" and [i.lock for i in g["memory"].items] == ["protected"]
    assert {i.name: i.lock for i in g["setup"].items} == {
        "settings.local.json": "protected", "CLAUDE.md": "protected", ".mcp.json": "protected", "odd.json": "protected",
        "rules/r.md": None,
    }  # fmt: skip
    assert g["docs"].items == []


def test_nested_projects_files_are_left_out(home):
    p, q = home.repo("w/a"), home.repo("w/a/inner")
    home.write(q, "specs/x.md", "graphify-out/x")
    home.write(p, ".claude/worktrees/t/specs/y.md")
    home.session(p)
    home.session(q, creates=[q / "idea.md"])
    home.write(q, "idea.md")
    g = parts(home, p)
    assert g["specs"].items == g["docs"].items == g["output"].items == []


def test_kept_items_are_marked(home):
    p = home.repo("w/a")
    home.write(p, "specs/x.md")
    home.session(p)
    Store(home.env).keep(f"doc:{p / 'specs/x.md'}", True)
    assert parts(home, p)["specs"].items[0].kept


def test_output_folders_know_when_they_last_changed(home):
    p = home.repo("w/a")
    set_mtime(home.write_file("w/a/packages/x/graphify-out/deep/f"), NOW - 100 * DAY)
    set_mtime(home.write_file("w/a/.gstack/g"), NOW - 5 * DAY)
    got = {path.name: changed for path, changed in output_folders(p)}
    assert got == {"graphify-out": NOW - 100 * DAY, ".gstack": NOW - 5 * DAY}
