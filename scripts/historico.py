"""
What can no longer be rebuilt.

musicalme's raw data (Spotify history, Apple «Play Activity», scraped reviews, enrichment caches)
was lost on 22 October 2026. All that is left of those years are the processed JSONs in
app/public/data, which are in git. Up to FROZEN_UNTIL those JSONs win and are never rewritten;
from the next month on, each new Apple export wins (it carries the whole Apple Music history).
"""

FROZEN_UNTIL = "2024-03"  # last month with Spotify plays in the base


def month_shift(month: str, delta: int) -> str:
    year, mon = map(int, month.split("-"))
    idx = year * 12 + mon - 1 + delta
    return f"{idx // 12}-{idx % 12 + 1:02d}"


def export_start(first_month: str) -> str:
    """First month an Apple export starting at first_month may replace: never a frozen one."""
    return max(first_month, month_shift(FROZEN_UNTIL, 1))
