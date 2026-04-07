"""Textual screens: project picker + conversation browser + trends."""
from __future__ import annotations

import time
from datetime import date
from pathlib import Path

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import DataTable, Footer, Header, ListItem, ListView, Static
from textual_plotext import PlotextPlot

from . import projects as proj_mod
from . import scoring, trends
from .db import ScoreCache
from .projects import ConversationFile, Project
from .scoring import Turn
from .trends import WINDOW_DAYS, TrendRow, assemble_rows, build_window
from .widgets import comp_badge, format_detail, state_badge, turn_summary_rows


class ProjectPickerScreen(Screen):
    """Startup screen — choose which project to browse."""

    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("enter", "select", "Open", priority=True),
        Binding("t", "trends", "Trends"),
    ]

    def __init__(self, projects_root: Path) -> None:
        super().__init__()
        self._projects_root = projects_root
        self._projects: list[Project] = []

    def action_trends(self) -> None:
        self.app.push_screen(TrendsScreen(project=None, projects_root=self._projects_root))

    def compose(self) -> ComposeResult:
        yield Header()
        self._projects = proj_mod.list_projects(self._projects_root)
        items = [ListItem(Static(p.name)) for p in self._projects] or [
            ListItem(Static("(no projects found)"))
        ]
        yield ListView(*items, id="project-list")
        yield Footer()

    def action_quit(self) -> None:
        self.app.exit()

    def action_select(self) -> None:
        lv = self.query_one("#project-list", ListView)
        idx = lv.index
        if idx is None or idx >= len(self._projects):
            return
        chosen = self._projects[idx]
        self.app.push_screen(BrowserScreen(chosen))

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        self.action_select()


class BrowserScreen(Screen):
    """Main browser layout:

    ┌─Title──────────────────────────────────────────────┐
    │ Project: <name>                                    │
    ├─Conversations─────────┬─Summary────────────────────┤
    │ S C cid     turns ... │ Sentiment / Competency     │
    │ ...                   │ bucket grids               │
    ├─Turns─────────────────┴─Turn text──────────────────┤
    │ T# role sigs           │ <full message text for    │
    │ ...                    │  the highlighted turn>    │
    └────────────────────────┴───────────────────────────┘
    """

    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("p", "back", "Projects"),
        Binding("r", "refresh", "Recompute row"),
        Binding("t", "trends", "Trends"),
    ]

    def action_trends(self) -> None:
        # Project root is one level above the project dir.
        self.app.push_screen(
            TrendsScreen(project=self.project, projects_root=self.project.path.parent)
        )

    def __init__(self, project: Project) -> None:
        super().__init__()
        self.project = project
        self._files: list[ConversationFile] = []
        # column key maps for the two DataTables
        self._conv_cols: dict[str, object] = {}
        self._turn_cols: dict[str, object] = {}
        self._conv_row_keys: list[object] = []
        self._turn_row_keys: list[object] = []
        # state for the bottom panel
        self._current_path: Path | None = None
        self._current_turns: list[Turn] = []  # full text per turn

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static(f"Project: {self.project.name}", id="title-bar")
        with Vertical(id="main"):
            with Horizontal(id="top-row"):
                yield DataTable(
                    id="conv-table", cursor_type="row", zebra_stripes=True
                )
                with VerticalScroll(id="detail-pane"):
                    yield Static("(select a conversation)", id="detail")
            with Horizontal(id="bottom-row"):
                yield DataTable(
                    id="turn-table", cursor_type="row", zebra_stripes=True
                )
                with VerticalScroll(id="turn-text-pane"):
                    yield Static("(select a turn)", id="turn-text")
        yield Footer()

    # ----------------------------------------------------------------- mount

    def on_mount(self) -> None:
        ct = self.query_one("#conv-table", DataTable)
        self._conv_cols["S"] = ct.add_column("S", width=3)
        self._conv_cols["C"] = ct.add_column("C", width=3)
        self._conv_cols["cid"] = ct.add_column("conversation", width=38)
        self._conv_cols["turns"] = ct.add_column("turns", width=7)
        self._conv_cols["score"] = ct.add_column("score", width=7)
        self._conv_cols["c-score"] = ct.add_column("c-score", width=7)

        tt = self.query_one("#turn-table", DataTable)
        self._turn_cols["t"] = tt.add_column("T#", width=5)
        self._turn_cols["role"] = tt.add_column("role", width=10)
        self._turn_cols["sigs"] = tt.add_column("signals", width=46)
        self._turn_cols["score"] = tt.add_column("+", width=5)

        self._files = proj_mod.list_conversations(self.project.path)
        for f in self._files:
            row_key = ct.add_row("…", "…", f.cid, "?", "?", "?", key=str(f.path))
            self._conv_row_keys.append(row_key)

        self.run_worker(self._populate_scores(), exclusive=True)

    def _set_conv_row(self, row_idx: int, score) -> None:
        ct = self.query_one("#conv-table", DataTable)
        rk = self._conv_row_keys[row_idx]
        ct.update_cell(rk, self._conv_cols["S"], state_badge(score.state))
        ct.update_cell(rk, self._conv_cols["C"], comp_badge(score.comp_grade))
        ct.update_cell(rk, self._conv_cols["turns"], str(score.turns))
        ct.update_cell(rk, self._conv_cols["score"], str(score.total))
        ct.update_cell(rk, self._conv_cols["c-score"], str(score.comp_total))

    async def _populate_scores(self) -> None:
        ct = self.query_one("#conv-table", DataTable)
        cache: ScoreCache = self.app.cache  # type: ignore[attr-defined]
        for idx, f in enumerate(self._files):
            try:
                score = cache.get_or_compute(f.path)
            except Exception as e:
                ct.update_cell(self._conv_row_keys[idx], self._conv_cols["S"], "!")
                ct.update_cell(
                    self._conv_row_keys[idx],
                    self._conv_cols["cid"],
                    f"{f.cid} ({e})",
                )
                continue
            self._set_conv_row(idx, score)
            if ct.cursor_row == idx:
                self._show_conversation(f.path)

    # ----------------------------------------------------------- conv events

    def on_data_table_row_highlighted(
        self, event: DataTable.RowHighlighted
    ) -> None:
        if event.row_key is None or event.row_key.value is None:
            return
        # Dispatch by which table the event came from.
        if event.data_table.id == "conv-table":
            self._show_conversation(Path(event.row_key.value))
        elif event.data_table.id == "turn-table":
            self._show_turn_text(event.row_key.value)

    def _show_conversation(self, path: Path) -> None:
        cache: ScoreCache = self.app.cache  # type: ignore[attr-defined]
        score = cache.get(path)
        detail_widget = self.query_one("#detail", Static)
        if score is None:
            detail_widget.update("(scoring…)")
            self._clear_turn_panel()
            return
        buckets = cache.bucket_counts(path)
        detail_widget.update(format_detail(score, buckets))
        self._current_path = path
        self._current_turns = scoring.load_turns(path)
        self._populate_turn_table(score)

    def _populate_turn_table(self, score) -> None:
        tt = self.query_one("#turn-table", DataTable)
        tt.clear()
        self._turn_row_keys = []
        # Use the actual loaded transcript length so we don't drop trailing
        # turns if sa.analyze and load_turns happen to disagree.
        n_turns = max(score.turns, len(self._current_turns))
        rows = turn_summary_rows(score, total_turns=n_turns)
        # Map turn number -> role from the loaded transcript so even
        # signal-free rows show the correct role.
        role_by_turn = {t.n: t.role for t in self._current_turns}
        for r in rows:
            role = r.role or role_by_turn.get(r.turn, "")
            mx = " [1.5x]" if r.multiplier > 1 else ""
            score_cell = f"+{r.score_delta}" if r.score_delta else "—"
            row_key = tt.add_row(
                f"T{r.turn}",
                f"{role}{mx}",
                r.sigs_label,
                score_cell,
                key=str(r.turn),
            )
            self._turn_row_keys.append(row_key)
        # Show the first turn's text by default.
        self.query_one("#turn-text", Static).update(
            self._turn_text_for(1) if self._current_turns else "(no turns)"
        )

    def _clear_turn_panel(self) -> None:
        tt = self.query_one("#turn-table", DataTable)
        tt.clear()
        self._turn_row_keys = []
        self._current_turns = []
        self.query_one("#turn-text", Static).update("(select a conversation)")

    def _turn_text_for(self, turn_n: int) -> str:
        for t in self._current_turns:
            if t.n == turn_n:
                header = f"T{t.n} · {t.role}"
                bar = "─" * len(header)
                return f"{header}\n{bar}\n{t.text}"
        return "(turn not found)"

    def _show_turn_text(self, key_value: str) -> None:
        try:
            n = int(key_value)
        except (TypeError, ValueError):
            return
        self.query_one("#turn-text", Static).update(self._turn_text_for(n))

    # ------------------------------------------------------------- bindings

    def action_back(self) -> None:
        self.app.pop_screen()

    def action_quit(self) -> None:
        self.app.exit()

    def action_refresh(self) -> None:
        ct = self.query_one("#conv-table", DataTable)
        if ct.cursor_row is None or ct.cursor_row >= len(self._files):
            return
        idx = ct.cursor_row
        f = self._files[idx]
        cache: ScoreCache = self.app.cache  # type: ignore[attr-defined]
        cache.invalidate(f.path)
        score = cache.get_or_compute(f.path, force=True)
        self._set_conv_row(idx, score)
        self._show_conversation(f.path)


def _safe_id(kind: str) -> str:
    """Turn an arbitrary signal-kind string into a Textual-safe widget id."""
    return "plot-" + "".join(c if c.isalnum() else "-" for c in kind)


class TrendsScreen(Screen):
    """45-day plot view of signal kinds, scoped globally or per project.

    One :class:`PlotextPlot` is mounted per signal kind, vertically stacked
    in a scroll pane. Each plot has the date along the x-axis (oldest left,
    today right) and the per-conversation peak count along the y-axis.
    """

    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("p", "back", "Back"),
        Binding("r", "rescan", "Rescan"),
    ]

    def __init__(
        self,
        *,
        project: Project | None,
        projects_root: Path,
    ) -> None:
        super().__init__()
        self.project = project
        self._projects_root = projects_root

    def compose(self) -> ComposeResult:
        yield Header()
        scope = self.project.name if self.project else "all projects"
        yield Static(
            f"Trends — last {WINDOW_DAYS} days · {scope}", id="trends-title"
        )
        yield Static("(starting scan...)", id="trends-status")
        with VerticalScroll(id="trends-body-pane"):
            yield Static(
                "", id="trends-empty"
            )  # placeholder, replaced by plots after scan
        yield Footer()

    def on_mount(self) -> None:
        self.run_worker(self._ensure_cache_populated(force=False), exclusive=True)

    # ----------------------------------------------------------- worker

    def _conversations_in_scope(self) -> list[Path]:
        if self.project is not None:
            projs = [self.project]
        else:
            projs = proj_mod.list_projects(self._projects_root)
        out: list[Path] = []
        for p in projs:
            for c in proj_mod.list_conversations(p.path):
                out.append(c.path)
        return out

    async def _ensure_cache_populated(self, *, force: bool) -> None:
        """Score every conversation in scope, then render the plots.

        ``force=True`` invalidates the cached row for each file before
        re-scoring, which is the semantic users expect from the rescan
        binding (``r``) — it picks up changes to ``sa.py`` (new signal
        kinds, renamed labels, threshold tweaks) even when the underlying
        ``.jsonl`` mtime hasn't moved.
        """
        cache: ScoreCache = self.app.cache  # type: ignore[attr-defined]
        status = self.query_one("#trends-status", Static)
        files = self._conversations_in_scope()
        total = len(files)
        if total == 0:
            status.update("(no conversations in scope)")
            await self._render_trends([])
            return
        verb = "rescoring" if force else "scoring"
        for i, fp in enumerate(files, start=1):
            try:
                if force:
                    cache.invalidate(fp)
                cache.get_or_compute(fp)
            except Exception:
                # Don't let one bad file abort the scan.
                pass
            if i == 1 or i % 10 == 0 or i == total:
                status.update(f"{verb} {i}/{total}...")
        status.update(f"{total} conversations scanned")
        rows = self._collect_rows()
        await self._render_trends(rows)

    # ----------------------------------------------------------- render

    def _collect_rows(self) -> list[TrendRow]:
        cache: ScoreCache = self.app.cache  # type: ignore[attr-defined]
        since_ns = time.time_ns() - WINDOW_DAYS * 86_400 * 1_000_000_000
        raw = cache.daily_peak_signals(
            since_ns=since_ns,
            project_path=self.project.path if self.project else None,
        )
        return assemble_rows(raw, date.today())

    async def _render_trends(self, rows: list[TrendRow]) -> None:
        body = self.query_one("#trends-body-pane", VerticalScroll)
        # Clear any previously mounted children (plots or the placeholder).
        # Must await — Widget.remove() is async, and skipping the await
        # leaves the old plot widgets in the tree, causing DuplicateIds
        # when we try to mount new plots with the same kind-derived ids.
        await body.remove_children()

        if not rows:
            await body.mount(
                Static(f"(no signals in the last {WINDOW_DAYS} days)")
            )
            return

        window = build_window(date.today())
        date_labels = [d.strftime("%Y-%m-%d") for d in window]

        for row in rows:
            plot_widget = PlotextPlot(id=_safe_id(row.kind))
            await body.mount(plot_widget)
            p = plot_widget.plt
            p.clear_data()
            p.clear_figure()
            p.date_form("Y-m-d")
            p.title(f"{row.kind} — peak {row.peak}")
            p.xlabel("day  (oldest →  → today)")
            p.ylabel("peak / conv")
            # Bar chart: each bar = one day's peak. Reads naturally
            # left-to-right with the oldest day on the left.
            p.bar(date_labels, row.series)
            plot_widget.refresh()

    # ----------------------------------------------------------- bindings

    def action_back(self) -> None:
        self.app.pop_screen()

    def action_quit(self) -> None:
        self.app.exit()

    def action_rescan(self) -> None:
        self.run_worker(self._ensure_cache_populated(force=True), exclusive=True)
