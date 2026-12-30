"""The wizard controller can be exercised offline; no service or game calls."""
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path[:0] = [str(APP), str(APP / "bot"), str(APP / "launcher")]

import starter_setup as setup


class StarterSetupTests(unittest.TestCase):
    def setUp(self):
        self.user = ("synthetic-1", "10000000-0000-4000-8000-000000000001")
        self.store = Mock()
        self.store.plan.return_value = {"key": "approved-plan", "total": 42, "count": 2, "build": "demo"}
        self.store.execute.return_value = {}
        self.store.installed.return_value = {"data-bootstrap": Path("fixture")}
        self.guard = patch.multiple(setup, _offer=None, _task={}, _cancel=None)
        self.guard.start()
        self.addCleanup(self.guard.stop)
        def replace(module, name, result=None):
            mock = patch.object(module, name, return_value=result)
            self.addCleanup(mock.stop)
            return mock.start()
        self.owner = replace(setup, "_account", self.user)
        self.auth = replace(setup, "_store", self.store)
        self.snapshot = replace(setup, "account_snapshot", (self.user,))
        self.install = replace(setup.bootstrap, "migrate_all")
        self.install.side_effect = self._install
        self.complete = replace(setup, "terrain_complete", False)
        self.generation = replace(setup.bootstrap, "pack_generation", "active-index")
        self.verified = replace(setup.bootstrap, "ready_for_pack", True)
        replace(setup.xg_account, "cache_clear")

    def _install(self, data, accounts, *, prepare, can_commit, progress):
        packs = prepare()
        self.assertEqual(packs, self.store.installed.return_value)
        self.assertTrue(can_commit())
        progress(len(accounts), len(accounts))
        return {"ok": True, "state": "bound", "accountCount": len(accounts)}

    def test_existing_recording_requires_download_confirmation(self):
        with patch.object(setup.bootstrap, "is_bound", return_value=False):
            offer = setup.plan()
            self.assertEqual(offer["accountCount"], 1)
            self.assertEqual(offer["bytes"], 42)
            self.assertFalse(offer.get("existing", False))
        self.store.execute.assert_not_called()
        self.install.assert_not_called()

    def test_bound_account_must_finish_all_terrain_before_online(self):
        row = {"id": self.user[0], "user_uuid": self.user[1]}
        with patch.object(setup.xg_account, "account_by_id", return_value=row), \
                patch.object(setup.bootstrap, "is_bound", return_value=True) as bound:
            self.assertTrue(setup.blocks_online(self.user[0]))
            self.assertEqual(setup.plan()["bytes"], 42)          # 还能继续下载
            self.complete.return_value = True
            self.assertFalse(setup.blocks_online(self.user[0]))
            self.store.plan.return_value.update(total=0, count=0)
            self.verified.return_value = False
            self.assertIn("approval", setup.plan())  # Pre-existing receipts need verification.
            self.verified.return_value = True
            self.assertTrue(setup.plan()["existing"])
            bound.return_value = False; self.complete.return_value = False
            self.assertTrue(setup.blocks_online(self.user[0]))  # 还在用老录图的号要先换成下载的数据

    def test_size_and_confirmation_are_bound_to_account_and_single_use(self):
        plan = setup.plan()
        self.assertEqual(plan["bytes"], 42)
        self.assertFalse(setup.start(plan["approval"], False)["ok"])
        other = ("synthetic-2", "10000000-0000-4000-8000-000000000002")
        self.owner.return_value = other
        self.assertFalse(setup.start(plan["approval"], True)["ok"])
        self.store.execute.assert_not_called()
        self.owner.return_value = self.user
        with patch.object(setup.threading, "Thread") as thread:
            self.assertTrue(setup.start(plan["approval"], True)["running"])
            worker, args = thread.call_args.kwargs["target"], thread.call_args.kwargs["args"]
        worker(*args)
        self.assertEqual(setup.state()["state"], "bound")
        self.assertFalse(setup.start(plan["approval"], True)["ok"])
        self.assertEqual(self.install.call_args.args, (setup.xg_paths.DATA, (self.user,)))
        self.store.installed.assert_called_once_with(purpose="online", expected_build="433999")

    def test_cancel_keeps_account_untouched(self):
        plan = setup.plan()
        with patch.object(setup.threading, "Thread") as thread:
            setup.start(plan["approval"], True)
            worker, args = thread.call_args.kwargs["target"], thread.call_args.kwargs["args"]
        self.store.execute.side_effect = lambda *a, **k: {} if k["cancelled"]() else self.fail("not cancelled")
        self.assertTrue(setup.cancel()["ok"])
        self.assertIsInstance(args[-1], threading.Event)
        worker(*args)
        self.assertEqual(setup.state()["code"], "gamedata_cancelled")
        # No account verification occurs: prepare raises before giving the transaction any packs.
        self.assertNotIn("accountsDone", setup.state())

    def test_batch_approval_invalidated_when_a_second_account_is_added(self):
        other = ("synthetic-2", "10000000-0000-4000-8000-000000000002")
        offer = setup.plan()
        self.snapshot.return_value = (self.user, other)
        self.assertFalse(setup.start(offer["approval"], True)["ok"])
        self.store.execute.assert_not_called()
        second = setup.plan()
        self.assertEqual(second["accountCount"], 2)
        with patch.object(setup.threading, "Thread") as thread:
            self.assertTrue(setup.start(second["approval"], True)["running"])
            self.assertTrue(setup.busy(other[0]))
            worker, args = thread.call_args.kwargs["target"], thread.call_args.kwargs["args"]
        worker(*args)
        self.assertEqual(self.install.call_args.args, (setup.xg_paths.DATA, (self.user, other)))
        self.assertEqual(setup.state()["accountCount"], 2)


if __name__ == "__main__":
    unittest.main()
