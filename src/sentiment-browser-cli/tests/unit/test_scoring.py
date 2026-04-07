import pytest

from sentiment_browser import scoring
from tests.conftest import fixture_jsonl


@pytest.mark.parametrize(
    "tag,expected_state",
    [("calm", "CALM"), ("elevated", "ELEVATED"), ("reset", "RESET")],
)
def test_fixture_states(tag: str, expected_state: str) -> None:
    result = scoring.score(fixture_jsonl(tag))
    assert result["st"] == expected_state


def test_score_returns_required_keys() -> None:
    result = scoring.score(fixture_jsonl("reset"))
    for key in ("tc", "raw", "total", "st", "sigs",
                "comp_raw", "comp_total", "comp_grade", "comp_sigs"):
        assert key in result, f"missing key {key}"
