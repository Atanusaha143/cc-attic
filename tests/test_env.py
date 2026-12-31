from pathlib import Path

from cc_attic.cli import main
from cc_attic.env import Env


def test_default_locations(tmp_path):
    env = Env.detect(home=tmp_path, environ={"PATH": ""})
    assert env.claude_dir == tmp_path / ".claude"
    assert env.claude_json == tmp_path / ".claude.json"
    assert env.attic_dir == tmp_path / ".cc-attic"
    assert env.claude_cmd is None


def test_config_dir_moves_claude_json_inside(tmp_path):
    env = Env.detect(environ={"HOME": str(tmp_path), "PATH": "", "CLAUDE_CONFIG_DIR": str(tmp_path / "cfg")})
    assert env.claude_dir == tmp_path / "cfg"
    assert env.claude_json == tmp_path / "cfg" / ".claude.json"


def test_explicit_home_ignores_config_dir_and_real_managed_folder(tmp_path):
    env = Env.detect(home=tmp_path, environ={"PATH": "", "CLAUDE_CONFIG_DIR": "/elsewhere"})
    assert env.claude_dir == tmp_path / ".claude"
    assert env.managed_dir.is_relative_to(tmp_path)


def test_tests_never_see_the_real_home(real_home, home):
    assert Path.home() != real_home
    assert not Path(home.env.claude_cmd).is_relative_to(real_home / ".local")


def test_version(capsys):
    assert main(["--version"]) == 0
    assert capsys.readouterr().out.startswith("cc-attic ")
