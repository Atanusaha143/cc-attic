"""What became of one thing the user wanted gone."""

from __future__ import annotations

from dataclasses import dataclass

from cc_attic.model import Item
from cc_attic.trash import Entry


@dataclass
class Outcome:
    item: Item
    entry: Entry | None = None
    error: str | None = None
