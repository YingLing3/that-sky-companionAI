"""Headless fourth-step controller tests. The only opener, folder and installer calls are mocks."""
import importlib.util
from pathlib import Path
import sys, threading, unittest
from unittest.mock import Mock, patch

APP=Path(__file__).resolve().parents[1]/'app'
BASE=APP if (APP/'xg_paths.py').is_file() else APP.parents[2]/'input/client/app'
sys.path[:0] = [str(APP),str(BASE)]
import xg_gamedata
xg_gamedata.__path__=list(dict.fromkeys([str(APP/'xg_gamedata'), *xg_gamedata.__path__, str(BASE/'xg_gamedata')]))
def load(name,path):
    spec=importlib.util.spec_from_file_location(name,path)
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m

with patch.dict(sys.modules,{'xg_account':Mock()}):
    setup=load('_round2_setup',APP/'launcher/starter_setup.py')
with patch.dict(sys.modules,{'starter_setup':setup}):
    bundle=load('_round2_bundle',APP/'launcher/starter_bundle.py')

class Workflow(unittest.TestCase):
    def setUp(self):
        self.account=('test','10000000-0000-4000-8000-000000000001');self.accounts=(self.account,)
        self.notice=dict(sha256='a'*64,manifestSha256='b'*64,build='421629',size=101,
                         fileName='demo.zip',url='https://pan.quark.cn/s/demo?pwd=abcd')
        self.store=Mock(); self.store.installed.return_value={setup.bootstrap.PACKAGE:Path('fixture')}
        self.store.seed_bundle.return_value=dict(missing=[],mismatch=[],missingBytes=0,stale=False,
              plan=dict(key='key'),bundleManifestSha256='b'*64,bundleBuild='421629')
        self.tasks=[];self.receipt=object()
        def spawn(fn,name,*args):self.tasks.append((fn,args))
        for ctx in (patch.multiple(setup,_offer=None,_task={},_cancel=None),
                    patch.object(setup,'_account',return_value=self.account),patch.object(setup,'account_snapshot',return_value=self.accounts),
                    patch.object(setup,'_store',return_value=self.store),patch.object(setup.xg_account,'cache_clear'),
                    patch.object(bundle,'_start_bg',side_effect=spawn),patch.dict(bundle._catalog,
                       notice=self.notice,noticeAt=bundle.time.monotonic(),probeAt=bundle.time.monotonic(),
                       reading=False,checking=False,probe={},noticeError='',probeName=self.notice['fileName']),
                    patch.object(bundle.location,'inbox',return_value=Path('inbox')),
                    patch.object(bundle.location,'detect',return_value={'path':'local.zip'}),
                    patch.object(bundle.location,'deletion_receipt',return_value=self.receipt),
                    patch.object(bundle.network,'download_github',return_value=Path('local.zip')),
                    patch.object(bundle.location,'delete_bundle',return_value={'ok':True})):
            ctx.start();self.addCleanup(ctx.stop)
        def migrate(data,accounts,prepare,can_commit,progress): prepare();self.assertTrue(can_commit());return {'ok':True}
        m=patch.object(setup.bootstrap,'migrate_all',side_effect=migrate);self.migrate=m.start();self.addCleanup(m.stop)
    def run_next(self):
        fn,args=self.tasks.pop(0);fn(*args)
        return setup.state()
    def test_github_only_after_consent_and_full_manifest_match_then_auto_import(self):
        self.assertFalse(bundle.action('github',{'confirm':True,'sha256':'wrong'})['ok'])
        self.assertFalse(bundle.action('github',{'sha256':'a'*64})['ok'])
        self.assertFalse(self.tasks)
        self.assertTrue(bundle.action('github',{'confirm':True,'sha256':'a'*64})['running'])
        done=self.run_next()
        self.assertEqual(done['stage'],'done');self.assertTrue(done['ok'])
        bundle.network.download_github.assert_called_once()
        self.assertEqual(self.store.execute.call_args.kwargs['approved_network'],())
        bundle.location.delete_bundle.assert_not_called()
        self.assertFalse(bundle.action('delete',{'ticket':done['deleteId']})['ok'])
        self.assertTrue(bundle.action('delete',{'ticket':done['deleteId'],'confirm':True})['ok'])
        self.assertFalse(bundle.action('delete',{'ticket':done['deleteId'],'confirm':True})['ok'])
        bundle.location.delete_bundle.assert_called_once_with(self.receipt)
    def test_public_notice_full_manifest_mismatch_never_installs(self):
        self.store.seed_bundle.return_value['bundleManifestSha256']='b'*8+'c'*56
        bundle.action('github',dict(confirm=True,sha256=self.notice['sha256']))
        self.assertEqual(self.run_next()['code'],'bundle_manifest')
        self.migrate.assert_not_called()
    def test_old_bundle_stops_before_any_supplement_until_scoped_confirmation(self):
        self.store.seed_bundle.return_value.update(missing=['map-only'],mismatch=['map-only'],missingBytes=88,stale=True)
        self.assertTrue(bundle.action('import',{'confirm':True,'path':'ignored'})['running'])
        waiting=self.run_next()
        self.assertEqual((waiting['stage'],waiting['missing'],waiting['missingBytes']),('supplement',['map-only'],88))
        self.migrate.assert_not_called(); self.store.execute.assert_not_called()
        self.assertFalse(bundle.action('supplement',dict(confirm=True,approval='stale'))['ok'])
        self.assertTrue(bundle.action('supplement',dict(confirm=True,approval=waiting['supplementId']))['running'])
        self.assertTrue(self.run_next()['ok'])
        self.assertEqual(self.store.execute.call_args.kwargs['approved_network'],('map-only',))
        self.assertFalse(bundle.action('supplement',dict(confirm=True,approval=waiting['supplementId']))['ok'])
    def test_manual_can_import_without_notice_and_consent_remains_account_bound(self):
        bundle._catalog['notice']=None
        self.store.seed_bundle.return_value.update(missing=['one'],missingBytes=14)
        bundle.action('import',{'confirm':True}); wait=self.run_next()
        bundle.location.detect.assert_called_once_with(None)
        with patch.object(setup,'_account',return_value=('other','different')),patch.object(setup,'account_snapshot',return_value=(('other','different'),)):
            self.assertFalse(bundle.action('supplement',dict(confirm=True,approval=wait['supplementId']))['ok'])
        self.migrate.assert_not_called()
    def test_catalog_is_single_flight_and_open_takes_only_server_selected_url(self):
        with patch.object(bundle.location,'open_quark',return_value={'ok':True}) as opener:
            self.assertTrue(bundle.action('quark',{'sha256':self.notice['sha256'],'url':'ignored'})['ok'])
            opener.assert_called_once_with(self.notice['url'])
        bundle._catalog.update(notice=None,noticeAt=0,probeAt=0)
        first=bundle.catalog();second=bundle.catalog()
        self.assertTrue(first['noticeLoading'] and second['noticeLoading'])
        self.assertEqual(len(self.tasks),2)
        bundle.network.download_github.assert_not_called();self.migrate.assert_not_called()
    def test_github_stall_snapshot_and_cancel_does_not_install(self):
        def failing(notice,folder,**kwargs):
            kwargs['transfer_event'](dict(phase='retry',pack='pkg',label='GitHub',attempt=2,retryIn=1,wireBytes=123,suggestQuark=True))
            self.assertTrue(setup.state()['suggestQuark'])
            raise bundle.pd.PackDownloadError('bundle_github_failed')
        bundle.network.download_github.side_effect=failing
        bundle.action('github',dict(confirm=True,sha256=self.notice['sha256']))
        out=self.run_next()
        self.assertTrue(out['suggestQuark']);self.assertFalse(out['ok'])
        self.store.seed_bundle.assert_not_called()
if __name__=='__main__':unittest.main()

