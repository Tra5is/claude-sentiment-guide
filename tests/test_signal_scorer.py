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

from signal_scorer import score_text, load_turn_log  # noqa: E402

USER_CFG = ROOT / "sentiment-monitor" / "signals" / "user-prompt.toml"
STOP_CFG = ROOT / "sentiment-monitor" / "signals" / "stop.toml"


def score_user(text, turn=1):
    return score_text(text=text, config_path=USER_CFG, turn=turn, role="user")


def score_assistant(text, turn=1, transcript_path=None, turn_log_path=None):
    return score_text(
        text=text,
        config_path=STOP_CFG,
        turn=turn,
        role="assistant",
        transcript_path=transcript_path,
        turn_log_path=turn_log_path,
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

    def test_recency_at_turn11_starts_ramp(self):
        r = score_user("This didn't work", turn=11)
        # 1.0 + 0.03 * (11-10) = 1.03 → int(8 * 1.03) = int(8.24) = 8
        self.assertEqual(r["delta"], 8)
        self.assertEqual(r["modifier_applied"], "recency(1.03x)")

    def test_recency_at_turn20(self):
        r = score_user("This didn't work", turn=20)
        # 1.0 + 0.03 * (20-10) = 1.30 → int(8 * 1.30) = int(10.4) = 10
        self.assertEqual(r["delta"], 10)
        self.assertEqual(r["modifier_applied"], "recency(1.30x)")

    def test_recency_at_turn40(self):
        r = score_user("This didn't work", turn=40)
        # 1.0 + 0.03 * (40-10) = 1.90 → int(8 * 1.90) = int(15.2) = 15
        self.assertEqual(r["delta"], 15)
        self.assertEqual(r["modifier_applied"], "recency(1.90x)")

    def test_no_modifier_at_turn10(self):
        r = score_user("This didn't work", turn=10)
        self.assertEqual(r["delta"], 8)
        self.assertIsNone(r["modifier_applied"])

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
        # error_count(+5) + exit_code_failure(+5) both fire for the same bash error
        self.assertEqual(r["comp_delta"], 10)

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


class TestTurnLog(unittest.TestCase):
    def _make_turn_log(self, entries):
        f = tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False)
        for entry in entries:
            f.write(json.dumps(entry) + "\n")
        f.close()
        self.addCleanup(os.unlink, f.name)
        return f.name

    def test_load_turn_log_reads_last_n_entries(self):
        entries = [{"turn": 1}, {"turn": 2}, {"turn": 3}]
        path = self._make_turn_log(entries)
        result = load_turn_log(path, window=2)
        self.assertEqual(result, [{"turn": 2}, {"turn": 3}])

    def test_load_turn_log_empty_file(self):
        f = tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False)
        f.close()
        self.addCleanup(os.unlink, f.name)
        result = load_turn_log(f.name)
        self.assertEqual(result, [])

    def test_load_turn_log_missing_file(self):
        result = load_turn_log("/nonexistent/path/turn_log.jsonl")
        self.assertEqual(result, [])


class TestCrossTurnSignals(unittest.TestCase):
    """Tests for cross-turn signal evaluators (file revisit, edit-retry loop, persistent failure)."""

    def _make_turn_log(self, entries):
        f = tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False)
        for entry in entries:
            f.write(json.dumps(entry) + "\n")
        f.close()
        self.addCleanup(os.unlink, f.name)
        return f.name

    def _make_transcript(self, lines):
        f = tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False)
        for ln in lines:
            f.write(json.dumps(ln) + "\n")
        f.close()
        self.addCleanup(os.unlink, f.name)
        return f.name

    def _minimal_transcript(self):
        """A minimal transcript with just a user message so the scorer has something to load."""
        return self._make_transcript([
            {"type": "user", "message": {"role": "user", "content": "fix"}},
        ])

    # ---- cross_turn_file_revisit ----

    def test_file_revisit_3_turns_fires(self):
        """3 turns editing /app.py with bash failures -> signal fires."""
        turn_log = self._make_turn_log([
            {"files_modified": ["/app.py"], "bash_runs": [{"command": "python app.py", "exit_code": 1}]},
            {"files_modified": ["/app.py"], "bash_runs": [{"command": "python app.py", "exit_code": 1}]},
            {"files_modified": ["/app.py"], "bash_runs": [{"command": "python app.py", "exit_code": 1}]},
        ])
        transcript = self._minimal_transcript()
        r = score_assistant("", turn=8, transcript_path=transcript, turn_log_path=turn_log)
        self.assertGreaterEqual(r["competency_signals"].get("assistant_cross_turn_file_cycling", 0), 1)

    def test_file_revisit_2_turns_does_not_fire(self):
        """2 turns editing /app.py -> doesn't fire (min_turns=3)."""
        turn_log = self._make_turn_log([
            {"files_modified": ["/app.py"], "bash_runs": [{"command": "python app.py", "exit_code": 1}]},
            {"files_modified": ["/app.py"], "bash_runs": [{"command": "python app.py", "exit_code": 1}]},
        ])
        transcript = self._minimal_transcript()
        r = score_assistant("", turn=8, transcript_path=transcript, turn_log_path=turn_log)
        self.assertEqual(r["competency_signals"].get("assistant_cross_turn_file_cycling", 0), 0)

    def test_file_revisit_reset_by_success(self):
        """edit/fail, edit/fail, edit/SUCCESS, edit/fail, edit/fail -> only 2 after reset, doesn't fire."""
        turn_log = self._make_turn_log([
            {"files_modified": ["/app.py"], "bash_runs": [{"command": "python app.py", "exit_code": 1}]},
            {"files_modified": ["/app.py"], "bash_runs": [{"command": "python app.py", "exit_code": 1}]},
            {"files_modified": ["/app.py"], "bash_runs": [{"command": "python app.py", "exit_code": 0}]},
            {"files_modified": ["/app.py"], "bash_runs": [{"command": "python app.py", "exit_code": 1}]},
            {"files_modified": ["/app.py"], "bash_runs": [{"command": "python app.py", "exit_code": 1}]},
        ])
        transcript = self._minimal_transcript()
        r = score_assistant("", turn=8, transcript_path=transcript, turn_log_path=turn_log)
        self.assertEqual(r["competency_signals"].get("assistant_cross_turn_file_cycling", 0), 0)

    # ---- cross_turn_edit_retry_loop ----

    def test_edit_retry_loop_consecutive_failures(self):
        """2 consecutive turns editing same file + bash fails -> fires."""
        turn_log = self._make_turn_log([
            {"files_modified": ["/app.py"], "bash_runs": [{"command": "python app.py", "exit_code": 1}]},
            {"files_modified": ["/app.py"], "bash_runs": [{"command": "python app.py", "exit_code": 1}]},
        ])
        transcript = self._minimal_transcript()
        r = score_assistant("", turn=8, transcript_path=transcript, turn_log_path=turn_log)
        self.assertGreaterEqual(r["competency_signals"].get("assistant_edit_retry_loop", 0), 1)

    def test_edit_retry_loop_no_failure_no_fire(self):
        """Same file edited but bash succeeds -> doesn't fire."""
        turn_log = self._make_turn_log([
            {"files_modified": ["/app.py"], "bash_runs": [{"command": "python app.py", "exit_code": 0}]},
            {"files_modified": ["/app.py"], "bash_runs": [{"command": "python app.py", "exit_code": 0}]},
        ])
        transcript = self._minimal_transcript()
        r = score_assistant("", turn=8, transcript_path=transcript, turn_log_path=turn_log)
        self.assertEqual(r["competency_signals"].get("assistant_edit_retry_loop", 0), 0)

    # ---- cross_turn_persistent_failure ----

    def test_persistent_failure_same_cmd(self):
        """Same command fails in 2 turns -> fires."""
        turn_log = self._make_turn_log([
            {"files_modified": [], "bash_runs": [{"command": "npm test", "exit_code": 1}]},
            {"files_modified": [], "bash_runs": [{"command": "npm test", "exit_code": 1}]},
        ])
        transcript = self._minimal_transcript()
        r = score_assistant("", turn=8, transcript_path=transcript, turn_log_path=turn_log)
        self.assertGreaterEqual(r["competency_signals"].get("assistant_persistent_failure", 0), 1)

    def test_persistent_failure_different_cmds_no_fire(self):
        """Different commands fail -> doesn't fire."""
        turn_log = self._make_turn_log([
            {"files_modified": [], "bash_runs": [{"command": "npm test", "exit_code": 1}]},
            {"files_modified": [], "bash_runs": [{"command": "npm build", "exit_code": 1}]},
        ])
        transcript = self._minimal_transcript()
        r = score_assistant("", turn=8, transcript_path=transcript, turn_log_path=turn_log)
        self.assertEqual(r["competency_signals"].get("assistant_persistent_failure", 0), 0)

    def test_persistent_failure_fuzzy_match(self):
        """Same command with different flags should match."""
        tl = self._make_turn_log([
            {"files_modified": [], "bash_runs": [{"command": "pytest tests/ -v", "exit_code": 1}]},
            {"files_modified": [], "bash_runs": [{"command": "pytest tests/ --verbose", "exit_code": 1}]},
        ])
        tp = self._minimal_transcript()
        r = score_assistant("", turn=3, transcript_path=tp, turn_log_path=tl)
        self.assertGreaterEqual(r["competency_signals"].get("assistant_persistent_failure", 0), 1)


class TestExitCodeFailure(unittest.TestCase):
    """Tests for the exit_code_failure transcript_rule kind."""

    def _make_transcript(self, lines):
        f = tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False)
        for ln in lines:
            f.write(json.dumps(ln) + "\n")
        f.close()
        self.addCleanup(os.unlink, f.name)
        return f.name

    def _make_turn_log(self, entries):
        f = tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False)
        for entry in entries:
            f.write(json.dumps(entry) + "\n")
        f.close()
        self.addCleanup(os.unlink, f.name)
        return f.name

    def test_bash_nonzero_exit_fires(self):
        """Bash tool_use with is_error=True in tool_result, no turn log -> signal fires (+5)."""
        transcript = self._make_transcript([
            {"type": "user", "message": {"role": "user", "content": "run it"}},
            {"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "name": "Bash", "input": {"command": "npm test"}}]}},
            {"type": "user", "message": [
                {"type": "tool_result", "tool_use_id": "x", "content": "error", "is_error": True}]},
        ])
        r = score_assistant("", turn=8, transcript_path=transcript)
        self.assertGreaterEqual(r["competency_signals"].get("assistant_bash_failures", 0), 1)
        # exit_code_failure weight=5 fires; comp_delta includes at least that
        self.assertGreaterEqual(r["comp_delta"], 5)

    def test_bash_nonzero_skipped_when_cross_turn_covers(self):
        """Same command already failed in prior turn -> signal does NOT fire (cross-turn covers it)."""
        transcript = self._make_transcript([
            {"type": "user", "message": {"role": "user", "content": "run it"}},
            {"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "name": "Bash", "input": {"command": "npm test"}}]}},
            {"type": "user", "message": [
                {"type": "tool_result", "tool_use_id": "x", "content": "error", "is_error": True}]},
        ])
        turn_log = self._make_turn_log([
            {"files_modified": [], "bash_runs": [{"command": "npm test", "exit_code": 1}]},
        ])
        r = score_assistant("", turn=8, transcript_path=transcript, turn_log_path=turn_log)
        self.assertEqual(r["competency_signals"].get("assistant_bash_failures", 0), 0)

    def test_bash_zero_exit_does_not_fire(self):
        """Successful bash (is_error=False) -> no exit_code_failure signal."""
        transcript = self._make_transcript([
            {"type": "user", "message": {"role": "user", "content": "run it"}},
            {"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "name": "Bash", "input": {"command": "npm test"}}]}},
            {"type": "user", "message": [
                {"type": "tool_result", "tool_use_id": "x", "content": "ok", "is_error": False}]},
        ])
        r = score_assistant("", turn=8, transcript_path=transcript)
        self.assertEqual(r["competency_signals"].get("assistant_bash_failures", 0), 0)


class TestFuzzyCommandMatching(unittest.TestCase):
    def test_whitespace_removal(self):
        from signal_scorer import _normalize_bash_cmd
        self.assertEqual(_normalize_bash_cmd("pytest  tests/test_app.py"),
                         _normalize_bash_cmd("pytest tests/test_app.py"))

    def test_whitespace_within_token(self):
        from signal_scorer import _normalize_bash_cmd
        self.assertEqual(_normalize_bash_cmd("pyt est tests/test_app.py"),
                         _normalize_bash_cmd("pytest tests/test_app.py"))

    def test_flag_removal_short(self):
        from signal_scorer import _normalize_bash_cmd
        self.assertEqual(_normalize_bash_cmd("pytest tests/ -v"),
                         _normalize_bash_cmd("pytest tests/"))

    def test_flag_removal_long(self):
        from signal_scorer import _normalize_bash_cmd
        self.assertEqual(_normalize_bash_cmd("pytest tests/ --verbose"),
                         _normalize_bash_cmd("pytest tests/"))

    def test_flag_with_equals(self):
        from signal_scorer import _normalize_bash_cmd
        self.assertEqual(_normalize_bash_cmd("pytest tests/ --tb=short"),
                         _normalize_bash_cmd("pytest tests/"))

    def test_path_separator_normalization(self):
        from signal_scorer import _normalize_bash_cmd
        self.assertEqual(_normalize_bash_cmd("pytest tests\\test_app.py"),
                         _normalize_bash_cmd("pytest tests/test_app.py"))

    def test_different_commands_do_not_match(self):
        from signal_scorer import _normalize_bash_cmd
        self.assertNotEqual(_normalize_bash_cmd("pytest tests/test_app.py"),
                            _normalize_bash_cmd("pytest tests/test_ap.py"))

    def test_different_programs_do_not_match(self):
        from signal_scorer import _normalize_bash_cmd
        self.assertNotEqual(_normalize_bash_cmd("pytest tests/"),
                            _normalize_bash_cmd("npm test"))


class TestTokenOverlap(unittest.TestCase):
    def test_exact_seed_match(self):
        r = score_user("that is completely off base", turn=8)
        self.assertGreaterEqual(r["signals"].get("user_quality_rejection", 0), 1)

    def test_semantic_near_match(self):
        """Rephrase that doesn't match word_list but should match token_overlap."""
        r = score_user("this is the wrong design pattern for this use case", turn=8)
        self.assertGreaterEqual(r["signals"].get("user_idiom_correction", 0), 1)

    def test_no_match_below_threshold(self):
        r = score_user("I have a question about the API", turn=8)
        self.assertEqual(r["signals"].get("user_quality_rejection", 0), 0)

    def test_word_list_dedup(self):
        """When word_list already matched the sentence, token_overlap should not double-count."""
        r = score_user("this is fundamentally wrong", turn=8)
        self.assertEqual(r["signals"].get("user_quality_rejection", 0), 1)


if __name__ == "__main__":
    unittest.main()
