"""Visible release and runtime pins; source-only, no device/config access."""
from pathlib import Path
import json
import unittest

ROOT=Path(__file__).resolve().parents[1]
APP=ROOT/'app'
VERSION='1.0.5-desktop-ui.10.2-terrainfix.30'

class DesktopRuntimeVersionTests(unittest.TestCase):
    def test_current_runtime_and_visible_client_release_agree(self):
        cfg=json.loads((APP/'config/experimental-hop-trial.runtime.json').read_text(encoding='utf-8'))
        html=(APP/'web/desktop.html').read_text(encoding='utf-8')
        self.assertEqual(cfg['clientRelease'],VERSION)
        self.assertIn('>'+VERSION+'</p>',html)
        self.assertIn('小光 · 桌面 · '+VERSION+'</title>',html)
        self.assertEqual(cfg['hopV20']['codecSHA256'],'0b18ecc44e873f6caa181e6bc49f14b7e07058888523e47db52a14b32077a7ed')

if __name__=='__main__':unittest.main()
