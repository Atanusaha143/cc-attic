import json
import stat
from datetime import timedelta

from cc_attic.store import DEFAULTS, Store
from tests.fakehome import DAY, NOW


def test_store_is_private_and_survives_restart(home):
    s = Store(home.env)
    s.keep("project:/a", True, identity="me/repo")
    s.note("project:/a", "demo")
    s.log("move", item="x")
    assert stat.S_IMODE(home.env.attic_dir.stat().st_mode) == 0o700
    assert all(stat.S_IMODE(f.stat().st_mode) == 0o600 for f in home.env.attic_dir.glob("*.json*"))
    assert Store(home.env).mark_for("project:/a") == (True, "demo")


def test_reading_creates_nothing(home):
    s = Store(home.env)
    assert s.settings == DEFAULTS and s.mark_for("x") == (False, "")
    assert not home.env.attic_dir.exists()


def test_mark_follows_a_moved_project(home):
    Store(home.env).keep("project:/old", True, identity="me/repo")
    assert Store(home.env).mark_for("project:/new", identity="me/repo")[0] is True
    assert Store(home.env).mark_for("project:/new", identity="me/other")[0] is False


def test_unkeep_works_for_a_moved_project_too(home):
    s = Store(home.env)
    s.keep("project:/old", True, identity="me/repo")
    s.keep("project:/new", False, identity="me/repo")
    assert Store(home.env).mark_for("project:/new", identity="me/repo")[0] is False


def test_last_use_never_goes_backwards(home):
    s = Store(home.env)
    s.saw_use("mcp:user:-:x", NOW)
    assert s.saw_use("mcp:user:-:x", NOW - timedelta(days=9)) == NOW
    s.save_seen()
    assert Store(home.env).saw_use("mcp:user:-:x", None) == NOW


def test_first_seen_is_remembered(home):
    s = Store(home.env)
    s.first_seen("a", NOW - 5 * DAY)
    s.save_seen()
    assert Store(home.env).first_seen("a", NOW) == NOW - 5 * DAY


def test_settings_keep_unknown_keys_out_and_defaults_in(home):
    s = Store(home.env)
    s.set("trash_days", 10)
    path = home.env.attic_dir / "settings.json"
    path.write_text(json.dumps({"trash_days": 10, "nonsense": 1}))
    again = Store(home.env).settings
    assert again["trash_days"] == 10 and again["plugin_days"] == 30 and "nonsense" not in again


def test_broken_file_is_set_aside(home):
    s = Store(home.env)
    s.note("a", "x")
    (home.env.attic_dir / "marks.json").write_text("{")
    assert Store(home.env).mark_for("a") == (False, "")
    assert (home.env.attic_dir / "marks.json.broken").exists()
