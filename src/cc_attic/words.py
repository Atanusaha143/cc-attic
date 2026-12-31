"""Numbers and dates as people write them."""

from __future__ import annotations

from datetime import datetime


def size_text(size: int | None) -> str:
    if size is None:
        return ""
    if size < 999_500:
        return f"{max(size + 999, 0) // 1000} KB" if size < 1000 else f"{size / 1000:.0f} KB"
    if size < 999_500_000:
        return f"{size / 1_000_000:.0f} MB"
    return f"{size / 1_000_000_000:.1f} GB"


def day(when: datetime, now: datetime) -> str:
    text = f"{when:%b} {when.day}"
    return text if when.year == now.year else f"{text}, {when.year}"


def ago(when: datetime | None, now: datetime) -> str:
    if when is None:
        return ""
    days = int((now - when).total_seconds() // 86400)
    return "today" if days < 1 else "yesterday" if days == 1 else f"{days} days ago"
