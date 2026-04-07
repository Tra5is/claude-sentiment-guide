"""Textual App entry point for sentiment-browser-cli."""
from __future__ import annotations

from pathlib import Path

from textual.app import App

from . import projects as proj_mod
from .db import ScoreCache
from .screens import ProjectPickerScreen


class SentimentBrowserApp(App):
    """Browse Claude conversation sentiment + competency history."""

    TITLE = "sentiment-browser-cli"
    CSS = """
    #title-bar { dock: top; height: 1; background: $accent; color: $text; padding: 0 1; }
    #main { height: 1fr; }
    #top-row { height: 1fr; }
    #bottom-row { height: 1fr; border-top: solid $accent; }
    #conv-table { width: 65%; }
    #detail-pane { width: 35%; border-left: solid $accent; padding: 0 1; }
    #detail { width: 100%; }
    #turn-table { width: 50%; }
    #turn-text-pane { width: 50%; border-left: solid $accent; padding: 0 1; }
    #turn-text { width: 100%; }
    #trends-title { dock: top; height: 1; background: $accent; color: $text; padding: 0 1; }
    #trends-status { dock: top; height: 1; padding: 0 1; color: $text-muted; }
    #trends-body-pane { padding: 1 2; }
    PlotextPlot { width: 100%; height: 14; margin-bottom: 1; }
    """

    def __init__(
        self,
        *,
        projects_root: Path | None = None,
        cache: ScoreCache | None = None,
    ) -> None:
        super().__init__()
        self._projects_root = projects_root or proj_mod.DEFAULT_ROOT
        self.cache = cache or ScoreCache()

    def on_mount(self) -> None:
        self.push_screen(ProjectPickerScreen(self._projects_root))


def main() -> None:
    SentimentBrowserApp().run()


if __name__ == "__main__":
    main()
