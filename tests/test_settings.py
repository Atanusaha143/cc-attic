import json

import pytest

from cc_attic.cli import main
from cc_attic.settings import DEFAULTS, SETTINGS
from cc_attic.store import Store
from tests.fakehome import DAY


@pytest.fixture
def run(home, capsys):
    def go(*args):
        code = main(["--home", str(home.root), "settings", *args])
        out = capsys.readouterr()
        return code, out.out + out.err

    return go


def saved(home):
    return json.loads((home.env.attic_dir / "settings.json").read_text())


def test_every_setting_is_listed_with_its_meaning(run):
    code, out = run()
    assert code == 0
    for setting in SETTINGS:
        line = next(x for x in out.splitlines() if x.split()[:1] == [setting.name])
        assert setting.what in line
    assert "cc-attic settings project-days 90" in out  # shows how to change one


def test_looking_creates_nothing(home, run):
    run()
    assert not home.env.attic_dir.exists()


def test_changing_and_going_back(home, run):
    code, out = run("project-days", "90")
    assert code == 0 and "180" in out and "90" in out
    assert Store(home.env).settings["project_days"] == 90 and saved(home) == {"project_days": 90}
    assert "default 180" in run()[1]
    assert run("project_days", "default")[0] == 0  # the name in the file works too
    assert Store(home.env).settings == DEFAULTS


@pytest.mark.parametrize(
    "args, says",
    [
        (("project-days", "soon"), "whole number"),
        (("project-days", "-1"), "between 1 and 3650"),
        (("project-days", "0"), "between 1 and 3650"),
        (("project-days", "99999999999999"), "between 1 and 3650"),
        (("project-days", "1", "2"), "one value"),
        (("colours", "pink"), "auto, lamp, paper, slate"),
        (("projct-days", "9"), "Did you mean project-days?"),
        (("extra-places", "/not/there"), "isn't a folder"),
    ],
)
def test_wrong_values_are_refused_and_nothing_is_saved(home, run, args, says):
    code, out = run(*args)
    assert code == 2 and says in out and not home.env.attic_dir.exists()


def test_zero_trash_days_means_never(run):
    assert run("trash-days", "0")[0] == 0
    assert "never" in next(line for line in run()[1].splitlines() if line.split()[:1] == ["trash-days"])


def test_one_setting_can_be_looked_up(run):
    code, out = run("skill-days")
    assert code == 0 and "90" in out and "project-days" not in out


def test_extra_places(home, run):
    app = home.repo("deep/er/still/app")
    home.write(app, "CLAUDE.md")
    place = home.at("deep/er/still")
    assert run("extra-places", str(place))[0] == 0 and saved(home) == {"extra_places": [str(place)]}
    assert run("extra-places", str(home.root))[0] == 2  # far too wide
    assert run("extra-places", "default")[0] == 0 and Store(home.env).settings["extra_places"] == []


def test_a_changed_period_changes_the_report(home, run, capsys):
    from datetime import UTC, datetime

    from tests.fakehome import set_mtime

    then = datetime.now(UTC) - 120 * DAY
    app = home.repo("w/a", files={"x": ""}, date=then)
    home.session(app, when=then)
    set_mtime(app / "x", then)
    for path in (app / ".git").rglob("*"):
        set_mtime(path, then)

    def suggested():
        assert main(["--home", str(home.root), "report", "--json", "--suggested", "--type", "project"]) == 0
        return json.loads(capsys.readouterr().out)

    assert suggested() == []
    run("project-days", "90")
    assert [r["name"] for r in suggested()] == ["a"]


def test_impossible_values_in_the_file_are_ignored(home):
    home.write_file(home.env.attic_dir / "settings.json", '{"project_days": -5, "data_days": 1e99, "colours": "pink"}')
    assert Store(home.env).settings == DEFAULTS
