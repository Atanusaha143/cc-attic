"""Every setting, what it means, and which values it accepts. Used by the command line and the app."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from difflib import get_close_matches
from pathlib import Path
from typing import Any

MOST = 3650  # ten years


@dataclass(frozen=True)
class Setting:
    key: str
    default: Any
    what: str
    least: int = 1
    most: int = MOST
    choices: tuple[str, ...] = ()

    @property
    def name(self) -> str:
        """As it's typed on the command line."""
        return self.key.replace("_", "-")

    def valid(self, value: Any) -> bool:
        if type(value) is not type(self.default):
            return False
        if isinstance(value, int):
            return self.least <= value <= self.most
        return value in self.choices if self.choices else all(isinstance(v, str) for v in value)

    def text(self, value: Any) -> str:
        if isinstance(value, list):
            return ", ".join(value) or "none"
        return "never" if self.key == "trash_days" and value == 0 else str(value)


SETTINGS = (
    Setting("project_days", 180, "suggest a project after this many days without use"),
    Setting("skill_days", 90, "suggest a skill, agent or command after this many days without use"),
    Setting("plugin_days", 30, "suggest a plugin after this many days without any recorded use"),
    Setting("plugin_tokens", 1000, "a plugin that adds more tokens than this to every session is costly", 0, 1_000_000),
    Setting("plugin_min_uses", 3, "suggest a costly plugin with fewer uses than this", 0, 1000),
    Setting("mcp_days", 30, "suggest an MCP server after this many days without any recorded use"),
    Setting("output_days", 90, "suggest a project's tool output after this many days without a change"),
    Setting("doc_days", 90, "suggest a spec, plan or document inside a project after this many days without use"),
    Setting("data_days", 30, "suggest Claude Code's stored data after this many days"),
    Setting("min_age_days", 30, "never suggest a skill, agent or command newer than this many days"),
    Setting("extra_places", [], "more folders to look for projects in, besides two levels below your home folder"),
    Setting(
        "terminal_history",
        "yes",
        "look in your terminal history for signs of use: yes or no. Nothing from it is stored",
        choices=("yes", "no"),
    ),
    Setting(
        "trash_days",
        30,
        "forget removed plugins and MCP servers after this many days. 0 means never",
        0,
    ),
    Setting(
        "colours", "auto", "colours of the app: auto, lamp, paper or slate", choices=("auto", "lamp", "paper", "slate")
    ),
)
DEFAULTS: dict[str, Any] = {s.key: s.default for s in SETTINGS}


def find(name: str) -> Setting:
    """Raises ValueError with a message for the user."""
    key = name.lower().replace("-", "_")
    for setting in SETTINGS:
        if setting.key == key:
            return setting
    close = get_close_matches(name, [s.name for s in SETTINGS], 1)
    raise ValueError(f"There is no setting called {name}." + (f" Did you mean {close[0]}?" if close else ""))


def parse(setting: Setting, words: Sequence[str], home: Path) -> Any:
    """The value the user typed. Raises ValueError with a message for them."""
    if list(words) == ["default"]:
        return setting.default
    if isinstance(setting.default, list):
        return [_place(word, home) for word in words]
    if len(words) != 1:
        raise ValueError(f"{setting.name} takes one value.")
    if setting.choices:
        if words[0] not in setting.choices:
            raise ValueError(f"{setting.name} must be one of: {', '.join(setting.choices)}.")
        return words[0]
    try:
        value = int(words[0])
    except ValueError:
        raise ValueError(f"{setting.name} must be a whole number.") from None
    if not setting.valid(value):
        raise ValueError(f"{setting.name} must be between {setting.least} and {setting.most}.")
    return value


def _place(word: str, home: Path) -> str:
    path = (home / word[2:] if word.startswith("~/") else Path(word)).resolve()
    if not path.is_dir():
        raise ValueError(f"{word} isn't a folder.")
    if home.resolve().is_relative_to(path):
        raise ValueError(f"{word} is too wide. Choose a folder that holds your projects.")
    return str(path)
