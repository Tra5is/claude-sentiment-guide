"""Shared fixtures for sentiment-browser-cli tests."""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

# Importing the package sets up sys.path so `import sa` works.
import sentiment_browser  # noqa: F401
from sentiment_browser.db import ScoreCache

DATA_DIR = Path(__file__).parent / "data"


@pytest.fixture
def tmp_projects_root(tmp_path: Path) -> Path:
    """Copy the bundled test fixtures into an isolated tmp projects root."""
    root = tmp_path / "projects"
    shutil.copytree(DATA_DIR, root)
    return root


@pytest.fixture
def tmp_db_path(tmp_path: Path) -> Path:
    return tmp_path / "cache.sqlite"


@pytest.fixture
def cache(tmp_db_path: Path) -> ScoreCache:
    c = ScoreCache(tmp_db_path)
    yield c
    c.close()


def fixture_jsonl(project_tag: str) -> Path:
    """Locate the canonical .jsonl file for one of the bundled fixtures."""
    proj_dir = DATA_DIR / f"C--repos-local-proj-{project_tag}"
    files = list(proj_dir.glob("*.jsonl"))
    assert files, f"no fixture jsonl in {proj_dir}"
    return files[0]
