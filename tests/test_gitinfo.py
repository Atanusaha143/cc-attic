import pytest

from cc_attic.gitinfo import Owned, is_ignored, is_worktree, repo, repo_key, repo_root, tracked
from tests.fakehome import NOW, tree_state


@pytest.mark.parametrize(
    "url",
    [
        "git@github.com:Me/App.git",
        "https://github.com/me/app",
        "ssh://git@github.com/me/app.git",
        "https://user:token@github.com/me/app.git/",
    ],
)
def test_repo_key(url):
    assert repo_key(url) == "me/app"


def test_clean_pushed_repo_is_not_an_only_copy(home):
    r = repo(home.repo("w/a", remote="me/a"))
    assert r.only_copy == [] and r.last_commit == NOW and r.remote == "git@github.com:me/a.git"


def test_reasons_for_only_copy(home):
    assert repo(home.repo("w/b")).only_copy == ["no remote"]
    assert "1 commit not pushed" in repo(home.repo("w/c", remote="me/c", pushed=False)).only_copy
    assert "1 uncommitted file" in repo(home.repo("w/d", remote="me/d", dirty=True)).only_copy


def test_untracked_files_and_stashes_count(home):
    p = home.repo("w/a", remote="me/a", dirty=True)
    home.git(p, "stash")
    (p / "new.txt").write_text("x")
    assert repo(p).only_copy == ["1 untracked file", "1 stash"]


def test_reading_does_not_change_the_repository(home):
    p = home.repo("w/a", remote="me/a", dirty=True)
    before = tree_state(p / ".git")
    repo(p)
    tracked(p)
    is_ignored(p, p / "x")
    assert tree_state(p / ".git") == before


def test_worktree_and_its_main_repository_are_recognised(home):
    main = home.repo("w/a")
    wt = home.worktree(main, "w/a-wt")
    assert repo(wt).is_worktree and not repo(main).is_worktree
    assert repo(main).linked == (wt,)
    assert repo(main).first_commit == repo(wt).first_commit


def test_root_of_a_folder_inside(home):
    p = home.repo("w/a", files={"src/x.py": ""})
    assert repo_root(p / "src") == p and repo_root(home.root) is None


def test_not_a_repository(home):
    home.write_file("w/plain/x")
    assert repo(home.at("w/plain")) is None


def test_tracked_and_ignored_files(home):
    p = home.repo("w/a", files={"a b.md": "", "é.md": "", ".gitignore": "*.log\n"})
    home.write(p, "new.md", "x.log")
    assert tracked(p) == {p / "a b.md", p / "é.md", p / ".gitignore"}
    assert is_ignored(p, p / "x.log") and not is_ignored(p, p / "new.md")


def test_unborn_branch(home):
    p = home.at("w/empty")
    p.mkdir(parents=True)
    home.git(p, "init", "-q")
    assert repo(p).only_copy == ["no remote"] and repo(p).last_commit is None


def test_broken_repository_counts_as_an_only_copy(home):
    p = home.repo("w/a", remote="me/a")
    (p / ".git/HEAD").write_text("nonsense")
    assert repo(p).only_copy == ["git could not be read"]
    assert tracked(p) is None  # not an empty set, which would mean "nothing belongs to the repository"


def test_a_repository_cannot_run_a_program_through_its_settings(home):
    p = home.repo("w/a", remote="me/a")
    home.git(p, "config", "core.fsmonitor", f"touch {home.root}/pwned; false")
    repo(p)
    assert not home.at("pwned").exists()


def test_owned_sees_through_linked_folders(home):
    p = home.repo("w/a", files={".agents/skills/x/SKILL.md": "", "real.md": ""})
    (p / ".claude").mkdir()
    (p / ".claude/skills").symlink_to("../.agents/skills")
    home.write(p, ".agents/skills/new/SKILL.md", "other.md")
    owned = Owned(p)
    assert owned.lock(p / "real.md") == owned.lock(p / ".claude/skills/x") == owned.lock(p / ".agents") == "in git"
    assert owned.lock(p / ".claude/skills/new") is None and owned.lock(p / "other.md") is None


def test_files_inside_a_nested_repository_that_is_part_of_the_outer_one(home):
    inner = home.repo("w/a/lib")
    outer = home.repo("w/a")
    assert Owned(outer).lock(inner / "new.md") == "in git"


def test_is_worktree(home):
    p = home.repo("w/a")
    assert is_worktree(home.worktree(p, "w/a-wt")) and not is_worktree(p)


# work that git doesn't mention by itself


@pytest.fixture
def pushed(home):
    return home.repo("w/app", remote="me/app", files={"main.py": "x", ".gitignore": "/notes/\n*.db\nnode_modules/\n"})


def test_ignored_files_are_named_as_only_copies(home, pushed):
    home.write_file("w/app/notes/idea.md"), home.write_file("w/app/rows.db")
    assert repo(pushed).only_copy == ["git ignores notes, rows.db"]


def test_many_ignored_files_are_shortened(home, pushed):
    for n in range(5):
        home.write_file(f"w/app/{n}.db")
    assert repo(pushed).only_copy == ["git ignores 0.db, 1.db, 2.db and 2 more"]


@pytest.mark.parametrize(
    "path",
    [
        "node_modules/x/index.js", "notes/node_modules/x.js", "notes/.DS_Store", "notes/__pycache__/a.pyc",
        "notes/graphify-out/graph.json", "notes/.claude/settings.local.json",
    ],
)  # fmt: skip
def test_ignored_files_that_can_be_made_again_do_not_count(home, pushed, path):
    home.write_file(pushed / path)
    assert repo(pushed).only_copy == []


def test_ignored_folder_that_only_holds_another_repository_does_not_count(home, pushed):
    home.repo("w/app/notes/lib", remote="me/lib")
    assert repo(pushed).only_copy == []  # that one is judged by itself


def test_untracked_files_count_even_when_git_is_told_to_hide_them(home, pushed):
    home.git(pushed, "config", "status.showUntrackedFiles", "no")
    home.write_file("w/app/new.py")
    assert repo(pushed).only_copy == ["1 untracked file"]


@pytest.mark.parametrize("flag", ["--skip-worktree", "--assume-unchanged"])
def test_files_git_was_told_to_overlook_count(home, pushed, flag):
    home.git(pushed, "update-index", flag, "main.py")
    assert repo(pushed).only_copy == ["1 file whose changes git was told to overlook"]
    (pushed / "main.py").unlink()  # as in a sparse checkout
    assert "overlook" not in " ".join(repo(pushed).only_copy)


def test_commits_that_only_a_tag_holds_count(home, pushed):
    home.git(pushed, "checkout", "-q", "-b", "try")
    home.git(pushed, "commit", "-q", "--allow-empty", "-m", "idea")
    home.git(pushed, "tag", "idea")
    home.git(pushed, "checkout", "-q", "main")
    home.git(pushed, "branch", "-q", "-D", "try")
    assert repo(pushed).only_copy == ["1 commit that no branch here holds"]


def test_unpushed_commits_count_while_an_empty_branch_is_checked_out(home):
    p = home.repo("w/app", remote="me/app", pushed=False, files={})
    home.git(p, "checkout", "-q", "--orphan", "pages")
    assert repo(p).only_copy == ["1 commit not pushed"]


@pytest.mark.parametrize("url", ["/somewhere/app.git", "../app", "file:///somewhere/app.git", "~/app"])
def test_a_remote_on_this_computer_is_no_remote(home, pushed, url):
    home.git(pushed, "remote", "set-url", "origin", url)
    r = repo(pushed)
    assert r.remote is None and r.only_copy == ["no remote"] and r.identity == r.first_commit


def test_only_what_is_on_a_real_remote_is_pushed(home):
    p = home.repo("w/app", remote="me/app", pushed=False)
    home.git(p, "remote", "rename", "origin", "github")
    home.git(p, "remote", "add", "origin", "/backup/app.git")
    home.git(p, "update-ref", "refs/remotes/origin/main", "HEAD")
    r = repo(p)
    assert r.remote == "git@github.com:me/app.git" and r.only_copy == ["1 commit not pushed"]


def test_a_repository_without_commits(home):
    p = home.at("w/new")
    p.mkdir(parents=True)
    home.git(p, "init", "-q")
    assert repo(p).only_copy == ["no remote"]


def test_a_damaged_repository_inside_another_one_is_not_judged_by_the_outer_one(home):
    home.repo("w", remote="me/w", files={".gitignore": "*\n"})
    p = home.write_file("w/app/code.py").parent
    (p / ".git").mkdir()
    assert repo(p).only_copy == ["git could not be read"]


def test_a_file_renamed_only_in_case_still_belongs_to_the_repository(home):
    p = home.repo("w/app", files={"specs/Plan.md": "x"})
    home.git(p, "config", "core.ignorecase", "true")
    (p / "specs/Plan.md").rename(p / "specs/plan.md")
    assert Owned(p).lock(p / "specs/plan.md") == "in git" and Owned(p).lock(p / "Specs") == "in git"
    home.git(p, "config", "core.ignorecase", "false")
    assert Owned(p).lock(p / "specs/plan.md") is None


def test_a_name_written_with_other_unicode_still_belongs_to_the_repository(home):
    composed, apart = "na\u00efve.md", "nai\u0308ve.md"
    p = home.repo("w/app", files={composed: "x"})
    assert Owned(p).lock(p / apart) == "in git"


def test_an_ignored_repository_whose_data_is_elsewhere_and_gone(home, pushed):
    home.write_file(pushed / ".git/info/exclude", "part/\n")
    home.write_file(pushed / "part/work.py")
    home.link(str((pushed / "part/.git").relative_to(home.root)), home.at("gone"))
    assert repo(pushed).only_copy == ["git ignores part"]


def test_commits_fetched_from_a_repository_on_this_computer(home, pushed):
    other = home.repo("w/other", files={"b.py": "y"})
    home.git(pushed, "remote", "add", "near", str(other))
    home.git(pushed, "fetch", "-q", "near")
    assert repo(pushed).only_copy == ["1 commit that no branch here holds"]


def test_where_git_was_told_to_look_does_not_matter(home, pushed, monkeypatch):
    other = home.repo("w/other")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    assert repo(pushed).root == pushed and pushed / "main.py" in tracked(pushed)
