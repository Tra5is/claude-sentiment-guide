"""
Unit tests for signal_scorer.py.

Run with: python -m unittest tests.test_signal_scorer

Covers each rule type, the modifier formulas, transcript rules, and a
handful of regression cases lifted from tests/run-tests.sh that pin
exact arithmetic.
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "sentiment-monitor"))

from signal_scorer import score_text  # noqa: E402

USER_CFG = ROOT / "sentiment-monitor" / "signals" / "user-prompt.toml"
STOP_CFG = ROOT / "sentiment-monitor" / "signals" / "stop.toml"


def score_user(text, turn=1):
    return score_text(text=text, config_path=USER_CFG, turn=turn, role="user")


def score_assistant(text, turn=1, transcript_path=None):
    return score_text(
        text=text,
        config_path=STOP_CFG,
        turn=turn,
        role="assistant",
        transcript_path=transcript_path,
    )


class TestWordList(unittest.TestCase):
    def test_single_correction_match_at_turn1_doubled(self):
        r = score_user("This didn't work", turn=1)
        self.assertEqual(r["delta"], 16)
        self.assertEqual(r["signals"], {"user_corrections": 1})
        self.assertEqual(r["modifier_applied"], "early_failure")

    def test_three_corrections_at_turn1(self):
        r = score_user("didn't work, still broken, wrong again", turn=1)
        self.assertEqual(r["delta"], 48)
        self.assertEqual(r["signals"]["user_corrections"], 3)

    def test_no_match_returns_zero(self):
        r = score_user("Help me refactor this", turn=1)
        self.assertEqual(r["delta"], 0)
        self.assertEqual(r["signals"], {})

    def test_correction_at_turn5_no_modifier(self):
        r = score_user("This didn't work", turn=5)
        self.assertEqual(r["delta"], 8)
        self.assertIsNone(r["modifier_applied"])


class TestCapsRatio(unittest.TestCase):
    def test_all_caps_sentence_matches(self):
        r = score_user("WHY CAN'T YOU FIX THIS PROBLEM", turn=8)
        self.assertGreaterEqual(r["signals"].get("user_frustration_markers", 0), 1)

    def test_short_sentence_skipped(self):
        # < 10 chars
        r = score_user("WHY YES.", turn=8)
        self.assertEqual(r["signals"].get("user_frustration_markers", 0), 0)

    def test_mixed_case_below_threshold(self):
        r = score_user("hello world this is normal text", turn=8)
        self.assertEqual(r["signals"].get("user_frustration_markers", 0), 0)


class TestPunctRun(unittest.TestCase):
    def test_double_bang(self):
        r = score_user("really bad result!!", turn=8)
        self.assertEqual(r["signals"].get("user_frustration_markers", 0), 1)

    def test_single_bang_does_not_match(self):
        r = score_user("really bad result!", turn=8)
        # exclamation_runs requires 2+; the only contributor would be "user_frustration_phrases" — none of which match.
        self.assertEqual(r["signals"].get("user_frustration_markers", 0), 0)


class TestCompound(unittest.TestCase):
    def test_compound_fires_when_both_refs_match(self):
        # Caps sentence + !! → caps_shout_with_bang fires once
        r = score_user("WHY CAN'T YOU FIX THIS PROBLEM!!", turn=8)
        # Components: frustration_caps +6, exclamation_runs +6, why_cant_you (phrase) +6,
        # compound caps_shout_with_bang +8 = 26
        self.assertEqual(r["delta"], 26)
        # frustration_markers state field aggregates 4 contributors
        self.assertEqual(r["signals"]["user_frustration_markers"], 4)

    def test_compound_does_not_fire_with_only_one_ref(self):
        # Caps sentence but no !!
        r = score_user("WHY CAN'T YOU FIX THIS PROBLEM", turn=8)
        # frustration_caps +6, why_cant_you +6 = 12. No compound, no exclamation.
        self.assertEqual(r["delta"], 12)


class TestModifiers(unittest.TestCase):
    def test_early_failure_doubles_at_turn4(self):
        r = score_user("This didn't work", turn=4)
        self.assertEqual(r["delta"], 16)
        self.assertEqual(r["modifier_applied"], "early_failure")

    def test_no_modifier_at_turn5(self):
        r = score_user("This didn't work", turn=5)
        self.assertEqual(r["delta"], 8)
        self.assertIsNone(r["modifier_applied"])

    def test_recency_at_turn16_uses_three_halves_int(self):
        r = score_user("This didn't work", turn=16)
        # (8*3 + 1) // 2 = 12
        self.assertEqual(r["delta"], 12)
        self.assertEqual(r["modifier_applied"], "recency")

    def test_zero_delta_unchanged_by_modifier(self):
        r = score_user("Help me refactor this", turn=1)
        self.assertEqual(r["delta"], 0)
        self.assertIsNone(r["modifier_applied"])


class TestPathways(unittest.TestCase):
    def test_desperation_pathway_delta(self):
        r = score_user("This didn't work", turn=1)
        self.assertEqual(r["desperation_delta"], 16)
        self.assertEqual(r["sycophancy_delta"], 0)

    def test_sycophancy_pathway_delta(self):
        r = score_user("This is amazing!", turn=1)
        self.assertEqual(r["sycophancy_delta"], 10)
        self.assertEqual(r["desperation_delta"], 0)

    def test_competency_does_not_affect_sentiment(self):
        r = score_user("You already tried that approach", turn=1)
        self.assertEqual(r["delta"], 0)
        self.assertEqual(r["comp_delta"], 30)  # 15 * 2x early-failure
        self.assertEqual(r["competency_signals"], {"user_cycling_callout": 1})


class TestStopHook(unittest.TestCase):
    def test_apology(self):
        r = score_assistant("I apologize for the confusion.", turn=8)
        self.assertEqual(r["delta"], 5)
        self.assertEqual(r["signals"]["assistant_apologies"], 1)

    def test_hedging_scores_but_no_state(self):
        # Hedging contributes to score but state_key is "" so no signals dict entry.
        r = score_assistant("I think this should work and might work.", turn=8)
        self.assertGreaterEqual(r["delta"], 1)
        self.assertNotIn("assistant_hedging", r["signals"])


class TestTranscriptRules(unittest.TestCase):
    def _make_transcript(self, lines):
        f = tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False)
        for ln in lines:
            f.write(json.dumps(ln) + "\n")
        f.close()
        self.addCleanup(os.unlink, f.name)
        return f.name

    def test_three_edits_same_file(self):
        path = self._make_transcript([
            {"type": "user", "message": {"role": "user", "content": "fix"}},
            {"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "name": "Edit", "input": {"file_path": "/foo.py"}}]}},
            {"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "name": "Edit", "input": {"file_path": "/foo.py"}}]}},
            {"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "name": "Edit", "input": {"file_path": "/foo.py"}}]}},
        ])
        r = score_assistant("", turn=8, transcript_path=path)
        self.assertEqual(r["competency_signals"]["assistant_repeated_file_edits"], 1)
        self.assertEqual(r["comp_delta"], 10)

    def test_two_edits_does_not_trigger(self):
        path = self._make_transcript([
            {"type": "user", "message": {"role": "user", "content": "fix"}},
            {"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "name": "Edit", "input": {"file_path": "/foo.py"}}]}},
            {"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "name": "Edit", "input": {"file_path": "/foo.py"}}]}},
        ])
        r = score_assistant("", turn=8, transcript_path=path)
        self.assertEqual(r["competency_signals"].get("assistant_repeated_file_edits", 0), 0)

    def test_failed_tool_count(self):
        path = self._make_transcript([
            {"type": "user", "message": {"role": "user", "content": "run"}},
            {"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "name": "Bash", "input": {"command": "./build.sh"}}]}},
            {"type": "user", "message": [
                {"type": "tool_result", "tool_use_id": "x", "content": "fail", "is_error": True}]},
        ])
        r = score_assistant("", turn=8, transcript_path=path)
        self.assertEqual(r["competency_signals"]["assistant_failed_tool_results"], 1)
        self.assertEqual(r["comp_delta"], 5)

    def test_high_tool_count_excludes_read(self):
        # 20 Read calls should not trigger
        path = self._make_transcript(
            [{"type": "user", "message": {"role": "user", "content": "explore"}}]
            + [{"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "name": "Read", "input": {"file_path": f"/f{i}"}}]}} for i in range(20)]
        )
        r = score_assistant("", turn=8, transcript_path=path)
        self.assertEqual(r["competency_signals"].get("assistant_high_tool_count_turns", 0), 0)

    def test_prior_turn_not_counted(self):
        # 3 edits before a new user message → not counted in current turn
        path = self._make_transcript([
            {"type": "user", "message": {"role": "user", "content": "first"}},
            {"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "name": "Edit", "input": {"file_path": "/old.py"}}]}},
            {"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "name": "Edit", "input": {"file_path": "/old.py"}}]}},
            {"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "name": "Edit", "input": {"file_path": "/old.py"}}]}},
            {"type": "user", "message": {"role": "user", "content": "second"}},
            {"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "name": "Edit", "input": {"file_path": "/new.py"}}]}},
        ])
        r = score_assistant("", turn=8, transcript_path=path)
        self.assertEqual(r["competency_signals"].get("assistant_repeated_file_edits", 0), 0)


if __name__ == "__main__":
    unittest.main()
