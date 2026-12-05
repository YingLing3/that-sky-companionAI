"""Offline regressions for mandatory consent and truthful download feedback."""
import json
import os
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ResourceFeedbackTests(unittest.TestCase):
    def test_frontend_models_and_live_refresh_rendering(self):
        node = os.environ.get("XG_TEST_NODE") or str(ROOT / "runtime/node/node.exe")
        command = [node, str(ROOT / "tests/resource_feedback_scenarios.cjs")]
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr[-3500:])
        summary = json.loads(result.stdout)
        self.assertGreaterEqual(summary["passed"], 14)
        self.assertEqual(summary["failed"], 0)


if __name__ == "__main__":
    unittest.main()
