import json

from cc_attic.model import Item, Kind
from cc_attic.preview import preview
from cc_attic.usage import scan_usage
from tests.fakehome import SECRET


def doc(path, kind=Kind.DOC, **kw):
    return Item(f"doc:{path}", kind, path.name, path=path, **kw)


def test_a_document_shows_its_first_200_lines_and_no_terminal_codes(home):
    path = home.write_file("w/x.md", "\x1b[31mred\x1b[0m\n" + "\n".join(f"line {n}" for n in range(500)))
    text = preview(doc(path))
    assert text.startswith("red\n") and "\x1b" not in text and "line 198" in text and "line 199" not in text
    assert "more lines" in text


def test_a_chat_shows_the_first_request_and_the_last_messages(home):
    path = home.session("/w/a", prompt="build me a shop")
    with path.open("a") as file:
        for n in range(30):
            role = "assistant" if n % 2 else "user"
            content = [
                {"type": "text", "text": f"message {n}\x1b[2J"},
                {"type": "tool_use", "name": "Bash", "input": {}},
            ]
            file.write(json.dumps({"type": role, "message": {"role": role, "content": content}}) + "\n")
        file.write(
            json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content": "zzz"}]}}) + "\n"
        )
        file.write("{broken\n")
    session = scan_usage(home.env).sessions[0]
    text = preview(Item("chat:x", Kind.CHAT, "x", path=path, extra={"session": session}))
    assert "build me a shop" in text and "message 29" in text and "message 10" in text and "message 9" not in text
    assert "zzz" not in text and "\x1b" not in text and "You:" in text and "Claude:" in text


def test_a_folder_shows_what_is_in_it(home):
    home.write_file("w/graphify-out/graph.json", "{}")
    assert "graph.json" in preview(doc(home.root / "w/graphify-out", Kind.OUTPUT))


def test_a_skill_shows_its_text(home):
    home.write_file("w/s/SKILL.md", "how to do it")
    assert "how to do it" in preview(doc(home.root / "w/s", Kind.SKILL))


def test_settings_are_never_shown(home):
    for name in ("settings.local.json", ".mcp.json"):
        path = home.write_file(f"w/{name}", SECRET)
        assert SECRET not in preview(doc(path, Kind.SETUP)) and "password" in preview(doc(path, Kind.SETUP))
    folder = home.write_file("w/hooks/run.sh", SECRET).parent
    assert SECRET not in preview(doc(folder, Kind.SETUP))


def test_something_that_is_gone(home):
    assert "can't be read" in preview(doc(home.root / "nope.md"))
