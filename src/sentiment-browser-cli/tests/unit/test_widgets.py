from sentiment_browser import scoring
from sentiment_browser.db import ScoreCache
from sentiment_browser.widgets import (
    comp_badge,
    format_detail,
    state_badge,
    turn_summary_rows,
)
from tests.conftest import fixture_jsonl


def test_state_badges() -> None:
    assert state_badge("CALM") != state_badge("RESET")
    assert state_badge("ELEVATED") != state_badge("CALM")
    assert state_badge("???") == "❔"


def test_comp_badges() -> None:
    assert comp_badge("UNKNOWN") != comp_badge("INCOMPETENT")
    assert comp_badge("COMPETENT") != "❔"


def test_format_detail_summary_only(cache: ScoreCache) -> None:
    """Summary panel shows headers + bucket grids; per-turn lives elsewhere."""
    fp = fixture_jsonl("reset")
    score = cache.get_or_compute(fp)
    buckets = cache.bucket_counts(fp)
    text = format_detail(score, buckets)
    assert "RESET" in text
    assert "INCOMPETENT" in text
    assert "Sentiment" in text
    assert "Competency" in text
    # Per-turn drill-down moved to the bottom panel — must NOT appear here.
    assert "Per-turn detail" not in text
    assert "=> +" not in text


def test_format_detail_dynamic_buckets_no_hardcoded_kinds(cache: ScoreCache) -> None:
    fp = fixture_jsonl("reset")
    cache.get_or_compute(fp)
    buckets = cache.bucket_counts(fp)
    score = cache.get(fp)
    text = format_detail(score, buckets)
    for b in buckets:
        assert b.kind in text, f"missing kind {b.kind!r} in detail output"


def test_format_detail_calm(cache: ScoreCache) -> None:
    fp = fixture_jsonl("calm")
    score = cache.get_or_compute(fp)
    buckets = cache.bucket_counts(fp)
    text = format_detail(score, buckets)
    assert "CALM" in text


# ---- turn_summary_rows + load_turns -----------------------------------------


def test_load_turns_matches_analyze_turn_count(cache: ScoreCache) -> None:
    """load_turns must use the same turn-counting logic as sa.analyze."""
    for tag in ("calm", "elevated", "reset"):
        fp = fixture_jsonl(tag)
        score = cache.get_or_compute(fp)
        turns = scoring.load_turns(fp)
        assert len(turns) == score.turns, f"{tag}: load_turns mismatch"
        # Turn numbers are dense 1..N
        assert [t.n for t in turns] == list(range(1, score.turns + 1))


def test_turn_summary_rows_includes_every_turn(cache: ScoreCache) -> None:
    """Bottom panel shows ALL turns, not just turns with signals."""
    fp = fixture_jsonl("reset")
    score = cache.get_or_compute(fp)
    rows = turn_summary_rows(score)
    assert len(rows) == score.turns
    # At least some rows have signals, at least some are placeholders.
    with_sigs = [r for r in rows if r.score_delta > 0]
    no_sigs = [r for r in rows if r.score_delta == 0]
    assert with_sigs, "expected some signal rows for the reset fixture"
    # Placeholder rows render as the em-dash sentinel.
    for r in no_sigs:
        assert r.sigs_label == "—"


def test_turn_summary_rows_calm_all_placeholders(cache: ScoreCache) -> None:
    fp = fixture_jsonl("calm")
    score = cache.get_or_compute(fp)
    rows = turn_summary_rows(score)
    assert all(r.sigs_label == "—" and r.score_delta == 0 for r in rows)
