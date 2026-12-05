"""Passive automatic cleanup feedback is the only visible cleanup feature."""
from pathlib import Path
import unittest

WEB = Path(__file__).resolve().parents[1] / "app/web"


class ResetCleanupUITests(unittest.TestCase):
    def test_cleanup_is_passive_and_old_maintenance_controls_are_absent(self):
        wizard = (WEB / "wizard.html").read_text(encoding="utf-8")
        desktop = (WEB / "desktop.js").read_text(encoding="utf-8")
        self.assertIn("wz-cleanup-freed", wizard)
        self.assertIn("resource-cleanup-freed", desktop)
        for name in ("wizard.html", "wizard.js", "desktop.html", "desktop.js", "xiaoguang.html"):
            with self.subTest(name=name):
                source = (WEB / name).read_text(encoding="utf-8")
                self.assertNotRegex(source, r"reset_cleanup|wizard/cleanup|wz-cleanup-host|遇境录制登记|补生成道具形状")


if __name__ == "__main__":
    unittest.main()
