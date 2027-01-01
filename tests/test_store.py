import json
import os
import stat
from datetime import timedelta

import pytest

from cc_attic.files import Unreadable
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
    s.saw_use("mcp:user:-:x", NOW)  # what is remembered outlives the chats it came from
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
    s.first_seen("a", NOW)
    s.save_seen()
    (home.env.attic_dir / "seen.json").write_text("{")
    assert Store(home.env).first_seen("a", NOW + DAY) == NOW + DAY
    assert (home.env.attic_dir / "seen.json.broken").exists()


@pytest.mark.parametrize("text", ["{half", "[]", '{"a": 1}'])
def test_marks_that_cannot_be_read_are_left_alone(home, text):
    Store(home.env).keep("a", True)
    file = home.write_file(".cc-attic/marks.json", text)
    s = Store(home.env)
    assert s.marks_unreadable
    with pytest.raises(Unreadable):
        s.keep("b", True)
    assert file.read_text() == text
    file.unlink()
    s.keep("b", True)
    assert not s.marks_unreadable and Store(home.env).mark_for("b") == (True, "")


def test_two_windows_keep_each_others_marks(home):
    one, two = Store(home.env), Store(home.env)
    two.keep("a", True)
    one.keep("b", True)
    assert Store(home.env).mark_for("a")[0] and Store(home.env).mark_for("b")[0]


def test_a_log_that_cannot_be_written_stops_nothing(home):
    (home.env.attic_dir / "log.jsonl").mkdir(parents=True)
    Store(home.env).log("move", id="x")


# settings that another window or a person changed


def test_saving_one_setting_keeps_what_another_window_saved(home):
    app = Store(home.env)
    Store(home.env).set("trash_days", 365)
    app.set("colours", "slate")
    assert app.settings["trash_days"] == 365
    assert json.loads((home.env.attic_dir / "settings.json").read_text()) == {"trash_days": 365, "colours": "slate"}


def test_settings_that_cannot_be_read_are_left_alone(home):
    path = home.write_file(".cc-attic/settings.json", '{"trash_days": 365,}')
    s = Store(home.env)
    assert s.period_unknown and s.settings["trash_days"] == 30
    with pytest.raises(Unreadable):
        s.set("colours", "slate")
    assert path.read_text() == '{"trash_days": 365,}' and os.listdir(path.parent) == ["settings.json"]


def test_a_period_that_makes_no_sense_is_kept_until_it_is_changed(home):
    path = home.write_file(".cc-attic/settings.json", '{"trash_days": "never"}')
    s = Store(home.env)
    s.set("colours", "slate")
    assert s.period_unknown and json.loads(path.read_text()) == {"trash_days": "never", "colours": "slate"}
    s.set("trash_days", 0)
    assert not s.period_unknown and json.loads(path.read_text()) == {"trash_days": 0, "colours": "slate"}
