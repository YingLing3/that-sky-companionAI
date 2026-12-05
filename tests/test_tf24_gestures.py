"""Run the shipped actions IIFE in a Node VM; no browser, input device or sockets."""
import os
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
NODE = ROOT / "runtime/node/node.exe"
JS = ROOT / "app/web/desktop.js"

HARNESS = r'''
'use strict';
const vm = require('node:vm'), assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const [sourceFile, scenario] = process.argv.slice(2);
class Node {
  constructor(){ this.listeners = {}; this.children=[]; this.style={}; this.dataset={}; this.textContent=''; }
  addEventListener(kind,cb){ (this.listeners[kind] ||= []).push(cb); }
  emit(kind,extra={}){
    const e={type:kind,button:0,isPrimary:true,pointerId:7,clientX:2,clientY:2,detail:1,preventDefault(){},...extra};
    return Promise.all((this.listeners[kind]||[]).map(cb=>cb(e)));
  }
  setPointerCapture(id){this.captured=id;}
  getClientRects(){return this.childrenVisible===false?[]:[this.getBoundingClientRect()];}
  getBoundingClientRect(){return {top:0,bottom:20,left:0,right:20};}
  setAttribute(k,v){this[k]=v;}
  append(b){this.children.push(b);}
  replaceChildren(){this.children.length=0;}
}
async function check(){
 const source=readFileSync(sourceFile,'utf8'), from=source.indexOf('// TF24: desktop room actions.');
 assert.ok(from>=0,'actions block missing');
 const to=source.indexOf(String.fromCharCode(10)+'})();',from);assert.ok(to>from);
 const document=new Node(), window=new Node(), hosts=new Map();
 for(const id of ['menu','note','lit','unlit','stop','voices','emotes','stances'])hosts.set('tf24-'+id,new Node());
 document.hidden=false; document.createElement=()=>new Node();
 document.getElementById=id=>{assert.ok(hosts.has(id),'unknown element '+id); return hosts.get(id);};
 let clock=0,next=0;
 const timers=new Map(),calls=[];
 const later=(cb,ms,interval=false)=>{const id=++next;timers.set(id,{cb,t:clock+ms,interval,ms});return id;};
 const advance=ms=>{
   const end=clock+ms;
   for(;;){
     const due=[...timers.entries()].filter(([,v])=>v.t<=end).sort((a,b)=>a[1].t-b[1].t);
     if(!due.length)break;
     const [id,timer]=due[0];clock=timer.t;timers.delete(id);
     if(timer.interval)timers.set(id,{...timer,t:clock+timer.ms});
     timer.cb();
   }clock=end;
 };
 const flush=async()=>{for(let i=0;i<10;i++)await Promise.resolve();};
 const known={
   '/api/actions':{stances:[],emotes:[]},'/api/candle':{mode:'off'},
   '/api/actions/state':{online:true,room:'fixture'},'/api/voices':{voices:[
     {name:'普通',id:0,owned:true},{name:'未获得',id:3,owned:false}
   ]}
 };
 const fetch=async(path,opt)=>{
   if(path==='/api/voice'){
     assert.equal(opt.method,'POST');assert.equal(opt.credentials,'same-origin');
     calls.push(JSON.parse(opt.body));return {ok:true,json:async()=>({request_id:'one',message:'queued'})};
   }
   assert.ok(Object.hasOwn(known,path),'unexpected URL '+path);
   return {ok:true,json:async()=>known[path]};
 };
 vm.runInNewContext(source.slice(from,to+6),{document,window,fetch,Date:class {static now(){return clock;}},
    setTimeout:(f,m)=>later(f,m),clearTimeout:i=>timers.delete(i),setInterval:(f,m)=>later(f,m,true),clearInterval:i=>timers.delete(i)});
 const menu=hosts.get('tf24-menu');menu.open=true;await menu.emit('toggle');await flush();
 const buttons=hosts.get('tf24-voices').children;assert.equal(buttons.length,2,hosts.get('tf24-note').textContent);
 const b=buttons[scenario==='locked'?1:0];
 await b.emit('pointerdown');assert.equal(b.captured,7);
 if(scenario==='short'){
   advance(499);assert.deepEqual(calls,[]);await b.emit('pointerup');await b.emit('click');
   advance(400);await flush();assert.deepEqual(calls,[{id:0,loud:false}]);
 }else if(scenario==='long'){
   advance(499);assert.deepEqual(calls,[]);advance(1);await flush();assert.deepEqual(calls,[{id:0,loud:true}]);
   advance(300);await b.emit('pointerup');await b.emit('lostpointercapture');await b.emit('click');await flush();
   assert.deepEqual(calls,[{id:0,loud:true}]);
 }else if(scenario==='cancel'){
   advance(400);await b.emit('pointercancel');advance(250);await b.emit('pointerup');await b.emit('click');await flush();
   assert.deepEqual(calls,[]);
 }else if(scenario==='locked'){
   assert.match(b.textContent,/未解锁/);advance(100);await b.emit('pointerup');await b.emit('click');await flush();
   assert.deepEqual(calls,[]);assert.equal(hosts.get('tf24-note').textContent,'这个号还没解锁这个叫声');
   await b.emit('pointerdown');advance(500);await b.emit('pointerup');await b.emit('click');await flush();
   assert.deepEqual(calls,[]);assert.equal(hosts.get('tf24-note').textContent,'这个号还没解锁这个叫声');
 }
}
check().catch(e=>{console.error(e.message);process.exitCode=1;});
'''

class DesktopGestureTests(unittest.TestCase):
    def simulate(self, name):
        result = subprocess.run([str(NODE), '-', str(JS), name], input=HARNESS,
                                text=True, encoding='utf-8', capture_output=True,
                                cwd=ROOT.parent, timeout=10,
                                env={'SystemRoot': os.environ.get('SystemRoot', r'C:\Windows')})
        self.assertEqual(result.returncode, 0, result.stderr[:1800])

    def test_release_499ms_is_one_normal_call(self):
        self.simulate('short')

    def test_hold_500ms_only_one_loud_call(self):
        self.simulate('long')

    def test_cancel_before_threshold_sends_nothing(self):
        self.simulate('cancel')

    def test_locked_voice_visible_with_feedback_and_no_submission(self):
        self.simulate('locked')


if __name__ == '__main__':
    unittest.main()
