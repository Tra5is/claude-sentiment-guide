"""Unit tests for the pure trends helpers (no DB, no Textual)."""
from __future__ import annotations

from datetime import date

from sentiment_browser.trends import (
    WINDOW_DAYS,
    assemble_rows,
    build_window,
)


def test_build_window_default_length() -> None:
    today = date(2026, 4, 7)
    w = build_window(today)
    assert len(w) == WINDOW_DAYS
    assert w[-1] == today
    assert w[0] == date(2026, 2, 22)  # 45 days inclusive ending today


def test_build_window_custom_n() -> None:
    today = date(2026, 4, 7)
    w = build_window(today, n=5)
    assert w == [
        date(2026, 4, 3),
        date(2026, 4, 4),
        date(2026, 4, 5),
        date(2026, 4, 6),
        date(2026, 4, 7),
    ]


def test_assemble_rows_pivots_and_pads() -> None:
    today = date(2026, 4, 7)
    raw = {
        "correction": {
            "2026-04-07": 9,
            "2026-04-05": 3,
            "2026-04-01": 1,
        },
        "apology": {
            "2026-04-07": 2,
        },
    }
    rows = assemble_rows(raw, today, n=10)
    assert len(rows) == 2
    # Sorted by peak descending: correction (9) before apology (2)
    assert rows[0].kind == "correction"
    assert rows[0].peak == 9
    assert len(rows[0].series) == 10
    assert rows[0].series[-1] == 9    # today
    assert rows[0].series[-3] == 3    # two days before today
    assert rows[0].series[-7] == 1    # six days before today
    assert rows[0].series[0] == 0     # nine days before today (no entry)
    assert rows[1].kind == "apology"
    assert rows[1].peak == 2


def test_assemble_rows_drops_days_outside_window() -> None:
    today = date(2026, 4, 7)
    raw = {"correction": {"2026-01-01": 99, "2026-04-07": 4}}
    rows = assemble_rows(raw, today, n=5)
    assert len(rows) == 1
    # The 99 from January is outside the 5-day window and is dropped.
    assert rows[0].peak == 4
    assert rows[0].series[-1] == 4
    assert max(rows[0].series) == 4


def test_assemble_rows_drops_all_zero_kinds() -> None:
    today = date(2026, 4, 7)
    raw = {"phantom": {"2026-01-01": 5}}  # entirely outside window
    rows = assemble_rows(raw, today, n=5)
    assert rows == []


def test_assemble_rows_sort_tiebreak_by_kind() -> None:
    today = date(2026, 4, 7)
    raw = {
        "zeta": {"2026-04-07": 5},
        "alpha": {"2026-04-07": 5},
        "mike": {"2026-04-07": 5},
    }
    rows = assemble_rows(raw, today, n=5)
    assert [r.kind for r in rows] == ["alpha", "mike", "zeta"]
