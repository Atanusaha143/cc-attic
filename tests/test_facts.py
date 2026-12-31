from pathlib import Path

import pytest

from cc_attic.facts import if_removed, only_copy, sentence, tokens_text, type_name, why_locked
from cc_attic.model import Item, Kind, Scope


def item(kind=Kind.PLUGIN, **kw):
    return Item("x", kind, "x", **kw)


@pytest.mark.parametrize(
    "text, said",
    [("it works", "It works."), ("New steps:", "New steps."), ("Really?", "Really?"), ("cut of…", "Cut of…"), ("", "")],
)
def test_sentence(text, said):
    assert sentence(text) == said


def test_type_name_of_a_plugin_in_several_places():
    installs = [item(scope=Scope.LOCAL), item(scope=Scope.LOCAL)]
    assert type_name(item(scope=Scope.LOCAL, children=installs)) == "Plugin, installed in 2 places"
    assert type_name(item(scope=Scope.LOCAL, children=installs[:1])) == "Plugin, only for you, in one project"


def test_tokens_are_only_called_every_session_when_that_is_true():
    everywhere, somewhere = item(scope=Scope.USER, cost=1000), item(scope=Scope.LOCAL, cost=2000)
    assert tokens_text([everywhere]) == "1,000 tokens in every session"
    assert tokens_text([everywhere, somewhere]) == "up to 3,000 tokens in a session"
    assert tokens_text([item(scope=Scope.USER, cost=500, state="off"), item()]) == ""


def test_only_copy_says_why():
    assert only_copy(item(Kind.PROJECT, extra={"repo": None})) == ["it isn't in git"]
    assert only_copy(item(Kind.SKILL, extra={"only_copy": True, "edited": True})) == [
        "you edited it after it was installed"
    ]
    assert only_copy(item(Kind.SKILL, extra={"only_copy": False})) == []


def test_locked_items_say_how_to_do_it_yourself():
    locked = item(lock="shared through the repository", extra={"command": "cd /w && claude plugin uninstall x"})
    assert why_locked(locked).endswith("To do it yourself: cd /w && claude plugin uninstall x")
    assert why_locked(item(lock="something new")) == "Something new." and why_locked(item()) == ""


def test_what_removing_means():
    assert "for 7 days" in " ".join(if_removed(item(Kind.CACHE), 7))
    assert "at any time" in " ".join(if_removed(item(Kind.CACHE), 0))
    project = item(Kind.PROJECT, path=Path("/w"), extra={"sessions": [1, 2]})
    assert "your code and its 2 chats" in if_removed(project, 30)[0]
    assert "nothing to restore" in if_removed(item(extra={"missing_folders": True}), 30)[0]


def test_a_worktree_is_explained():
    said = why_locked(item(lock="this is a git worktree", extra={"command": "git -C ~/a worktree remove ~/b"}))
    assert "second working folder of another repository" in said and "cc-attic only reads git" in said
    assert "also deletes files that git ignores, such as .env" in said
    assert said.endswith("To do it yourself: git -C ~/a worktree remove ~/b")
    assert "Remove those first" in why_locked(item(lock="other git worktrees depend on it"))
