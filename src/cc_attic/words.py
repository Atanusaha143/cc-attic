"""Numbers and dates as people write them."""

from __future__ import annotations

from datetime import datetime, timedelta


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


def span(when: datetime | None, now: datetime) -> str:
    """How long ago, as short as possible."""
    if when is None:
        return ""
    days = int((now - when).total_seconds() // 86400)
    if days < 2:
        return "today" if days < 1 else "yesterday"
    if days < 14:
        return f"{days} days"
    return f"{days // 7} weeks" if days < 63 else f"{days // 30} months" if days < 730 else f"{days // 365} years"


def days_left(expires: datetime, now: datetime) -> int:
    """Whole days until then, counting the one that has begun. Zero or less once it's over."""
    return -((now - expires) // timedelta(days=1))
