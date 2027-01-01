"""Run the actual page handlers against a tiny offline DOM/fetch fixture."""
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]

SCENARIOS = r"""
const fs=require('node:fs'), vm=require('node:vm'), assert=require('node:assert/strict');
const read=name=>fs.readFileSync('app/web/'+name,'utf8');
function part(src,start,end){
  const i=src.indexOf(start),j=src.indexOf(end,i+1);
  assert(i>=0&&j>i,start);
  return src.slice(i,j);
}
function element(){
  return {
    children:[],dataset:{},disabled:false,open:false,events:{},classList:{add(){},remove(){},toggle(){}},
    setAttribute(k,v){this[k]=v;},removeAttribute(k){delete this[k];},
    append(...args){this.children.push(...args);},replaceChildren(...args){this.children=args;},
    addEventListener(k,fn){this.events[k]=fn;},showModal(){this.open=true;},close(){this.open=false;this.events.close();}
  };
}
async function exercise(desktop){
  const src=read(desktop?'desktop.js':'xiaoguang.js');
  const nodes={}, id=k=>nodes[k]||(nodes[k]=element());
  const button=id(desktop?'memory-chat-clear':'b-mem-chat'), all=id(desktop?'memory-all-clear':'b-mem-all');
  const list=id(desktop?'desktop-chat-logs':'chat'), msg=id(desktop?'chat-log-feedback':'mem-msg');
  const dialog=id('parity-confirm-dialog');
  let confirm=true,release,fail=false,posts=[];
  const request=async(path,options={})=>{
    if(path==='/xiaoguang/logs?limit=80')return new Promise(done=>{release=done;});
    assert.equal(path,'/xiaoguang/memory/reset');
    assert.equal(options.method,'POST');
    const scope=(options.body||options.data).scope;
    posts.push(scope);
    if(fail)throw Error('not saved');
    return {ok:true,scope,message:'reset done'};
  };
  const ctx={document:{getElementById:id,createElement:element},showToast(){},request,api:request,
    friendlyError:e=>e.message,handle(){},confirm:()=>confirm,$:id,text:(k,v)=>id(k).textContent=v,
    S:{seen:new Set(['old'])}};
  if(desktop){
    vm.runInNewContext([
      part(src,'const parity =','function parityField'),
      part(src,'function byId(','function icon('),
      part(src,'function clearNode(','function textValue('),
      part(src,'function setText(','function setNodeText('),
      part(src,'async function withBusy(','function dismissToast('),
      part(src,'function openDialog(','function normalizeMap('),
      part(src,'function renderChatLogs(','function syncParityLogPoll('),
      part(src," parityButton('parity-confirm-accept'"," byId('persona-form').addEventListener"),
      part(src," parityButton('chat-log-refresh'"," parityButton('session-renew'"),
    ].join('\n'),ctx);
  }else{
    vm.runInNewContext([
      part(src,'  function renderLogs(','  async function refresh()'),
      part(src,'  let logVersion','  function handle(e)'),
      part(src,'    const resetMemory =','    $("b-refresh").addEventListener')
    ].join('\n'),ctx);
  }
  const old=element();old.textContent='old';list.replaceChildren(old);
  confirm=false;
  let click=button.events.click();
  if(desktop){
    assert(dialog.open&&button.disabled&&all.disabled);
    await id('parity-confirm-cancel').events.click();
  }
  await click;
  assert(!button.disabled&&!all.disabled&&posts.length===0);
  assert.equal(list.children[0],old);
  confirm=true;
  const late=ctx.refreshLogs();
  click=button.events.click();
  if(desktop){
    assert(dialog.open&&button['aria-busy']==='true');
    await id('parity-confirm-accept').events.click();
  }
  await click;
  assert.deepEqual(posts,['chat']);
  assert.match(msg.textContent,/reset done/);
  const empty=list.children[0];
  assert.notEqual(empty,old);
  assert.match(empty.textContent,/聊天记录/);
  release({rows:[{event:'said',text:'before',ts:'before'}]});
  await late;
  assert.equal(list.children[0],empty,'a stale poll must never restore the cleared list');
  fail=true;
  list.replaceChildren(old);
  click=all.events.click();
  if(desktop)await id('parity-confirm-accept').events.click();
  await click;
  assert.deepEqual(posts,['chat','all']);
  assert.match(msg.textContent,/not saved/);
  assert.equal(list.children[0],old);
  assert(!dialog.open&&!button.disabled&&!all.disabled);
}
exercise(true).then(()=>exercise(false)).then(()=>console.log('both clients OK'))
  .catch(e=>{console.error(e);process.exitCode=1;});
"""


class MemoryUITests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node is required to run the page handlers")
    def test_confirm_cancel_success_stale_poll_and_failure_in_both_clients(self):
        proc = subprocess.run(["node", "-"], input=SCENARIOS, cwd=ROOT, capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=20)
        self.assertEqual(proc.returncode, 0, proc.stderr[-1600:])
        self.assertIn("both clients OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
