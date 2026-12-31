import json
import tomllib
from pathlib import Path

from cc_attic.cli import main


def out(capsys, home, *args):
    assert main(["--home", str(home.root), *args]) == 0
    return capsys.readouterr().out


def test_both_names_start_the_same_program():
    project = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())["project"]
    assert project["scripts"] == {"cc-attic": "cc_attic.cli:run", "cca": "cc_attic.cli:run"}


def test_short_report_options(full_home, capsys):
    long = json.loads(out(capsys, full_home, "report", "--json", "--suggested", "--type", "skill"))
    short = json.loads(out(capsys, full_home, "report", "--json", "-s", "-t", "skill"))
    assert short == long and long


def test_set_is_short_for_settings(home, capsys):
    assert out(capsys, home, "set") == out(capsys, home, "settings")
    assert "180 -> 90" in out(capsys, home, "set", "project-days", "90")


def test_settings_that_cannot_be_read_are_not_replaced(home, capsys):
    path = home.write_file(".cc-attic/settings.json", '{"trash_days": 365,}')
    assert main(["set", "project-days", "90"]) == 2
    assert "settings.json can't be read" in capsys.readouterr().err and path.read_text() == '{"trash_days": 365,}'
    main(["set"])
    assert "settings.json can't be read" in capsys.readouterr().err
