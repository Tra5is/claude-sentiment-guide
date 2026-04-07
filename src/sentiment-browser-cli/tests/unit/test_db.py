"""Tests for the SQLite cache layer."""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from sentiment_browser.db import ScoreCache, parse_signal
from tests.conftest import fixture_jsonl

# ---- structural parser tests (no hardcoded signal kinds) ------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("apology:+5", ("apology", None, 5)),
        ("correction(didn't work):+12", ("correction", "didn't work", 12)),
        ("frustration-caps:+6", ("frustration-caps", None, 6)),
        ("retry_language:+8", ("retry_language", None, 8)),
        ("urgency(URGENT):+4", ("urgency", "URGENT", 4)),
        ("apology-fix:+18", ("apology-fix", None, 18)),
        ("kind(detail with spaces):+100", ("kind", "detail with spaces", 100)),
    ],
)
def test_parse_signal_structural(raw: str, expected) -> None:
    assert parse_signal(raw) == expected


def test_parse_signal_rejects_garbage() -> None:
    assert parse_signal("not a signal") is None
    assert parse_signal("missing-plus:5") is None
    assert parse_signal("") is None


# ---- cache freshness ------------------------------------------------------


def test_get_or_compute_caches(cache: ScoreCache) -> None:
    fp = fixture_jsonl("elevated")
    calls = {"n": 0}

    def spy(path: Path) -> dict:
        calls["n"] += 1
        from sentiment_browser import scoring
        return scoring.score(path)

    cache._scorer = spy
    a = cache.get_or_compute(fp)
    b = cache.get_or_compute(fp)
    assert calls["n"] == 1
    assert a.state == b.state == "ELEVATED"
    assert a.signals == b.signals


def test_cache_invalidates_on_mtime_change(cache: ScoreCache, tmp_path: Path) -> None:
    fp = tmp_path / "conv.jsonl"
    fp.write_text('{"message":{"role":"user","content":"hello"}}\n')

    calls = {"n": 0}

    def spy(path: Path) -> dict:
        calls["n"] += 1
        from sentiment_browser import scoring
        return scoring.score(path)

    cache._scorer = spy
    cache.get_or_compute(fp)
    assert calls["n"] == 1

    # Bump mtime by writing new content with a future timestamp.
    time.sleep(0.01)
    fp.write_text(
        '{"message":{"role":"user","content":"hello"}}\n'
        '{"message":{"role":"assistant","content":"hi back"}}\n'
    )
    new_mtime = time.time() + 5
    os.utime(fp, (new_mtime, new_mtime))

    cache.get_or_compute(fp)
    assert calls["n"] == 2


def test_schema_creation_idempotent(tmp_db_path: Path) -> None:
    a = ScoreCache(tmp_db_path)
    a.close()
    b = ScoreCache(tmp_db_path)
    b.close()  # would raise if CREATE TABLE wasn't IF NOT EXISTS


# ---- round-trip: every sa.py signal must parse and round-trip --------------


def test_put_round_trip_all_fixtures(cache: ScoreCache) -> None:
    """Run sa.analyze on every fixture, store via put(), and assert that
    every signal string emitted by sa.py was parsed and persisted.

    This test is signal-name-agnostic: it counts strings in the input vs
    rows in the DB, so adding new signal *kinds* to sa.py is transparent.
    Only a *format* change in sa.py would break it — which is exactly what
    we want to be alerted to.
    """
    from sentiment_browser import scoring

    for tag in ("calm", "elevated", "reset"):
        fp = fixture_jsonl(tag)
        result = scoring.score(fp)
        cache.invalidate(fp)
        cache.put(fp, result)

        expected_count = 0
        for d in (result.get("sigs") or {}).values():
            expected_count += len(d.get("sigs", []))
        for d in (result.get("comp_sigs") or {}).values():
            expected_count += len(d.get("sigs", []))

        rows = cache._conn.execute(
            "SELECT COUNT(*) FROM signal_event WHERE path = ?", (str(fp),)
        ).fetchone()[0]
        assert rows == expected_count, (
            f"{tag}: expected {expected_count} signal_event rows, got {rows} "
            f"— sa.py likely emitted a string the parser couldn't handle"
        )


def test_bucket_counts_aggregates(cache: ScoreCache) -> None:
    fp = fixture_jsonl("reset")
    cache.get_or_compute(fp)
    buckets = cache.bucket_counts(fp)
    assert buckets, "expected at least one bucket row for the reset fixture"
    assert {b.track for b in buckets} <= {"sentiment", "competency"}
    # Sum of bucket counts must equal total signal_event rows.
    total = cache._conn.execute(
        "SELECT COUNT(*) FROM signal_event WHERE path = ?", (str(fp),)
    ).fetchone()[0]
    assert sum(b.count for b in buckets) == total


def test_get_returns_none_when_missing(cache: ScoreCache, tmp_path: Path) -> None:
    fp = tmp_path / "ghost.jsonl"
    fp.write_text("{}\n")
    assert cache.get(fp) is None


# ---- daily_peak_signals (trends query) -------------------------------------

def _ns_from_iso(day_iso: str) -> int:
    """Midnight local-time of `YYYY-MM-DD` in nanoseconds since epoch."""
    from datetime import datetime
    dt = datetime.fromisoformat(day_iso)  # naive local time
    return int(dt.timestamp() * 1_000_000_000)


def _seed_signals(
    cache: ScoreCache,
    *,
    path: str,
    day_iso: str,
    kinds: dict[str, int],
) -> None:
    """Insert a synthetic conversation_score + N signal_event rows for it."""
    mtime_ns = _ns_from_iso(day_iso) + 12 * 3600 * 1_000_000_000  # noon-ish
    cache._conn.execute(
        "INSERT OR REPLACE INTO conversation_score "
        "(path, mtime_ns, size, turns, raw, total, state, "
        " comp_raw, comp_total, comp_grade, computed_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (path, mtime_ns, 1, 1, 0, 0, "CALM", 0, 0, "UNKNOWN", 0.0),
    )
    cache._conn.execute("DELETE FROM signal_event WHERE path = ?", (path,))
    seq = 0
    for kind, count in kinds.items():
        for _ in range(count):
            cache._conn.execute(
                "INSERT INTO signal_event "
                "(path, turn, role, track, kind, detail, score_delta, multiplier, seq) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (path, 1, "user", "sentiment", kind, None, 1, 1.0, seq),
            )
            seq += 1
    cache._conn.commit()


def test_daily_peak_signals_picks_max_per_day_per_kind(cache: ScoreCache) -> None:
    _seed_signals(cache, path="/proj-a/conv1.jsonl",
                  day_iso="2026-04-05", kinds={"correction": 3})
    _seed_signals(cache, path="/proj-a/conv2.jsonl",
                  day_iso="2026-04-05", kinds={"correction": 8})
    raw = cache.daily_peak_signals(since_ns=0)
    assert raw["correction"]["2026-04-05"] == 8


def test_daily_peak_signals_excludes_old_rows(cache: ScoreCache) -> None:
    _seed_signals(cache, path="/proj-a/old.jsonl",
                  day_iso="2026-01-01", kinds={"apology": 9})
    _seed_signals(cache, path="/proj-a/new.jsonl",
                  day_iso="2026-04-06", kinds={"apology": 2})
    cutoff = _ns_from_iso("2026-04-01")
    raw = cache.daily_peak_signals(since_ns=cutoff)
    assert "2026-01-01" not in raw["apology"]
    assert raw["apology"]["2026-04-06"] == 2


def test_daily_peak_signals_project_filter(cache: ScoreCache, tmp_path: Path) -> None:
    proj_a = tmp_path / "proj-a"
    proj_b = tmp_path / "proj-b"
    _seed_signals(cache, path=str(proj_a / "c.jsonl"),
                  day_iso="2026-04-05", kinds={"oscillation": 4})
    _seed_signals(cache, path=str(proj_b / "c.jsonl"),
                  day_iso="2026-04-05", kinds={"oscillation": 9})
    raw_all = cache.daily_peak_signals(since_ns=0)
    assert raw_all["oscillation"]["2026-04-05"] == 9
    raw_a = cache.daily_peak_signals(since_ns=0, project_path=proj_a)
    assert raw_a["oscillation"]["2026-04-05"] == 4
    raw_b = cache.daily_peak_signals(since_ns=0, project_path=proj_b)
    assert raw_b["oscillation"]["2026-04-05"] == 9


def test_daily_peak_signals_signal_name_agnostic(cache: ScoreCache) -> None:
    """A brand-new signal kind not present in sa.py must still appear."""
    _seed_signals(cache, path="/proj-a/c.jsonl",
                  day_iso="2026-04-05", kinds={"some-future-kind": 5})
    raw = cache.daily_peak_signals(since_ns=0)
    assert "some-future-kind" in raw
    assert raw["some-future-kind"]["2026-04-05"] == 5
