"""Pure aggregation helpers for the Trends view.

Pivots the DB query result into one ``TrendRow`` per signal kind, padded
to a fixed-length window. Knows nothing about Textual or SQLite — the
plot rendering is done in :mod:`sentiment_browser.screens` using
``textual-plotext``.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

WINDOW_DAYS = 45


@dataclass(frozen=True)
class TrendRow:
    kind: str
    series: list[int]   # length WINDOW_DAYS, oldest → newest
    peak: int           # max(series)


def build_window(today: date, n: int = WINDOW_DAYS) -> list[date]:
    """Inclusive ``n``-day window ending on ``today``, oldest first."""
    start = today - timedelta(days=n - 1)
    return [start + timedelta(days=i) for i in range(n)]


def assemble_rows(
    raw: dict[str, dict[str, int]],
    today: date,
    *,
    n: int = WINDOW_DAYS,
) -> list[TrendRow]:
    """Pivot ``{kind: {YYYY-MM-DD: peak}}`` into one :class:`TrendRow` per kind.

    - Series length is exactly ``n``, padded with zeros for days with no
      occurrences (or days outside the input).
    - Days outside the window are silently dropped.
    - Kinds with all-zero series after pivoting are dropped — they shouldn't
      occur from a real DB query but the filter keeps the view clean.
    - Result is sorted by ``peak`` descending, then by ``kind`` ascending,
      so the most-active signals appear at the top.
    """
    window = build_window(today, n)
    day_index = {d.isoformat(): i for i, d in enumerate(window)}
    out: list[TrendRow] = []
    for kind, by_day in raw.items():
        series = [0] * n
        for day_str, peak in by_day.items():
            idx = day_index.get(day_str)
            if idx is None:
                continue  # outside the window
            series[idx] = int(peak)
        peak_val = max(series) if series else 0
        if peak_val == 0:
            continue
        out.append(TrendRow(kind=kind, series=series, peak=peak_val))
    out.sort(key=lambda r: (-r.peak, r.kind))
    return out
