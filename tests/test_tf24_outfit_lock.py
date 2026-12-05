"""Two local processes, synthetic account directories and a fake outfit client."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
BOT = ROOT / "app/bot"
for d in (BOT,BOT.parent):
    if str(d) not in sys.path: sys.path.insert(0,str(d))


class OutfitTransactionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_cross_process_timeout_scope_and_recovery_after_termination(self):
        from outfit_transaction import transaction, OutfitBusy
        a,b = self.root/"A",self.root/"B"
        worker = (
            "import sys;sys.path.insert(0,sys.argv[1]);from outfit_transaction import transaction\n"
            "with transaction(sys.argv[2]):\n"
            " print('locked',flush=True);sys.stdin.readline()\n"
        )
        proc = subprocess.Popen([sys.executable,"-B","-c",worker,str(BOT),str(a)],
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,
            env=dict(os.environ,PYTHONDONTWRITEBYTECODE="1",TEMP=str(self.root),TMP=str(self.root)))
        try:
            self.assertEqual(proc.stdout.readline().strip(),"locked")
            with self.assertRaises(OutfitBusy):
                with transaction(a,timeout=.04): self.fail("second writer entered")
            with transaction(b,timeout=0):
                with transaction(b/".",timeout=0): pass
                with self.assertRaisesRegex(RuntimeError,"outfit_scope_changed"):
                    with transaction(a,timeout=0): self.fail("scope changed")
        finally:
            proc.terminate()
            proc.wait(timeout=3)
            proc.stdin.close()
            proc.stdout.close()
        with transaction(a,timeout=.2): pass  # no deletion of a stale lock file

    def test_changed_voice_and_stance_survive_stale_clothing_backup(self):
        import wardrobe
        from outfit_transaction import transaction
        current = {"voice":2,"attitude":"7","wing":{"id":11},"other_field":13}
        class Client:
            def post(_,path,body):
                if path==wardrobe.P_OUTFIT: return {"set_outfit":copy.deepcopy(current)}
                if path==wardrobe.P_UNLOCKS: return {"unlocks":[]}
                if path==wardrobe.P_SET_OUTFIT:
                    current.clear();current.update(copy.deepcopy(body["outfit"]))
                    return {}
                self.fail("unexpected fake endpoint")
        w=wardrobe.Wardrobe(Client(),root=self.root,control_dir=self.root,name_table=self.root/"unused")
        old={"voice":1,"attitude":"0","wing":{"id":22},"other_field":5}
        w.owned_items=lambda current:[{"slot":"wing","id":22,"source":"unlock"}]
        path=self.root/"outfit_backup_fake.json";path.write_text(json.dumps(old),encoding="utf-8")
        with transaction(self.root):
            self.assertTrue(w.restore(path)["ok"])  # nesting: outer -> restore -> apply
        self.assertEqual(current,{"voice":2,"attitude":"7","wing":{"id":22},"other_field":13})

    def test_empty_unlocks_is_verified_not_all_voices(self):
        import wardrobe
        class Client:
            reply={"unlocks":[]}
            def post(self,*unused):return self.reply
        c=Client()
        w=wardrobe.Wardrobe(c,root=self.root,control_dir=self.root,name_table=self.root/"unused")
        self.assertEqual([v["id"] for v in w.owned_voices()],[0]);self.assertIsNone(w.last_error)
        c.reply={"error":"unavailable","unlocks":[]}
        w.load_unlocks(force=True);self.assertTrue(w.last_error)
        c.reply={"unlocks":[]}
        w.load_unlocks(force=True);self.assertIsNone(w.last_error)
