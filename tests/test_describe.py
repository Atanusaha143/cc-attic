import json

import pytest

from cc_attic.describe import describe_project, readme_sentence
from cc_attic.usage import Session
from tests.fakehome import DAY, NOW


def chat(prompt, when=NOW):
    return Session("s", None, prompt=prompt, first=when)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("# App\n[![b](x)](y)\n<p align=center>\n\nA **small** tool. More.", "A small tool."),
        ("App\n===\n\n> Reads [the docs](http://x) and\n> answers.\n", "Reads the docs and answers."),
        ("<!-- hidden\ntext here -->\n# T\n```\ncode is here now\n```\nReal words are here", "Real words are here"),
        ("# Only a title\n", ""),
        ('<img\n  src="x"\n  alt="y"\n/>\n\nAn open tool for APIs.', "An open tool for APIs."),
        ("# T\n- Install it first of all\n- Then run it\n", "Install it first of all"),
        ("# T\n\nThis project was bootstrapped with [Create React App](x).\n", ""),
        ("---\ntitle: x\n---\n# T\n\n- Works offline and fast\n", "Works offline and fast"),
    ],
)
def test_readme_sentence(text, expected):
    assert readme_sentence(text) == expected


def test_description_order(home):
    p = home.repo("w/a", files={"main.py": "", "app.py": ""})
    assert describe_project(p, [chat("later", NOW), chat("make a bot", NOW - DAY)]) == ("make a bot", True)
    assert describe_project(p, []) == ("app.py, main.py. Press n to add a note", False)
    (p / "package.json").write_text(json.dumps({"description": "A web app"}))
    assert describe_project(p, [chat("make a bot")]) == ("A web app", False)
    (p / "Readme.md").write_text("# T\n\nThe real thing is this.")
    assert describe_project(p, []) == ("The real thing is this.", False)


def test_pyproject_and_broken_files(home):
    p = home.repo("w/a", files={"package.json": "{", "pyproject.toml": '[project]\ndescription = "Tool"\n'})
    assert describe_project(p, []) == ("Tool", False)


def test_terminal_codes_in_a_readme_are_removed(home):
    p = home.repo("w/a", files={"README.md": "This \x1b[2Jclears the screen now."})
    assert describe_project(p, []) == ("This clears the screen now.", False)


def test_empty_folder(home):
    home.at("w/a").mkdir(parents=True)
    assert describe_project(home.at("w/a"), []) == ("An empty folder", False)


def test_a_file_mention_is_not_a_description(home):
    home.at("w/a").mkdir(parents=True)
    assert describe_project(home.at("w/a"), [chat("@/Users/me/plan.md build it")]) == ("build it", True)
    assert describe_project(home.at("w/a"), [chat("@/Users/me/plan.md")]) == ("An empty folder", False)
