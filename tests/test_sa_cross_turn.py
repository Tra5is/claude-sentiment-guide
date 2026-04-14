"""Verify sa.py reconstructs turn-level data for cross-turn analysis."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sa import analyze

class TestSaCrossTurn(unittest.TestCase):
    def _make_conversation(self, entries):
        f = tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False, dir=tempfile.gettempdir())
        for entry in entries:
            f.write(json.dumps(entry) + "\n")
        f.close()
        self.addCleanup(os.unlink, f.name)
        return f.name

    def test_repeated_edits_across_turns_detected(self):
        """3 turns editing the same file with bash failures should trigger cross-turn signal."""
        entries = []
        for i in range(3):
            entries.append({"type": "user", "message": {"role": "user", "content": f"fix attempt {i}"}})
            entries.append({"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "text", "text": "Let me fix that."},
                {"type": "tool_use", "id": f"edit{i}", "name": "Edit", "input": {"file_path": "/app.py"}},
            ]}})
            entries.append({"type": "user", "message": [
                {"type": "tool_result", "tool_use_id": f"edit{i}", "content": "ok", "is_error": False},
            ]})
            entries.append({"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "id": f"bash{i}", "name": "Bash", "input": {"command": "pytest tests/"}},
            ]}})
            entries.append({"type": "user", "message": [
                {"type": "tool_result", "tool_use_id": f"bash{i}", "content": "FAILED", "is_error": True},
            ]})
        fp = self._make_conversation(entries)
        result = analyze(fp)
        self.assertGreater(result["comp_total"], 0)

if __name__ == "__main__":
    unittest.main()
