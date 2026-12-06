"""No windows, shell, real Downloads folder or network; files remain in the local workspace."""
import ctypes
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import uuid

APP=Path(__file__).resolve().parents[1]/'app'
sys.path.insert(0,str(APP))
import xg_gamedata
xg_gamedata.__path__=list(dict.fromkeys([str(APP/'xg_gamedata'),*xg_gamedata.__path__]))
from xg_gamedata import bundle_location as loc
NAME='XiaoGuang-gamedata-421629-0123abcd.zip'
OLD='XiaoGuang-gamedata-421629-abcd0123.zip'

class Locations(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent);self.addCleanup(tmp.cleanup)
        self.install=Path(tmp.name)/'app space';self.install.mkdir()
        self.d=Path(tmp.name)/'renamed folder';self.d.mkdir()
        self.addCleanup(patch.stopall)
        patch.object(loc,'_install_dir',return_value=self.install).start()
        self.known=patch.object(loc,'_downloads',return_value=self.d);self.known.start()
        self.assertTrue(loc.ensure_at_startup());self.root=loc.inbox()
    def test_downloads_exact_match_no_delete_no_arbitrary_name(self):
        doc=self.d/NAME;doc.write_bytes(b'ab')
        self.assertEqual(loc.detect(NAME)['path'],str(doc))
        self.assertFalse(loc.detect(NAME)['canDelete']);self.assertIsNone(loc.deletion_receipt(doc))
        doc.rename(self.d/OLD);self.assertFalse(loc.detect(NAME)['path'])
        (self.root/'wrong.zip').write_bytes(b'');self.assertTrue(loc.detect(NAME)['wrongName'])
        self.assertFalse(loc.detect('../anything.zip')['path'])
    def test_extracted_and_previous(self):
        older=self.root/OLD;older.write_bytes(b'a');self.assertEqual(loc.detect(NAME)['path'],str(older))
        sub=self.root/Path(NAME).stem;sub.mkdir();(sub/'packs').mkdir();(sub/'manifest.json').write_bytes(b'{}')
        self.assertEqual(loc.detect(NAME)['path'],str(sub));self.assertIsNone(loc.deletion_receipt(sub))
        (self.root/'packs').mkdir();(self.root/'manifest.json').write_bytes(b'{}')
        self.assertEqual(loc.detect()['path'],str(self.root))
    def test_delete_requires_unchanged_local_file(self):
        p=self.root/NAME;p.write_bytes(b'fixture')
        ticket=loc.deletion_receipt(p);self.assertIsNotNone(ticket)
        self.assertFalse(loc.delete_bundle(str(p))['ok'])
        p.rename(p.with_name('moved'));p.write_bytes(b'other')
        self.assertFalse(loc.delete_bundle(ticket)['ok']);self.assertTrue(p.exists())
        self.assertTrue(loc.delete_bundle(loc.deletion_receipt(p))['ok']);self.assertFalse(p.exists())
    @unittest.skipUnless(os.name=='nt','explorer.exe dispatch is Windows only')
    def test_user_open_actions_are_validated_and_never_run_during_test(self):
        from types import SimpleNamespace
        with patch.object(os,'startfile') as launch:
            self.assertFalse(loc.open_quark('https://pan.quark.cn.bad.invalid/s/id?pwd=1234')['ok'])
            launch.assert_not_called()
            url='https://pan.quark.cn/s/share123?pwd=A234'
            self.assertTrue(loc.open_quark(url)['ok']);launch.assert_called_once_with(url,'open')
        def fake_dir(buffer,n):
            buffer.value=str(self.install);return len(str(self.install))
        run=Mock()
        with patch.dict(sys.modules,{'xg_exec':SimpleNamespace(popen=run)}),patch.object(
                ctypes,'windll',SimpleNamespace(kernel32=SimpleNamespace(GetWindowsDirectoryW=fake_dir))):
            self.assertTrue(loc.open_folder()['ok'])
        run.assert_called_once_with([str(self.install/'explorer.exe'),str(self.root)],shell=False)
    def test_incomplete_expansion_is_distinct_from_wrong_name(self):
        (self.root/'packs').mkdir()
        self.assertEqual(loc.detect(NAME)['code'],'bundle_incomplete')
        self.assertFalse(loc.detect(NAME)['wrongName'])
    def test_inbox_collision_does_not_overwrite(self):
        self.root.rmdir();self.root.write_bytes(b'user file')
        self.assertFalse(loc.ensure_at_startup());self.assertEqual(loc.detect(NAME)['code'],'bundle_folder_unavailable')
        self.assertEqual(self.root.read_bytes(),b'user file')
    @unittest.skipUnless(os.name=='nt','Known Folder API is Windows-only')
    def test_known_folder_guid_and_allocator(self):
        self.known.stop()
        # No real shell32 call, even if the user's known folder is on a remote share.
        storage=ctypes.create_unicode_buffer(str(self.d))
        def resolve(guid,flags,token,out):
            self.assertEqual(ctypes.string_at(guid,16),uuid.UUID('374DE290-123F-4565-9164-39C4925E467B').bytes_le)
            ctypes.cast(out,ctypes.POINTER(ctypes.c_void_p))[0]=ctypes.addressof(storage)
            return 0
        free=Mock()
        dlls={'shell32':Mock(SHGetKnownFolderPath=Mock(side_effect=resolve)),
              'ole32':Mock(CoTaskMemFree=free)}
        with patch.object(ctypes,'WinDLL',side_effect=dlls.__getitem__):
            (self.d/NAME).write_bytes(b'file');self.assertEqual(loc.detect(NAME)['path'],str(self.d/NAME))
        free.assert_called_once()
if __name__=='__main__':unittest.main()

