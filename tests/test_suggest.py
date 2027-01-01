from dataclasses import replace
from pathlib import Path

import pytest

from cc_attic.gitinfo import Repo
from cc_attic.model import Item, Kind, Sign, Use
from cc_attic.scan.projects import Missing
from cc_attic.store import DEFAULTS
from cc_attic.suggest import suggest
from tests.fakehome import DAY, NOW


def _ago(days):
    return None if days is None else NOW - days * DAY


def _item(kind, last=None, uses=None, age=400, **more):
    count = uses if uses is not None else 0 if last is None else 1
    return Item(f"{kind}:x", kind, "x", use=Use(count, _ago(last)) if count else None, added=_ago(age), **more)


def skill(**kw):
    return _item(Kind.SKILL, **kw)


def agent(**kw):
    return _item(Kind.AGENT, **kw)


def plugin(uses, tokens, age, hooks=False, last=5, state="on", leaves="chats"):
    """`leaves`: where its use is recorded. "chats" for agents and servers, "counter" for only skills, or ""."""
    extra = {"has_hooks": hooks, "has_mcp": False, "leaves": leaves}
    return _item(Kind.PLUGIN, uses=uses, last=last if uses else None, age=age, cost=tokens, state=state, extra=extra)


def mcp(uses, first_seen, last=None):
    return _item(Kind.MCP, uses=uses, last=last, extra={"first_seen": _ago(first_seen)})


def project(last, copies=0, **extra):
    base = {"copies": [Path("/c")] * copies, "runs": [], "repo": None, "inside": [], "output": []}
    return _item(Kind.PROJECT, last=last, extra=base | extra)


def doc(changed, opened=None, name="old.md"):
    last = min(d for d in (changed, opened) if d is not None)
    item = _item(
        Kind.DOC, last=last, age=changed, signs=[Sign("Changed", _ago(changed)), Sign("Opened", _ago(opened), NOW)]
    )
    return replace(item, name=name)


def job(days, pinned=False, reason=""):
    return _item(Kind.JOB, last=days, reason=reason, extra={"pinned": pinned})


def orphan(state):
    return _item(Kind.ORPHAN_CHATS, last=50, extra={"state": state})


@pytest.mark.parametrize(
    "item, since_days, expected",
    [
        (skill(last=None, age=40), 100, True),
        (skill(last=None, age=20), 100, False),
        (skill(last=None, age=None), 100, False),
        (skill(last=95, age=400), 100, True),
        (skill(last=80, age=400), 100, False),
        (skill(last=None, age=40), 33, True),  # skill use is recorded separately and goes back further
        (agent(last=None, age=400), 40, False),  # records too short for the 90 day rule
        (agent(last=None, age=400), 100, True),
        (agent(last=None, age=400), None, False),
        (plugin(uses=0, tokens=0, age=40), 33, True),
        (plugin(uses=0, tokens=None, age=40), 33, True),
        (plugin(uses=0, tokens=0, age=40), 20, False),
        (plugin(uses=0, tokens=0, age=20), 33, False),
        (plugin(uses=2, tokens=8877, age=40), 33, True),
        (plugin(uses=3, tokens=8877, age=40), 33, False),
        (plugin(uses=9, tokens=10, age=400, last=100), 200, True),
        (plugin(uses=2, tokens=900, age=40), 33, False),
        (plugin(uses=0, tokens=106, age=40, hooks=True), 33, True),  # it has more than its hook, and nobody uses it
        (plugin(uses=0, tokens=106, age=40, hooks=True), 20, False),
        (plugin(uses=0, tokens=106, age=40, hooks=True, leaves=""), 33, False),
        (plugin(uses=0, tokens=None, age=40, hooks=True, leaves=""), 33, False),
        (plugin(uses=0, tokens=2806, age=40, hooks=True, leaves=""), 33, True),
        (plugin(uses=0, tokens=106, age=40, leaves=""), 33, False),  # a language server, a theme: no record of use
        (plugin(uses=0, tokens=106, age=40, leaves="counter"), 3, True),  # the counter goes back further than chats
        (plugin(uses=0, tokens=106, age=40, leaves="counter"), None, True),
        (plugin(uses=0, tokens=106, age=20, leaves="counter"), 3, False),
        (plugin(uses=3, tokens=106, age=400, last=183, leaves="counter"), 3, True),
        (plugin(uses=3, tokens=106, age=400, last=80, leaves="counter"), 3, False),
        (plugin(uses=0, tokens=2806, age=40, hooks=True), 33, True),
        (plugin(uses=0, tokens=2806, age=40, state="off"), 33, False),
        (mcp(uses=0, first_seen=40), 33, True),
        (mcp(uses=0, first_seen=5), 33, False),
        (mcp(uses=0, first_seen=40), 20, False),
        (mcp(uses=4, first_seen=40, last=10), 33, False),
        (mcp(uses=4, first_seen=400, last=100), 200, True),
        (project(last=200), 33, True),
        (project(last=170, copies=1), 33, False),
        (project(last=200, runs=["an MCP server runs from here"]), 33, False),
        (project(last=200, holds_projects=True), 33, False),
        (project(last=200, inside=[Path("/x/sub")]), 33, True),
        (project(last=5, output=[(Path("/x/graphify-out"), _ago(100))]), 33, True),
        (project(last=5, output=[(Path("/x/graphify-out"), _ago(80))]), 33, False),
        (job(days=31), 33, True),
        (job(days=29), 33, False),
        (job(days=31, pinned=True), 33, False),
        (orphan(Missing.GONE), 33, True),
        (orphan(Missing.MOVED), 33, False),
        (orphan(Missing.CANT_TELL), 33, False),
        (project(last=5, unused=[_item(Kind.DOC)]), 33, True),
        (doc(changed=90), 33, True),
        (doc(changed=89), 33, False),
        (doc(changed=400, opened=80), 33, False),
        (doc(changed=400, opened=95), 33, True),
        (doc(changed=400, name="README.md"), 33, False),
        (_item(Kind.OUTPUT, age=90), 33, True),
        (_item(Kind.OUTPUT, age=89), 33, False),
        (_item(Kind.VERSION), 33, True),
        (_item(Kind.CACHE), 33, True),
        (_item(Kind.MARKETPLACE), 33, True),
        (_item(Kind.MEMORY), 33, False),
    ],
)
def test_rules(item, since_days, expected):
    suggested, reason = suggest(item, _ago(since_days), DEFAULTS, NOW)
    assert suggested is expected
    assert reason or not suggested  # a suggestion always says why


def reason(item, since=33):
    return suggest(item, _ago(since), DEFAULTS, NOW)[1]


def test_wording():
    assert reason(plugin(uses=0, tokens=106, age=40, hooks=True, leaves="")) == "can't tell, runs by itself"
    assert reason(plugin(uses=0, tokens=106, age=40, leaves="")) == "can't tell, it leaves no record of use"
    assert reason(plugin(uses=0, tokens=106, age=40, leaves="counter"), 3) == (
        "no use recorded, 106 tokens in every session"
    )
    assert reason(plugin(uses=3, tokens=106, age=400, last=183, hooks=True, leaves="counter"), 3) == (
        "last used 183 days ago, 106 tokens in every session. Its hook also runs by itself"
    )
    assert reason(agent(last=None, age=400), 40) == "no use in the last 40 days of records"
    assert reason(skill(last=None)) == "no use recorded"
    assert reason(skill(last=95)) == "last used 95 days ago"
    assert reason(plugin(uses=2, tokens=8877, age=40)) == "2 uses in 33 days, 8,877 tokens in every session"
    assert reason(plugin(uses=1, tokens=8877, age=40), 20) == (
        "1 use in the last 20 days of records, 8,877 tokens in every session"
    )
    assert reason(plugin(uses=0, tokens=2806, age=40, hooks=True)) == (
        "no use in 33 days, 2,806 tokens in every session. Its hook also runs by itself"
    )
    assert reason(doc(changed=120)) == "not changed for 120 days, and not opened by Claude in the 33 days on record"
    assert reason(doc(changed=120, opened=100)) == "not changed or opened for 100 days"
    both = project(last=5, unused=[_item(Kind.OUTPUT, age=100), _item(Kind.DOC), _item(Kind.DOC)])
    assert reason(both) == (
        "has tool output that hasn't changed for 100 days and 2 documents not used for 90 days or more"
    )
    assert reason(orphan(Missing.CANT_TELL)) == "can't tell what happened to this project"
    assert reason(job(days=60, reason="waiting for you since Nov 1")) == "waiting for you since Nov 1"
    assert reason(project(last=200, runs=["an MCP server runs from here"])) == (
        "not used for 200 days, but an MCP server runs from here"
    )


@pytest.mark.parametrize(
    "change", [{"kept": True}, {"lock": "in git"}, {"extra": {"unread": True}}], ids=["kept", "locked", "unread"]
)
def test_kept_locked_and_unread_items_are_never_suggested(change):
    item = skill(last=None, age=400)
    assert suggest(item, _ago(100), DEFAULTS, NOW)[0]
    assert not suggest(replace(item, **change), _ago(100), DEFAULTS, NOW)[0]


def test_every_period_is_a_setting():
    assert not suggest(skill(last=95), _ago(200), DEFAULTS | {"skill_days": 120}, NOW)[0]
    assert suggest(project(last=100), _ago(200), DEFAULTS | {"project_days": 90}, NOW)[0]


def test_old_output_in_a_worktree_is_still_suggested():
    side = project(400, output=[(Path("/w/out"), _ago(200))], repo=Repo(Path("/w"), is_worktree=True))
    side.lock = "this is a git worktree"
    assert suggest(side, _ago(400), DEFAULTS, NOW) == (True, "has tool output that hasn't changed for 200 days")
