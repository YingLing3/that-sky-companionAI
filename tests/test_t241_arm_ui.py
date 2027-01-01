"""Desktop action feedback and speed controls, no server, browser or live input."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


class ArmDesktop(unittest.TestCase):
    def test_status_matches_queue_revision_and_excludes_room_data(self):
        path = "/api/special-actions/status"
        folder = self.enterContext(tempfile.TemporaryDirectory(prefix="arm-status-", dir=ROOT / "tests"))
        self.enterContext(patch.dict(os.environ, XG_DATA_DIR=folder, CLAUDEWORK_MINIGAME="1"))
        # Same isolated dependency boundary as test_t153_control: no AI provider is used here.
        self.enterContext(patch.dict(sys.modules, {"llm_providers": object()}))
        self.enterContext(patch.object(sys, "path", [str(ROOT / "tests"), str(ROOT / "app/bot"), *sys.path]))
        import control_api as api
        from test_t116_api_env import SpecialActionApiTests
        handler = SpecialActionApiTests()
        handler.api = api
        state = Path(folder) / "pose_state.json"
        self.enterContext(patch.multiple(api.xg_paths, CONTROL=Path(folder), POSE_STATE=state))
        self.assertEqual(handler.request("GET", path), (200, {"ok": True, "notice": None}))
        self.assertEqual(handler.request("GET", path, cookie="")[0], 403)
        self.assertEqual(handler.request("GET", path, origin="https://other.invalid")[0], 403)
        code, result = handler.request("POST", "/api/special-actions/play", {"name": "ArmWrestle"})
        self.assertEqual(code, 202)
        self.assertEqual(result["request_id"], str((Path(folder) / "pose.json").stat().st_mtime_ns))
        notice = dict(request_id=result["request_id"], status="pending", reason="finishing_match")
        state.write_text(json.dumps(dict(owner_uuid="private", minigame_notice=dict(
            notice, peer_uuid="private", message="private"))), encoding="utf-8")
        code, doc = handler.request("GET", path)
        self.assertEqual(code, 200)
        self.assertNotIn("private", str(doc))
        self.assertIn("结算", doc["notice"].pop("message"))
        self.assertEqual(doc["notice"], notice)

    def test_real_page_actions_and_timeout_recovery(self):
        node = ROOT / "runtime/node/node.exe"
        if not node.is_file():
            node = shutil.which("node")
        if not node:
            self.skipTest("requires Node for the offline DOM fixture")
        page = (ROOT / "app/bot/special_actions.html").read_text(encoding="utf-8")
        script = page.rsplit("<script>", 1)[1].split("</script>", 1)[0]
        result = subprocess.run([str(node), "-e", JS], input=script, capture_output=True,
                                cwd=ROOT, encoding="utf-8", timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr[-2500:])
        self.assertEqual(result.stdout.strip(), "ok")


JS = r"""
const assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs');
class E {
 constructor(tag){this.tag=tag;this.textContent='';}
 set textContent(v){this.text=v;this.children=[];}
 get textContent(){return this.text;}
 append(...args){this.children.push(...args);}
 setAttribute(){}
}
let timers=[];
function setTimeout(fn,ms){const t={fn,ms};timers.push(t);return t;}
function clearTimeout(t){timers=timers.filter(x=>x!==t);}
const settle=()=>new Promise(done=>setImmediate(done));
async function fire(ms){
 const t=timers.find(x=>x.ms===ms);assert.ok(t,'missing timer '+ms);clearTimeout(t);
 t.fn();await settle();
}
const ids={},document={querySelector:key=>ids[key]??=new E(key),querySelectorAll:()=>[],
 createElement:t=>new E(t),createTextNode:t=>t};
const reply=(data,status=200)=>({ok:status<300,status,json:async()=>data});
const waiting={ok:true,status:200,json:()=>new Promise(()=>{})};
const levels=[[1,2],[2,4],[4,6],[5,8],[15,20]].map(([hz_min,hz_max],i)=>({level:i+1,hz_min,hz_max}));
let notice=null,actionReply,speedReply;
const calls=[];
async function fetch(url,opts){
 const action=url.slice('/api/special-actions'.length);
 calls.push([action,opts.body&&JSON.parse(opts.body)]);
 if(!action)return reply({ok:true,items:[{kind:'minigame',en:'ArmWrestle',name:'掰手腕',app_enabled:true}]});
 if(action==='/settings')return reply({ok:true});
 if(action==='/status')return reply({ok:true,notice});
 if(action==='/speed'){
  if(speedReply)return speedReply;
  if(!opts.body)return reply({ok:true,levels,file_state:'missing',setting:null,source:'runner_env_or_default'});
  const setting=JSON.parse(opts.body);
  return reply({ok:true,levels,file_state:'valid',source:'file',setting,...levels[setting.level-1]});
 }
 return actionReply;
}
async function test(){
 vm.runInNewContext(fs.readFileSync(0,'utf8'),{document,fetch,setTimeout,clearTimeout});
 await settle();
 const [,play,join,leave,box]=ids['#menu'].children[0].children, status=ids['#result'];
 const [,,,select,save,,refresh,,note]=box.children;
 actionReply=reply({ok:true,request_id:'123',message:'已排队'},202);
 const posting=play.onclick();
 assert.match(play.textContent,/正在/);assert.ok(play.disabled&&join.disabled&&leave.disabled);
 await posting;
 assert.deepEqual(calls.at(-1),['/play',{name:'ArmWrestle'}]);
 assert.equal(status.textContent,'已排队');assert.equal(play.textContent,'发起');
 notice={request_id:'999',status:'accepted',message:'别的请求'};
 await fire(300);assert.equal(status.textContent,'已排队');
 notice={request_id:'123',status:'pending',message:'正在收尾'};
 await fire(800);assert.equal(status.textContent,'正在收尾');
 for(const level of [1,5,2,4,3]){
  select.value=String(level);select.onchange();assert.ok(!save.disabled);
  const saving=save.onclick();
  assert.ok(save.disabled&&!join.disabled&&!play.disabled&&!leave.disabled);
  await saving;
  assert.deepEqual(calls.at(-1),['/speed',{level}]);assert.match(note.textContent,/下局生效/);
  assert.ok(!refresh.disabled&&!select.disabled);
 }
 notice={request_id:'123',status:'rejected',message:'等候超时'};
 await fire(800);assert.equal(status.textContent,'等候超时');
 select.value='5';select.onchange();speedReply=waiting;
 const slow=save.onclick();await fire(5000);await slow;
 assert.match(note.textContent,/超时/);assert.ok(!save.disabled&&!select.disabled&&!refresh.disabled);
 speedReply=null;await save.onclick();assert.match(note.textContent,/下局生效/);
 actionReply=reply({ok:false,message:'开关已关闭'},409);
 const joining=join.onclick();assert.ok(join.disabled);await joining;
 assert.deepEqual(calls.at(-1),['/join',{game:'ArmWrestle'}]);
 assert.match(status.textContent,/开关已关闭/);assert.ok(!join.disabled);
 actionReply=waiting;
 const leaving=leave.onclick();assert.ok(leave.disabled);await fire(5000);await leaving;
 assert.deepEqual(calls.at(-1),['/leave',{game:'ArmWrestle'}]);
 assert.match(status.textContent,/超时/);assert.ok(!play.disabled&&!join.disabled&&!leave.disabled);
 assert.equal(timers.length,0);
}
test().then(()=>console.log('ok')).catch(e=>{console.error(e);process.exitCode=1;});
"""
