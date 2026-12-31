import os
import threading

import pytest
from rich.cells import cell_len
from rich.console import Console
from rich.text import Text

from cc_attic.model import Item, Kind
from cc_attic.tui.look import PALETTES, ask_terminal_background, headline, pick_palette, read_background, spread
from tests.tui import opened


def _luminance(colour):
    parts = [int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in parts)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(a, b):
    low, high = sorted((_luminance(a), _luminance(b)))
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("name", PALETTES)
@pytest.mark.parametrize("text", ["fg", "dim", "accent", "good", "risk", "cool"])
@pytest.mark.parametrize("behind", ["bg", "panel", "lift"])
def test_all_text_is_easy_to_read(name, text, behind):
    palette = PALETTES[name]
    assert _contrast(getattr(palette, text), getattr(palette, behind)) >= 4.5


def test_text_on_the_picked_bar_is_easy_to_read():
    assert all(_contrast(p.bg, p.accent) >= 4.5 for p in PALETTES.values())


def test_pick_palette():
    assert pick_palette("auto", "#ffffff") == "paper"
    assert pick_palette("auto", "#1e1e1e") == pick_palette("auto", None) == "lamp"
    assert pick_palette("slate", "#ffffff") == "slate"


@pytest.mark.parametrize(
    "reply, colour",
    [
        (b"\x1b]11;rgb:ffff/ffff/ffff\x07\x1b[?62;c", "#ffffff"),
        (b"\x1b]11;rgb:1e/1f/20\x1b\\\x1b[?1;2c", "#1e1f20"),
        (b"\x1b[?62;c", None),
        (b"", None),
        (b"\x1b]11;rgb:zz/00/00\x07", None),
    ],
)
def test_read_background(reply, colour):
    assert read_background(reply) == colour


def test_the_terminal_is_asked_and_its_settings_are_put_back():
    import termios

    outer, inner = os.openpty()
    before = termios.tcgetattr(inner)

    def terminal():
        asked = b""
        while not asked.endswith(b"[c"):
            asked += os.read(outer, 100)
        os.write(outer, b"\x1b]11;rgb:fbfb/f7f7/efef\x07\x1b[?62;c")

    thread = threading.Thread(target=terminal, daemon=True)
    thread.start()
    assert ask_terminal_background(2, inner) == "#fbf7ef"
    after = termios.tcgetattr(inner)
    after[3] &= ~termios.PENDIN  # macOS sets this by itself
    assert after == before


def test_a_silent_terminal_is_not_waited_for_long():
    _, inner = os.openpty()
    assert ask_terminal_background(0.05, inner) is None


def _item(**kw):
    return Item("x", kw.pop("kind", Kind.PLUGIN), "x", **kw)


def test_headline():
    assert headline(_item(cost=8877, size=5)) == ("8,877 tokens", True)
    assert headline(_item(cost=1000, size=2_000_000)) == ("2 MB", False)
    assert headline(_item(size=635_000_000)) == ("635 MB", True)
    assert headline(_item()) == ("...", False)
    assert headline(_item(extra={"filled": True})) == ("", False)
    assert headline(_item(size=0, extra={"is_link": True})) == ("link", False)


@pytest.mark.parametrize("left", ["short", "x" * 200, "ひらがな" * 30, "🎉" * 60])
def test_spread_always_fills_the_width_exactly(left):
    line = spread(50, Text(left), Text("635 MB"))
    assert cell_len(line.plain) == 50 and line.plain.endswith("635 MB")


def test_spread_in_almost_no_room():
    assert cell_len(spread(4, Text("abcdef"), Text("635 MB")).plain) <= 4


async def test_no_colour_means_none_at_all(home, monkeypatch):
    monkeypatch.setenv("NO_COLOR", "1")
    home.skill("old", source="a/b")
    async with opened(home) as pilot:
        for strip in pilot.app.screen._compositor.render_strips():
            for segment in strip:
                for colour in (segment.style.color, segment.style.bgcolor) if segment.style else ():
                    assert colour is None or colour.is_default
        highlighted = [s for strip in pilot.app.screen._compositor.render_strips() for s in strip if "old" in s.text]
        assert any(s.style.reverse for s in highlighted)  # without colour the cursor still has to show


async def test_the_colours_follow_the_setting(home):
    from cc_attic.store import Store

    Store(home.env).set("colours", "slate")
    async with opened(home) as pilot:
        assert pilot.app.theme == "slate"


def test_spread_keeps_the_colour_of_the_text():
    line = spread(20, Text("dim text", "#a3988a"), Text("1 KB"))
    line.stylize_before("#ffffff")
    assert next(s for s in line.render(Console()) if "dim" in s.text).style.color.name == "#a3988a"
