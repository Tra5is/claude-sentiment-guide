"""Acceptance tests: drive the full Textual app via Pilot."""
from __future__ import annotations

from pathlib import Path

import pytest

from textual_plotext import PlotextPlot

from sentiment_browser.app import SentimentBrowserApp
from sentiment_browser.db import ScoreCache
from sentiment_browser.screens import BrowserScreen, ProjectPickerScreen, TrendsScreen


pytestmark = pytest.mark.asyncio


def _make_app(projects_root: Path, db_path: Path) -> SentimentBrowserApp:
    return SentimentBrowserApp(projects_root=projects_root, cache=ScoreCache(db_path))


async def test_picker_to_browser_navigation(tmp_projects_root: Path, tmp_db_path: Path) -> None:
    app = _make_app(tmp_projects_root, tmp_db_path)
    async with app.run_test() as pilot:
        assert isinstance(app.screen, ProjectPickerScreen)
        # First project alphabetically is proj-calm.
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, BrowserScreen)
        assert app.screen.project.name == "proj-calm"


@pytest.mark.parametrize(
    "presses,expected_state",
    [
        (["enter"], "CALM"),                # proj-calm
        (["down", "enter"], "ELEVATED"),    # proj-elevated
        (["down", "down", "enter"], "RESET"),  # proj-reset
    ],
)
async def test_each_project_renders_expected_state(
    tmp_projects_root: Path,
    tmp_db_path: Path,
    presses: list[str],
    expected_state: str,
) -> None:
    app = _make_app(tmp_projects_root, tmp_db_path)
    async with app.run_test() as pilot:
        for k in presses:
            await pilot.press(k)
            await pilot.pause()
        # Wait for the background scoring worker to finish.
        await app.workers.wait_for_complete()
        await pilot.pause()
        from textual.widgets import Static
        assert isinstance(app.screen, BrowserScreen)
        detail_widget = app.screen.query_one("#detail", Static)
        detail_text = str(detail_widget.render())
        assert expected_state in detail_text


async def test_cache_hit_on_second_view(
    tmp_projects_root: Path, tmp_db_path: Path
) -> None:
    cache = ScoreCache(tmp_db_path)
    calls = {"n": 0}

    from sentiment_browser import scoring

    real = scoring.score

    def spy(path):
        calls["n"] += 1
        return real(path)

    cache._scorer = spy

    app = SentimentBrowserApp(projects_root=tmp_projects_root, cache=cache)
    async with app.run_test() as pilot:
        await pilot.press("down", "down", "enter")  # proj-reset
        await app.workers.wait_for_complete()
        first = calls["n"]
        assert first >= 1
        await pilot.press("p")  # back to picker
        await pilot.pause()
        await pilot.press("down", "down", "enter")  # back into proj-reset
        await app.workers.wait_for_complete()
        # No new scoring calls — DB cache served the second view.
        assert calls["n"] == first


async def test_force_refresh_recomputes(
    tmp_projects_root: Path, tmp_db_path: Path
) -> None:
    cache = ScoreCache(tmp_db_path)
    calls = {"n": 0}
    from sentiment_browser import scoring

    real = scoring.score

    def spy(path):
        calls["n"] += 1
        return real(path)

    cache._scorer = spy
    app = SentimentBrowserApp(projects_root=tmp_projects_root, cache=cache)
    async with app.run_test() as pilot:
        await pilot.press("down", "down", "enter")  # proj-reset
        await app.workers.wait_for_complete()
        before = calls["n"]
        await pilot.press("r")
        await pilot.pause()
        assert calls["n"] == before + 1


async def test_turn_selection_shows_message_text(
    tmp_projects_root: Path, tmp_db_path: Path
) -> None:
    """Picking a turn in the bottom table populates the turn-text panel
    with the actual message body from the .jsonl file."""
    app = _make_app(tmp_projects_root, tmp_db_path)
    async with app.run_test() as pilot:
        # Open proj-reset (third in alphabetical order).
        await pilot.press("down", "down", "enter")
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()

        from textual.widgets import DataTable, Static

        screen = app.screen
        assert isinstance(screen, BrowserScreen)
        turn_table = screen.query_one("#turn-table", DataTable)
        assert turn_table.row_count >= 1

        # The default render shows turn 1's text — verify it's present.
        text_widget = screen.query_one("#turn-text", Static)
        first_text = str(text_widget.render())
        assert "T1" in first_text
        assert "fix the build error" in first_text  # from the reset fixture

        # Move focus to the turn table and select a different turn.
        turn_table.focus()
        await pilot.pause()
        # Cursor starts at row 0; arrow down to row index = a turn that has
        # a known unique substring. Reset fixture turn 7 is the ALL-CAPS one.
        for _ in range(6):
            await pilot.press("down")
            await pilot.pause()
        new_text = str(text_widget.render())
        assert "WHY CAN'T YOU" in new_text
        assert "T7" in new_text


async def test_trends_from_picker(
    tmp_projects_root: Path, tmp_db_path: Path
) -> None:
    """Press 't' from the project picker → global TrendsScreen with one
    PlotextPlot per signal kind."""
    app = _make_app(tmp_projects_root, tmp_db_path)
    async with app.run_test() as pilot:
        await pilot.press("t")
        await pilot.pause()
        assert isinstance(app.screen, TrendsScreen)
        assert app.screen.project is None
        await app.workers.wait_for_complete()
        await pilot.pause()
        from textual.widgets import Static
        title_text = str(app.screen.query_one("#trends-title", Static).render())
        assert "all projects" in title_text
        # The reset fixture fires several signal kinds → at least one
        # PlotextPlot widget must be mounted in the body.
        plots = app.screen.query(PlotextPlot)
        assert len(plots) >= 1, "expected at least one PlotextPlot widget"


async def test_trends_from_browser_is_project_scoped(
    tmp_projects_root: Path, tmp_db_path: Path
) -> None:
    """Open proj-reset, press 't' → TrendsScreen scoped to that project."""
    app = _make_app(tmp_projects_root, tmp_db_path)
    async with app.run_test() as pilot:
        await pilot.press("down", "down", "enter")  # proj-reset
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()
        await pilot.press("t")
        await pilot.pause()
        assert isinstance(app.screen, TrendsScreen)
        assert app.screen.project is not None
        assert app.screen.project.name == "proj-reset"
        await app.workers.wait_for_complete()
        await pilot.pause()
        from textual.widgets import Static
        title_text = str(app.screen.query_one("#trends-title", Static).render())
        assert "proj-reset" in title_text
        plots = app.screen.query(PlotextPlot)
        assert len(plots) >= 1


async def test_trends_rescan_does_not_crash(
    tmp_projects_root: Path, tmp_db_path: Path
) -> None:
    """Pressing 'r' on the trends screen must re-mount the plots cleanly.

    Regression: an earlier version called the synchronous Widget.remove()
    inside _render_trends, which only schedules removal — the new plots
    were then mounted with the same kind-derived ids and Textual raised
    DuplicateIds. The fix is to await body.remove_children() and the
    per-plot mount calls.
    """
    app = _make_app(tmp_projects_root, tmp_db_path)
    async with app.run_test() as pilot:
        await pilot.press("t")
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()
        plots_before = len(app.screen.query(PlotextPlot))
        assert plots_before >= 1

        await pilot.press("r")
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()
        plots_after = len(app.screen.query(PlotextPlot))
        # Same data, same number of plots — and crucially no exception.
        assert plots_after == plots_before


async def test_trends_rescan_forces_recompute(
    tmp_projects_root: Path, tmp_db_path: Path
) -> None:
    """Pressing 'r' must invalidate cached rows and re-call sa.analyze.

    Regression: rescan used to call cache.get_or_compute(fp) without
    force=True, so any cached row whose .jsonl mtime hadn't changed was
    served as-is. That made stale signal kinds (e.g. an old label name
    that has since been renamed in sa.py) impossible to clear without
    deleting the SQLite file by hand.
    """
    cache = ScoreCache(tmp_db_path)
    calls = {"n": 0}
    from sentiment_browser import scoring as scoring_mod

    real = scoring_mod.score

    def spy(path):
        calls["n"] += 1
        return real(path)

    cache._scorer = spy
    app = SentimentBrowserApp(projects_root=tmp_projects_root, cache=cache)
    async with app.run_test() as pilot:
        await pilot.press("t")
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()
        first = calls["n"]
        assert first >= 1  # initial scan populated the cache

        await pilot.press("r")
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()
        # Every conversation in scope must have been re-scored on rescan.
        assert calls["n"] == first * 2


async def test_trends_back_navigation(
    tmp_projects_root: Path, tmp_db_path: Path
) -> None:
    app = _make_app(tmp_projects_root, tmp_db_path)
    async with app.run_test() as pilot:
        await pilot.press("t")
        await pilot.pause()
        assert isinstance(app.screen, TrendsScreen)
        await pilot.press("p")
        await pilot.pause()
        assert isinstance(app.screen, ProjectPickerScreen)


async def test_quit_binding(tmp_projects_root: Path, tmp_db_path: Path) -> None:
    app = _make_app(tmp_projects_root, tmp_db_path)
    async with app.run_test() as pilot:
        await pilot.press("q")
        await pilot.pause()
    # If we got here without hanging, the app exited cleanly.
    assert app.return_code is not None or not app.is_running
