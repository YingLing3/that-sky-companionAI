"""下载的开局数据只有词表、没有 .py：违规词检测也必须生效。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "app/bot"), str(ROOT / "app/launcher")]
import owner_title
import textcheck

COUNTS = textcheck.EXPECTED_RULE_COUNTS


class DownloadedRulesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="title-rules-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for p in (patch.object(textcheck.xg_paths, "DATA", self.root),
                  patch.object(textcheck.xg_paths, "GAME_DIR", self.root / "game/v"),
                  patch.object(textcheck, "_engine", None),
                  patch.object(textcheck, "RULES", textcheck.RULES),
                  patch.object(owner_title, "FILE", self.root / "control/owner_title")):
            p.start()
            self.addCleanup(p.stop)

    def install(self):
        rules = self.root / "ref/textrules"
        rules.mkdir(parents=True)
        (rules / "t2s.json").write_text("{}", encoding="utf-8")
        # 汉字在匹配前会 +1 码位：用“测试”的规范化结果写规则。
        blocked = "".join(chr(ord(c) + 1) for c in "测试")
        rows = [{"group": g, "id": f"{g}-{i}", "compileOptions": "00000000",
                 "engine_pattern": blocked if (g, i) == ("shield", 0) else f"__{g}_{i}__"}
                for g, n in COUNTS.items() for i in range(n)]
        (rules / "cached_patterns.jsonl").write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")

    def test_data_only_rules_are_enforced(self):
        self.install()
        textcheck.engine().require_ready()
        self.assertFalse(owner_title.set_title("测试")[0])
        self.assertFalse(owner_title.FILE.exists())
        self.assertEqual(owner_title.set_title("姐姐"), (True, "已改为“姐姐”"))

    def test_known_blocked_title_without_rules(self):
        self.assertFalse(owner_title.set_title("主人")[0])
        ok, why = owner_title.set_title("姐姐")
        self.assertTrue(ok)
        self.assertIn("没有检查违规词", why)

    def test_saved_blocked_title_is_not_used(self):
        owner_title.FILE.parent.mkdir(parents=True)
        owner_title.FILE.write_text("主人", encoding="utf-8")
        self.assertEqual(owner_title.get(), owner_title.DEFAULT)


class RunnerImportOrderTests(unittest.TestCase):
    def test_runner_loads_before_starter_terrain(self):
        # 开局地形会导入 qfsky；必须先让 long_runner 把带路覆盖层放到最前。
        source = (ROOT / "app/bot/experimental_ground_entry.py").read_text(encoding="utf-8")
        body = source[source.index("def main("):]
        self.assertLess(body.index("from bot import long_runner"), body.index("import try_starter"))


if __name__ == "__main__":
    unittest.main()
