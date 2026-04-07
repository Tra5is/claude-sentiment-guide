"""Canary test: every signal string sa.py emits must parse via parse_signal.

This is the contract between sa.py's output format and db.py's structural
parser. It deliberately uses the *live* sa.analyze output (not a hardcoded
list) so that adding new signal kinds to sa.py never breaks this test —
only a *format change* (e.g. switching the ":+N" suffix syntax) would.
"""
from __future__ import annotations

from sentiment_browser import scoring
from sentiment_browser.db import parse_signal
from tests.conftest import fixture_jsonl


def _all_signal_strings(result: dict) -> list[str]:
    out: list[str] = []
    for d in (result.get("sigs") or {}).values():
        out.extend(d.get("sigs", []))
    for d in (result.get("comp_sigs") or {}).values():
        out.extend(d.get("sigs", []))
    return out


def test_every_emitted_signal_parses() -> None:
    # The reset fixture is engineered to fire many distinct signal kinds —
    # corrections, frustration markers, urgency, oscillation, apology, retry,
    # realization, fix-hope, cycling-callout, repetition-frust, etc.
    # Combine all three fixtures for breadth.
    seen: set[str] = set()
    for tag in ("calm", "elevated", "reset"):
        result = scoring.score(fixture_jsonl(tag))
        for s in _all_signal_strings(result):
            parsed = parse_signal(s)
            assert parsed is not None, (
                f"sa.py emitted a signal string the parser cannot handle: {s!r}\n"
                f"This means sa.py changed its output format. Update parse_signal."
            )
            seen.add(parsed[0])
    # Sanity: at least a handful of distinct kinds were exercised.
    assert len(seen) >= 5, f"only saw {seen} — fixtures may be too thin"
