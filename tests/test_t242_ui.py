"""Headless wizard + desktop: no real requests, clipboard, or user input."""
from pathlib import Path
import subprocess
import unittest

TREE = Path(__file__).resolve().parents[1]
NODE = TREE / "runtime/node/node.exe"
SCRIPT = r"""
const assert=require("node:assert/strict"), vm=require("node:vm");
const src=require("node:fs").readFileSync("app/web/starter_bundle.js","utf8");
class Element {
  constructor(){ this.style={}; this.children=[]; }
  setAttribute(){}
  addEventListener(k,fn){ this[k]=fn; }
  append(...a){ this.children.push(...a); }
  insertBefore(n){ this.children.push(n); }
  insertAdjacentElement(){}
}
async function scenario(anchor) {
  const row=new Element(), fallback=new Element(), nodes=[], posts=[];
  fallback.parentElement=row;
  const document={createElement:()=>{const e=new Element();nodes.push(e);return e;},
    getElementById:()=>fallback,addEventListener(){}};
  const fetch=async(_,opts)=>{
    if(opts.body) posts.push(JSON.parse(opts.body));
    return {ok:true,json:async()=>({ok:true,task:{},notice:null,noticeError:"旧公告不可用",
        probe:{path:"fixture",bundled:true}})};
  };
  const window={};
  vm.runInNewContext(src,{window,document,fetch,AbortController,setTimeout(){},clearTimeout(){}});
  window.StarterBundle.attach({anchor,active:()=>true,onTask(){}});
  await new Promise(setImmediate);
  assert.equal(posts.length,0);
  assert(row.children.every(n=>n.hidden));
  assert(nodes.some(n=>n.textContent?.includes("请登录并联网")));
  await nodes.find(n=>n.textContent==="校验并导入随包数据").click();
  assert.deepEqual(posts,[{action:"import",confirm:true,bundled:true}]);
}
(async()=>{await scenario("wz-starter-plan");await scenario("resource-starter-plan");})()
  .catch(err=>{console.error(err);process.exitCode=1;});
"""


class Screens(unittest.TestCase):
    @unittest.skipUnless(NODE.is_file(), "Windows portable Node required")
    def test_two_screens(self):
        proc = subprocess.run([str(NODE), "-e", SCRIPT], cwd=TREE, timeout=20, capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace")[-1200:])
