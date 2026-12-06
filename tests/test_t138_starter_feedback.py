"""Offline starter status contract. Only a local account-reader interface is mocked."""
import importlib.util
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

APP = Path(__file__).resolve().parents[1] / 'app'
sys.path.insert(0, str(APP))
# In the deliverable only changed files are present; use original dependencies
# without replacing the already-imported patched download module in discovery.
if not (APP / 'xg_paths.py').exists():
    base = APP.parents[2] / 'input/client/app'
    sys.path.insert(1, str(base))
    import xg_gamedata
    xg_gamedata.__path__ = list(dict.fromkeys([str(APP / 'xg_gamedata'),
                                               *xg_gamedata.__path__, str(base / 'xg_gamedata')]))
spec = importlib.util.spec_from_file_location('_t138_starter_fixture', APP / 'launcher/starter_setup.py')
ui = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, {'xg_account': Mock()}):
    spec.loader.exec_module(ui)


class StarterFeedback(unittest.TestCase):
    def setUp(self):
        self.acct = ('fixture', '10000000-0000-4000-8000-000000000001')
        guard = patch.multiple(ui, _task={}, _offer=None, _plan_job={}, _cancel=None)
        guard.start()
        self.addCleanup(guard.stop)

    def test_singleflight_preview_and_ticket_visibility(self):
        with patch.object(ui.threading, 'Thread') as thread, patch.object(ui, 'plan', return_value={'approval':'once'}) as plan:
            first = ui.background_plan()
            second = ui.background_plan()
            self.assertEqual(first['planId'], second['planId'])
            self.assertNotIn('approval', first)
            self.assertFalse(ui.background_plan('wrong')['ok'])
            thread.assert_called_once()
            run = thread.call_args.kwargs
            run['target'](*run['args'])
            self.assertEqual({'approval':'once'}, ui.background_plan(first['planId']))
            plan.assert_called_once()

    def test_worker_exception_does_not_escape_or_leave_running(self):
        with patch.object(ui.bootstrap, 'migrate_all', side_effect=IndexError("secret-not-for-ui")):
            ui._run(self.acct, (self.acct,), 'fixture', threading.Event())
        self.assertEqual(ui.state()['code'], 'starter_install')
        self.assertFalse(ui.state()['running'])
        self.assertNotIn('secret-not-for-ui', str(ui.state()))

    def test_rate_excludes_cached_prefix_decays_on_stall_and_reports_reconnect(self):
        class Store:
            def plan(self, **kw):
                return {'total': 100000, 'key':'fixture', 'count':1, 'build':'demo'}

            def execute(store, key, *, progress, transfer_event, **kw):
                def ev(phase, wire, reason='', wait=0):
                    transfer_event(dict(phase=phase, pack='map-sample', label='示例', attempt=1,
                                        reason=reason, retryIn=wait, wireBytes=wire))
                ev('download', 0)
                progress('示例', 60000, 100000)
                self.assertEqual(ui.state()['bytesPerSecond'], 0)
                now[0] += 1
                ev('download', 1024)
                progress('示例', 61024, 100000)
                st = ui.state()
                self.assertEqual((st['bytes'], st['total'], st['bytesPerSecond'], st['etaSeconds']),
                                 (61024, 100000, 1024, 39))
                self.assertIn('map-sample', st['detail'])
                self.assertFalse(any(k.startswith('_') for k in st))
                now[0] += 6
                self.assertEqual(ui.state()['bytesPerSecond'], 0)
                self.assertIsNone(ui.state()['etaSeconds'])
                ev('retry', 1024, 'stall', 3)
                self.assertIn('3 秒后重连', ui.state()['detail'])
                self.assertEqual(ui.state()['elapsedSeconds'], 7)
                raise ui.pack_download.PackDownloadError('gamedata_download_stalled')

        now = [100.]
        with patch.object(ui, '_account', return_value=self.acct), patch.object(ui, 'account_snapshot',return_value=(self.acct,)), \
                patch.object(ui, '_store', return_value=Store()), patch.object(ui.time, 'monotonic', side_effect=lambda: now[0]), \
                patch.object(ui.bootstrap, 'migrate_all', side_effect=lambda *_a, **k:k['prepare']()), \
                patch.object(ui.threading, 'Thread') as thread:
            preview = ui.plan()
            self.assertTrue(ui.start(preview['approval'], True)['running'])
            call = thread.call_args.kwargs
            call['target'](*call['args'])
        self.assertEqual(ui.state()['code'], 'gamedata_download_stalled')
        self.assertIn('重试', ui.state()['message'])
        self.assertIn('保留', ui.state()['message'])
        self.assertFalse(ui.state()['running'])

    def test_partial_cleanup_waits_for_outer_commit(self):
        for commit in (False, True):
            with self.subTest(commit=commit):
                store = Mock()
                store.installed.return_value = {ui.bootstrap.PACKAGE: Path('fixture')}
                receipt = store.execute.return_value
                def migration(_root, _accts, *, prepare, **_kw):
                    prepare()
                    store.cleanup_downloads.assert_not_called()
                    self.assertTrue(store.execute.call_args.kwargs['defer_cleanup'])
                    if not commit:
                        raise ui.bootstrap.BootstrapError('bootstrap_commit')
                    return {'ok': True}
                with patch.object(ui, '_account', return_value=self.acct), \
                        patch.object(ui, 'account_snapshot',return_value=(self.acct,)), \
                        patch.object(ui, '_store', return_value=store), \
                        patch.object(ui.bootstrap, 'migrate_all', side_effect=migration):
                    ui._run(self.acct, (self.acct,), 'fixture', threading.Event())
                if commit:
                    store.cleanup_downloads.assert_called_once_with(receipt)
                else:
                    store.cleanup_downloads.assert_not_called()
                self.assertEqual(ui.state()['ok'], commit)

    def test_posix_lock_honors_explicit_timeout_even_on_windows_fixture(self):
        import xg_lock
        fake = Mock()
        fake.LOCK_EX, fake.LOCK_NB = 2, 4
        fake.flock.side_effect = BlockingIOError()
        lock = xg_lock.FileLock('fixture', timeout=0)
        fh = Mock()
        with patch.object(xg_lock, '_fcntl', fake), patch.object(lock, '_open', side_effect=lambda:setattr(lock, '_fh', fh)):
            with self.assertRaises(TimeoutError):
                lock.acquire()
        self.assertIsNone(lock._fh)
        fh.close.assert_called_once()
        fake.flock.assert_called_once_with(fh.fileno(), 6)


if __name__ == '__main__':
    unittest.main()
