"""sentiment-browser-cli — Textual TUI for browsing Claude conversation sentiment history."""
import sys
from pathlib import Path

# Make the repo's top-level `sa.py` importable. The package lives at
# <repo>/src/sentiment-browser-cli/sentiment_browser/, so the repo root is
# three parents up from this file's directory.
_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
