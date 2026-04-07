"""Thin wrapper around sa.analyze + helpers for the UI to read raw turns."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import sa  # noqa: E402  — sys.path is set up in sentiment_browser/__init__.py


def score(path: Path) -> dict:
    """Run the full sentiment + competency analysis on a .jsonl conversation file."""
    return sa.analyze(str(path))


@dataclass(frozen=True)
class Turn:
    n: int       # 1-based turn number, matching sa.analyze's `tc`
    role: str    # 'user' | 'assistant' | 'human'
    text: str    # extracted text content


def load_turns(path: Path) -> list[Turn]:
    """Return ``(turn_number, role, text)`` for each scoring-eligible message.

    Mirrors :func:`sa.analyze`'s turn-counting loop exactly so the turn
    numbers stored in :class:`sentiment_browser.db.SignalEvent` line up
    with the rows returned here.
    """
    msgs = sa.load_jsonl(str(path))
    out: list[Turn] = []
    tc = 0
    for msg in msgs:
        role = sa.get_role(msg)
        text = sa.get_text(msg)
        if not text or role not in ("user", "assistant", "human"):
            continue
        tc += 1
        out.append(Turn(n=tc, role=role, text=text))
    return out
