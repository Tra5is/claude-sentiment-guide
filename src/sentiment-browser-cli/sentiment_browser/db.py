"""SQLite cache for sentiment + competency analysis results.

Stores everything :func:`sa.analyze` returns, normalized into two tables:

``conversation_score``
    Summary row per conversation file (state, scores, grade, turn count).

``signal_event``
    One row per individual signal occurrence, parsed structurally from the
    signal strings ``sa.py`` emits (e.g. ``"correction(didn't work):+12"``).
    The ``kind`` column is an open string — neither this module nor the UI
    knows the set of valid signal names, so new signals added to ``sa.py``
    flow through automatically with no schema or UI changes.
"""
from __future__ import annotations

import os
import re
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import scoring

# Structural parser for sa.py signal strings.
#   "<kind>:+<n>"            e.g. "apology:+5"
#   "<kind>(<detail>):+<n>"  e.g. "correction(didn't work):+12"
_SIG_RE = re.compile(r"^([^(:]+?)(?:\(([^)]*)\))?:\+(\d+)$")


def parse_signal(s: str) -> tuple[str, str | None, int] | None:
    """Parse one signal string into ``(kind, detail|None, score_delta)``.

    Returns ``None`` for malformed input. Knows nothing about specific
    signal names — only the structural shape ``sa.py`` produces.
    """
    m = _SIG_RE.match(s.strip())
    if not m:
        return None
    kind, detail, n = m.group(1), m.group(2), int(m.group(3))
    return kind.strip(), detail, n


@dataclass
class SignalEvent:
    turn: int
    role: str
    track: str          # 'sentiment' | 'competency'
    kind: str
    detail: str | None
    score_delta: int
    multiplier: float
    seq: int


@dataclass
class ConversationScore:
    path: Path
    mtime_ns: int
    size: int
    turns: int
    raw: int
    total: int
    state: str          # CALM | ELEVATED | RESET
    comp_raw: int
    comp_total: int
    comp_grade: str     # UNKNOWN | COMPETENT | INCOMPETENT
    computed_at: float
    signals: list[SignalEvent] = field(default_factory=list)


@dataclass
class BucketRow:
    track: str
    role: str
    kind: str
    count: int
    points: int


_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversation_score (
    path        TEXT PRIMARY KEY,
    mtime_ns    INTEGER NOT NULL,
    size        INTEGER NOT NULL,
    turns       INTEGER NOT NULL,
    raw         INTEGER NOT NULL,
    total       INTEGER NOT NULL,
    state       TEXT    NOT NULL,
    comp_raw    INTEGER NOT NULL,
    comp_total  INTEGER NOT NULL,
    comp_grade  TEXT    NOT NULL,
    computed_at REAL    NOT NULL
);

CREATE TABLE IF NOT EXISTS signal_event (
    path        TEXT    NOT NULL,
    turn        INTEGER NOT NULL,
    role        TEXT    NOT NULL,
    track       TEXT    NOT NULL,
    kind        TEXT    NOT NULL,
    detail      TEXT,
    score_delta INTEGER NOT NULL,
    multiplier  REAL    NOT NULL,
    seq         INTEGER NOT NULL,
    PRIMARY KEY (path, turn, track, seq)
);

CREATE INDEX IF NOT EXISTS idx_signal_event_path ON signal_event(path);
CREATE INDEX IF NOT EXISTS idx_signal_event_kind ON signal_event(path, track, kind);
"""


def default_db_path() -> Path:
    env = os.environ.get("SENTIMENT_BROWSER_DB")
    if env:
        return Path(env)
    return Path.home() / ".claude" / "sentiment-browser-cache.sqlite"


class ScoreCache:
    """SQLite-backed cache for ``sa.analyze`` results."""

    def __init__(
        self,
        db_path: Path | None = None,
        *,
        scorer: Callable[[Path], dict] | None = None,
    ) -> None:
        self.path = db_path if db_path is not None else default_db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._scorer = scorer if scorer is not None else scoring.score
        self._conn = sqlite3.connect(str(self.path))
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    # ------------------------------------------------------------------ read

    def get(self, path: Path) -> ConversationScore | None:
        """Return cached score if present and the file's mtime hasn't moved."""
        try:
            current_mtime = path.stat().st_mtime_ns
        except OSError:
            return None
        row = self._conn.execute(
            "SELECT * FROM conversation_score WHERE path = ?", (str(path),)
        ).fetchone()
        if row is None:
            return None
        if row["mtime_ns"] != current_mtime:
            return None
        sigs = [
            SignalEvent(
                turn=r["turn"],
                role=r["role"],
                track=r["track"],
                kind=r["kind"],
                detail=r["detail"],
                score_delta=r["score_delta"],
                multiplier=r["multiplier"],
                seq=r["seq"],
            )
            for r in self._conn.execute(
                "SELECT * FROM signal_event WHERE path = ? "
                "ORDER BY turn, track, seq",
                (str(path),),
            )
        ]
        return ConversationScore(
            path=path,
            mtime_ns=row["mtime_ns"],
            size=row["size"],
            turns=row["turns"],
            raw=row["raw"],
            total=row["total"],
            state=row["state"],
            comp_raw=row["comp_raw"],
            comp_total=row["comp_total"],
            comp_grade=row["comp_grade"],
            computed_at=row["computed_at"],
            signals=sigs,
        )

    def bucket_counts(self, path: Path) -> list[BucketRow]:
        """Aggregate signal occurrences by (track, role, kind) for the UI."""
        rows = self._conn.execute(
            "SELECT track, role, kind, COUNT(*) AS c, SUM(score_delta) AS p "
            "FROM signal_event WHERE path = ? "
            "GROUP BY track, role, kind "
            "ORDER BY track, role, kind",
            (str(path),),
        ).fetchall()
        return [
            BucketRow(track=r["track"], role=r["role"], kind=r["kind"],
                      count=r["c"], points=r["p"] or 0)
            for r in rows
        ]

    # ------------------------------------------------------------------ write

    def put(self, path: Path, result: dict) -> ConversationScore:
        """Upsert summary + signal_event rows from an :func:`sa.analyze` result."""
        try:
            st = path.stat()
            mtime_ns = st.st_mtime_ns
            size = st.st_size
        except OSError as e:
            raise FileNotFoundError(f"cannot stat {path}: {e}") from e

        now = time.time()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO conversation_score
                  (path, mtime_ns, size, turns, raw, total, state,
                   comp_raw, comp_total, comp_grade, computed_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(path) DO UPDATE SET
                  mtime_ns=excluded.mtime_ns, size=excluded.size,
                  turns=excluded.turns, raw=excluded.raw, total=excluded.total,
                  state=excluded.state, comp_raw=excluded.comp_raw,
                  comp_total=excluded.comp_total, comp_grade=excluded.comp_grade,
                  computed_at=excluded.computed_at
                """,
                (
                    str(path), mtime_ns, size,
                    result["tc"], result["raw"], result["total"], result["st"],
                    result["comp_raw"], result["comp_total"], result["comp_grade"],
                    now,
                ),
            )
            self._conn.execute(
                "DELETE FROM signal_event WHERE path = ?", (str(path),)
            )
            self._insert_signals(path, "sentiment", result.get("sigs") or {})
            self._insert_signals(path, "competency", result.get("comp_sigs") or {})

        cached = self.get(path)
        assert cached is not None  # we just wrote it
        return cached

    def _insert_signals(self, path: Path, track: str, by_turn: dict) -> None:
        rows = []
        # `by_turn` is {turn_int: {'role': str, 'sigs': [str], 'sc': int, 'm': float}}
        for turn, payload in by_turn.items():
            role = payload.get("role", "")
            multiplier = float(payload.get("m", 1.0))
            for seq, sig_str in enumerate(payload.get("sigs", [])):
                parsed = parse_signal(sig_str)
                if parsed is None:
                    # Unknown shape — skip rather than crash, but the
                    # signal-format contract test will catch this loudly.
                    continue
                kind, detail, delta = parsed
                rows.append(
                    (str(path), int(turn), role, track,
                     kind, detail, delta, multiplier, seq)
                )
        if rows:
            self._conn.executemany(
                "INSERT INTO signal_event "
                "(path, turn, role, track, kind, detail, score_delta, multiplier, seq) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                rows,
            )

    # ----------------------------------------------------------- get-or-compute

    def get_or_compute(self, path: Path, *, force: bool = False) -> ConversationScore:
        if not force:
            hit = self.get(path)
            if hit is not None:
                return hit
        result = self._scorer(path)
        return self.put(path, result)

    def invalidate(self, path: Path) -> None:
        with self._conn:
            self._conn.execute("DELETE FROM signal_event WHERE path = ?", (str(path),))
            self._conn.execute("DELETE FROM conversation_score WHERE path = ?", (str(path),))

    # ----------------------------------------------------------- trends query

    def daily_peak_signals(
        self,
        *,
        since_ns: int,
        project_path: Path | None = None,
    ) -> dict[str, dict[str, int]]:
        """Return ``{kind: {YYYY-MM-DD: peak_count}}`` for the trend view.

        For each (day, kind), ``peak_count`` is the maximum number of times
        that signal kind appeared in any single conversation on that day.
        Days are computed from ``conversation_score.mtime_ns`` in local time.

        ``since_ns`` filters out conversations whose mtime is older than the
        given nanosecond epoch. ``project_path`` optionally restricts to
        conversations whose path starts with that directory.

        The query is signal-name agnostic — whatever ``kind`` strings exist
        in ``signal_event`` show up as keys, with no hardcoded list anywhere.
        """
        prefix = str(project_path) if project_path is not None else None
        rows = self._conn.execute(
            """
            WITH per_conv AS (
                SELECT
                    date(cs.mtime_ns / 1000000000, 'unixepoch', 'localtime') AS day,
                    se.kind AS kind,
                    se.path AS path,
                    COUNT(*) AS n
                FROM signal_event se
                JOIN conversation_score cs ON cs.path = se.path
                WHERE cs.mtime_ns >= ?
                  AND (? IS NULL OR cs.path LIKE ? || '%')
                GROUP BY day, se.kind, se.path
            )
            SELECT day, kind, MAX(n) AS peak
            FROM per_conv
            GROUP BY day, kind
            ORDER BY day, kind
            """,
            (since_ns, prefix, prefix),
        ).fetchall()
        out: dict[str, dict[str, int]] = {}
        for r in rows:
            out.setdefault(r["kind"], {})[r["day"]] = int(r["peak"])
        return out
