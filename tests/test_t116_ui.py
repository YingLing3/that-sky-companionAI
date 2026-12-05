"""Desktop T116 menu, without a WebView, local server, or live input."""
from html.parser import HTMLParser
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ActionControls(HTMLParser):
    def __init__(self):
        super().__init__()
        self.actions = False
        self.links = []
        self.menus = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "section" and "action-panel" in attrs.get("class", "").split():
            self.actions = True
        if tag == "a" and attrs.get("href") == "/special-actions":
            self.links.append(self.actions)
        if tag == "details" and attrs.get("id") == "desktop-sit-menu":
            self.menus.append(self.actions)

    def handle_endtag(self, tag):
        if tag == "section":
            self.actions = False


class DesktopT116Tests(unittest.TestCase):
    def test_unique_entry_and_menu_in_existing_action_section(self):
        parser = ActionControls()
        parser.feed((ROOT / "app/web/desktop.html").read_text(encoding="utf-8"))
        self.assertEqual(parser.links, [True])
        self.assertEqual(parser.menus, [True])

    def run_scenario(self, name):
        proc = subprocess.run(
            [str(ROOT / "runtime/node/node.exe"),
             str(ROOT / "tests/fixtures/t116_desktop.cjs"), name],
            cwd=ROOT, capture_output=True, encoding="utf-8", timeout=15)
        self.assertEqual(proc.returncode, 0, proc.stderr[-3000:])
        self.assertEqual(proc.stdout.strip(), name + " OK")

    def test_lazy_loading_reads_levels_icon_and_queues_selected_level(self):
        self.run_scenario("levels")

    def test_disabled_menu_does_not_submit(self):
        self.run_scenario("disabled")

    def test_failed_fetch_and_failed_submit_do_not_report_success(self):
        self.run_scenario("failure")


if __name__ == "__main__":
    unittest.main()
