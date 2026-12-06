"""Round 2 public transfer tests. Exercise urllib redirects using a synthetic HTTPS handler; no sockets."""
import contextlib
from email.message import Message
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.parse import quote
from urllib.request import HTTPSHandler
from urllib.response import addinfourl

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
import xg_gamedata
xg_gamedata.__path__ = list(dict.fromkeys([str(APP / "xg_gamedata"), *xg_gamedata.__path__]))
from xg_gamedata import bundle_network as n

DATA = b'PK' + bytes(range(256)) * 1300
MANIFEST = hashlib.sha256(b"actual manifest bytes").hexdigest()
NAME = f"XiaoGuang-gamedata-421629-{MANIFEST[:8]}.zip"
BASE = f"https://github.com/{n.REPO}/releases/download/gamedata-421629-{MANIFEST[:8]}/"
CDN = "https://release-assets.githubusercontent.com/github-production-release-asset/one?sig=test"
CDN2 = "https://objects.githubusercontent.com/github-production-release-asset/two"
DOC = dict(schema=1, build="421629", manifestSha256=MANIFEST, fileName=NAME, size=len(DATA),
           sha256=hashlib.sha256(DATA).hexdigest(), published="2026-12-06", notes="测试。",
           github=BASE+NAME, url="https://pan.quark.cn/s/ab123?pwd=Qw12")


def response(req, code, raw=b"", headers=None, stream=None):
    h = Message()
    for k,v in (headers or {}).items(): h[k] = v
    obj = addinfourl(io.BytesIO(raw) if stream is None else stream, h, req.full_url, code)
    obj.msg = "synthetic"
    return obj


class BundleNetTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / "开局数据"
        self.requests = []
        self.responses = []
        def transport(handler, req):
            self.requests.append((req.full_url, dict(req.header_items())))
            if not self.responses:
                raise AssertionError("unexpected request: " + req.full_url)
            entry = self.responses.pop(0)
            if callable(entry): return entry(req)
            return response(req, *entry)
        patches = [patch.object(HTTPSHandler, "https_open", transport),
                   patch.object(n.pack, "_pause", lambda delay, check: check())]
        for p in patches:p.start();self.addCleanup(p.stop)

    def test_notice_quark_filename_repo_validation(self):
        normalized = n.validate_notice(DOC)
        self.assertEqual(normalized["github"], BASE + quote(NAME))
        self.assertEqual(n.validate_notice(normalized), normalized)
        for u in ["https://pan.quark.cn.evil/s/aa?pwd=test", "http://pan.quark.cn/s/aa?pwd=test",
                  "https://pan.quark.cn:443/s/aa?pwd=test", "https://pan.quark.cn@other/s/x?pwd=a",
                  "https://pan.quark.cn/s/aa?pwd=x%0d", "https://pan.quark.cn/s/aa",
                  "https://pan.quark.cn/s/aa?pwd=", "https://pan.quark.cn/s/aa?pwd=a&pwd=b",
                  "https://pan.quark.cn/s/aa?pwd=a#redirect", "https://pan.quark.cn/?pwd=abc",
                  "https://pan.quark.cn/s/aa?pwd=abc\n"]:
            with self.subTest(url=u), self.assertRaisesRegex(n.Error,"bundle_quark_url"):
                n.validate_notice(dict(DOC, url=u))
        for u in [BASE.replace(n.REPO, "other/repo")+NAME, BASE+quote("../"+NAME),
                  BASE.replace(MANIFEST[:8],"0000ffff")+NAME, BASE+"fake.zip",
                  BASE+quote(NAME)+"?sig=x", BASE.replace("github.com","github.com.evil")+NAME]:
            with self.subTest(url=u), self.assertRaisesRegex(n.Error,"bundle_github_url"):
                n.validate_notice(dict(DOC, github=u))
        for delta in [dict(size=True),dict(size=2**31+1),dict(build="../421629"),
                      dict(fileName="..\\fake.zip"),dict(schema=True),dict(sha256="invalid")]:
            with self.subTest(delta=delta), self.assertRaisesRegex(n.Error,"bundle_notice_invalid"):
                n.validate_notice(dict(DOC,**delta))

    def test_public_notice_no_redirect(self):
        self.responses=[(302,b"",{"Location":CDN})]
        with self.assertRaisesRegex(n.Error,"bundle_notice_unavailable"):
            n.fetch_notice()
        self.assertEqual(len(self.requests),1)

    def test_no_bearer_or_cookies_on_notice_initial_or_any_hop(self):
        self.responses=[(200,json.dumps(DOC).encode()),(302,b"",{"Location":CDN}),
                        (307,b"",{"Location":CDN2}), (200, DATA, {"Content-Length": str(len(DATA))})]
        class CredentialledGlobal:
            addheaders = [("Authorization","Bearer synthetic-service-secret"),("Cookie","session=private")]
            def open(self,*a,**k): raise AssertionError("global opener was reused")
        with patch("urllib.request._opener",CredentialledGlobal()), \
             patch.object(n.pack.PackStore,"_session",side_effect=AssertionError("credentials looked up")):
            note = n.fetch_notice()
            got = n.download_github(note,self.dir)
        self.assertEqual(got.read_bytes(),DATA)
        urls=[r[0] for r in self.requests]
        self.assertEqual(urls,[n.NOTICE_URL,BASE+quote(NAME),CDN,CDN2])
        for url,headers in self.requests:
            self.assertNotIn("synthetic-service-secret",str(headers))
            self.assertTrue(set(k.lower() for k in headers) <= {"accept-encoding","range","host","user-agent","connection"},headers)

    def test_redirect_blocks_unapproved_host_scheme_ports_and_hop_six(self):
        for target in ("https://evil.example/data","http://objects.githubusercontent.com/file",
                       "https://release-assets.githubusercontent.com.bad/file",
                       "https://objects.githubusercontent.com:444/file",
                       "https://evil"+"@"+"release-assets.githubusercontent.com/file",
                       "https://github.com/"+"other/repo/releases/download/test/other.zip",
                       "//github.com/that-sky-project/that-sky-companionAI/fake", "https://objects.githubusercontent.com/file%0a",
                       "https://objects.githubusercontent.com\\@bad/file"):
            self.requests.clear();self.responses=[(302,b"",{"Location":target})]
            with self.subTest(target=target), self.assertRaisesRegex(n.Error,"bundle_github_url"):
                n.download_github(DOC,self.dir)
            self.assertEqual(len(self.requests),1)
        self.responses=[(302,b"",{"Location":CDN})]*6
        self.requests.clear()
        with self.assertRaisesRegex(n.Error,"bundle_github_url"):
            n.download_github(DOC,self.dir)
        self.assertEqual(len(self.requests),6)  # initial request, exactly five follow-ups

    def test_corrupt_whole_sha_or_wrong_length_not_published(self):
        cases=[(200,b"!" + DATA[1:],{"Content-Length":str(len(DATA))}), (200,DATA,{"Content-Length":"24"})]
        for r in cases:
            self.responses=[r]
            with self.subTest(length=r[2]),self.assertRaisesRegex(n.Error,"bundle_github_digest"):
                n.download_github(DOC,self.dir)
            self.assertFalse((self.dir / NAME).exists());self.assertFalse(list(self.dir.glob("*.part")))

    def test_resumed_ranges_preserved_across_redirects_and_restart(self):
        mark=60_000
        self.responses=[(200,DATA[:mark],{"Content-Length":str(len(DATA))})]
        with patch.object(n,"_BACKOFF",()),self.assertRaisesRegex(n.Error,"bundle_github_failed"):
            n.download_github(DOC,self.dir)
        part,=self.dir.glob("*.part");self.assertEqual(part.read_bytes(),DATA[:mark])
        self.responses=[(302,b"",{"Location":CDN}),
                        (206,DATA[mark:],{"Content-Length":str(len(DATA)-mark),
                                         "Content-Range":f"bytes {mark}-{len(DATA)-1}/{len(DATA)}"})]
        progress=[];events=[]
        got=n.download_github(DOC,self.dir,progress=lambda *args:progress.append(args), transfer_event=events.append)
        self.assertEqual(got.read_bytes(),DATA);self.assertFalse(part.exists());self.assertEqual(progress[0][1],mark)
        for _,headers in self.requests[-2:]:
            self.assertEqual(headers.get("Range"),f"bytes={mark}-")
        self.assertEqual(events[-1]["wireBytes"],len(DATA)-mark)

    def test_stall_offers_quark_and_does_not_destroy_prefix_on_ignored_range(self):
        cut = 32_000
        class Stall(io.BytesIO):
            def read1(self,n):
                b=super().read1(n)
                if not b:time.sleep(.10)
                return b
        self.responses=[lambda req:response(req,200,stream=Stall(DATA[:cut]),headers={"Content-Length":str(len(DATA))}),
                        (200,DATA[:cut//2],{"Content-Length":str(len(DATA))}),
                        (200,DATA,{"Content-Length":str(len(DATA))})]
        events=[]
        with patch.object(n,"_IDLE",.04):
            path=n.download_github(DOC,self.dir,transfer_event=events.append)
        self.assertEqual(path.read_bytes(),DATA)
        self.assertTrue(any(e["suggestQuark"] and e["reason"]=="stall" for e in events))
        self.assertEqual([h.get("Range") for _,h in self.requests],[None,f"bytes={cut}-",f"bytes={cut}-"])

    def test_wrong_existing_manual_file_not_overwritten(self):
        self.dir.mkdir();path=self.dir / NAME;path.write_bytes(b"manual")
        with self.assertRaisesRegex(n.Error,"bundle_github_conflict"):n.download_github(DOC,self.dir)
        self.assertEqual(path.read_bytes(),b"manual");self.assertEqual(self.requests,[])


if __name__=="__main__":unittest.main()

