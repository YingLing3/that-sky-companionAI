"""Syntax regressions for surviving local UI assets."""
from pathlib import Path
import subprocess
import unittest

ROOT=Path(__file__).resolve().parents[1]
NODE=ROOT/'runtime/node/node.exe'

class CleanupAsyncUiTests(unittest.TestCase):
    def test_changed_javascript_parses(self):
        for name in ('desktop.js','wizard.js','xiaoguang.js','w4b.js','service_account.js'):
            with self.subTest(name=name):
                r=subprocess.run([str(NODE),'--check',str(ROOT/'app/web'/name)],capture_output=True,text=True,encoding='utf-8',timeout=20)
                self.assertEqual(r.returncode,0,r.stderr[-5000:])

if __name__=='__main__':unittest.main()
