"""Error codes and user-safe details for the retained resource flow (no I/O)."""
import ast
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"


def error_detail():
    spec = importlib.util.spec_from_file_location("task_error_detail", APP / "error_detail.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def starter_reply():
    path = APP / "launcher/starter_setup.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    selected = [node for node in tree.body if getattr(node, "name", None) == "_reply_error" or
                isinstance(node, ast.Assign) and any(getattr(t,"id",None) == "MESSAGES" for t in node.targets)]
    env = {}
    exec(compile(ast.Module(body=selected,type_ignores=[]), str(path), "exec"), env)
    return env["_reply_error"]


class TaskErrorTests(unittest.TestCase):
    def test_resource_integrity_failure_keeps_machine_code(self):
        result = starter_reply()("gamedata_integrity")
        self.assertEqual(result["code"], "gamedata_integrity")
        self.assertFalse(result["ok"])
        self.assertIn("校验失败", result["message"])

    def test_unknown_failure_keeps_safe_retry_and_old_data_hint(self):
        result = starter_reply()("synthetic_child_failure")
        self.assertEqual(result["code"], "synthetic_child_failure")
        self.assertFalse(result["ok"])
        self.assertIn("保留", result["message"])
        self.assertIn("重试", result["message"])

    def test_error_details_keep_cause_and_scrub_user_path(self):
        detail = error_detail().describe(ValueError("/home/fixture/private/file.bin"),code="fixture")
        self.assertEqual(detail["code"], "fixture")
        self.assertEqual(detail["type"], "ValueError")
        self.assertIn("/home/<user>/private/file.bin", detail["text"])
        self.assertNotIn("/home/fixture", detail["text"])

    def test_detail_code_survives_envelope_and_empty_errors_stay_empty(self):
        helper = error_detail()
        self.assertEqual(helper.from_result({"final":{"code":"broken","error":"synthetic"}})["code"], "broken")
        self.assertEqual(helper.from_result(None)["text"], "")


if __name__ == "__main__":
    unittest.main()
