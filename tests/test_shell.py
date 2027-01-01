import pytest

from cc_attic.shell import entered, paths, programs, read_terminal
from tests.fakehome import DAY, NOW

HOME = "/Users/me"


@pytest.mark.parametrize(
    "command, found",
    [
        ("graphify query 'what is this'", {"graphify"}),
        ("cd ~/x && FOO=1 graphify update .", {"cd", "graphify"}),
        ("~/.local/bin/graphify hook", {"graphify"}),
        ("if command -v graphify >/dev/null 2>&1; then graphify update .; fi", {"command", "graphify", "fi"}),
        ("which graphify; command -v graphify", {"which", "command"}),
        ('OUT="$(graphify explain x)"; echo "$OUT"', {"graphify", "echo"}),
        ("OUT=$(graphify explain x)", {"graphify"}),
        ("ls | xargs graphify", {"ls", "graphify"}),
        ("echo review; cat graphify.md", {"echo", "cat"}),
        ("echo 'a; graphify b'", {"echo"}),
        ("# graphify runs later\nls", {"ls"}),
        ("cat > x <<'E'\ngraphify query\nE\nls", {"cat", "ls"}),
        ("cat <<EOF\ngraphify never ends", {"cat"}),
        ("curl https://example.com/health", {"curl"}),
        ("", set()),
    ],
)
def test_programs(command, found):
    assert programs(command) == found


@pytest.mark.parametrize(
    "command, found",
    [
        ("cat ~/work/a.md", {"/Users/me/work/a.md"}),
        ('cat "$HOME/my work/a b.md"', {"/Users/me/my work/a b.md"}),
        ("cd ~/my\\ work && ls", {"/Users/me/my work"}),
        ("bash -c '/Users/me/run.sh /Users/me/b.md'", {"/Users/me/run.sh", "/Users/me/b.md"}),
        ("cat docs/plan.md", {"/w/app/docs/plan.md"}),
        ("cd ~/other && cat docs/plan.md", {"/Users/me/other", "/Users/me/other/docs/plan.md"}),
        ("cd ~ && cat docs/plan.md", {"/Users/me/docs/plan.md"}),
        ("cd $HOME; cat a.md", {"/Users/me/a.md"}),
        ("uv run .claude/skills/x/run.py --all", {"/w/app/.claude/skills/x/run.py"}),
        ("cat ../shop/.claude/agents/a.md", {"/w/shop/.claude/agents/a.md"}),
        ("python -c \"open('/Users/me/x/y.md')\"", {"/Users/me/x/y.md"}),
        ("sed -n 1,9p /Users/me/x/../z.md > /dev/null", {"/Users/me/z.md"}),
        ("curl https://example.com/a/b.html", set()),
        ("ls /usr/bin /tmp/x", set()),
    ],
)
def test_paths(command, found):
    assert paths(command, HOME, "/w/app") == found


@pytest.mark.parametrize(
    "command, found",
    [
        ("cd ~/a && ls && cd b", {"/Users/me/a", "/Users/me/a/b"}),
        ("cd 'my work'; ls", {"/w/app/my work"}),
        ("ls ~/a", set()),
        ("cd ../other && ls", {"/w/other"}),
        ('S="$HOME/my tools" && "$S/run"', {"/Users/me/my tools"}),
        ("COLOR=red ls", set()),
    ],
)
def test_where_a_command_goes(command, found):
    assert entered(command, HOME, "/w/app") == found


def test_a_command_that_tries_to_be_slow_is_quick():
    for nasty in ("cat <<E\n" * 3000, '"' * 20001, "a=" * 20000, "$(" * 20000, "/a" * 30000):
        programs(nasty), paths(nasty, HOME, "/w")


def test_zsh_history(home):
    when = NOW - 3 * DAY
    stamp = int(when.timestamp())
    home.at(".zsh_history").write_bytes(
        b"graphify old-line-without-a-date\n"
        + f": {stamp}:0;cd ~/work/app\n: {stamp}:0;for x in 1; do\\\ngraphify $x\\\ndone\n: {stamp}:0;cd app\n".encode()
        + f": {stamp}:0;cat ~/work/caf".encode() + b"\xc3\x83\x89.md\n"
    )  # fmt: skip
    found = read_terminal(home.env)
    assert found.programs["graphify"].timestamp() == stamp
    assert {str(home.at("work/app")), str(home.at("work/café.md"))} <= found.files.keys()
    assert found.went.keys() == {"app"}
    assert found.since.timestamp() == stamp


def test_bash_history_counts_only_with_dates(home):
    stamp = int(NOW.timestamp())
    home.write_file(".bash_history", f"undated-program\n#{stamp}\ngraphify update\n")
    assert read_terminal(home.env).programs.keys() == {"graphify"}


def test_fish_history(home):
    stamp = int(NOW.timestamp())
    home.write_file(".local/share/fish/fish_history", f"- cmd: graphify update\n  when: {stamp}\n- cmd: undated\n")
    assert read_terminal(home.env).programs.keys() == {"graphify"}


def test_no_terminal_history(home):
    found = read_terminal(home.env)
    assert (found.programs, found.files, found.went, found.since) == ({}, {}, {}, None)


def test_a_step_up_is_followed():
    assert paths("cd .. && cat docs/x.md", HOME, "/Users/me/w/app") == {"/Users/me/w/docs/x.md"}
