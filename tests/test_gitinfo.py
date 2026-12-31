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
