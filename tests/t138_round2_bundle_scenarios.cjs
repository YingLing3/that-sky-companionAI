/* Headless DOM + in-memory same-origin data. No real clipboard/window/filesystem actions. */
'use strict';
const vm=require('node:vm'),fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const src=fs.readFileSync(path.join(__dirname,'../app/web/starter_bundle.js'),'utf8');
class El {
  constructor(tag){this.tag=tag;this.children=[];this.events={};this.style={};this.textContent='';this.value='';}
  addEventListener(k,v){this.events[k]=v;}
  setAttribute(){}
  append(...nodes){for(const n of nodes){n.parentElement=this;this.children.push(n);}}
  insertBefore(x,y){x.parentElement=this;this.children.splice(this.children.indexOf(y),0,x);}
  insertAdjacentElement(_,x){this.after=x;}
}
const flush=async()=>{for(let i=0;i<14;i++)await Promise.resolve();};
async function run(anchorId){
  const all=[],calls=[],timers=new Map(),snapshot={ok:true,notice:{fileName:'开局数据.zip',size:2048,sha256:'abcd'},
    probe:{folder:'Z:/app/开局数据',path:'Z:/app/开局数据/开局数据.zip'},task:{}}, taskEvents=[];
  let next=0;const row=new El('div'), fallback=new El('button'),available=true;
  row.append(fallback);fallback.textContent='从小光服务器下载（较慢）';
  const document={hidden:false,createElement(tag){const el=new El(tag);all.push(el);return el;},
    addEventListener(){},getElementById(id){return id===anchorId?fallback:null;}};
  const context={window:{},navigator:{clipboard:{writeText:async s=>{calls.push(['copy',s]);}}},
    document,AbortController,setTimeout(fn,ms){let id=++next;timers.set(id,{fn,ms});return id;},
    clearTimeout(id){timers.delete(id);},
    fetch:async(p,opts)=>{
      assert.equal(p,'/api/wizard/starter/bundle');
      const payload=opts.body&&JSON.parse(opts.body);
      if(payload)calls.push(['post',payload]);
      const body=payload?.action==='github'?{ok:true,stage:'download',source:'github',running:true}:snapshot;
      return {ok:true,json:async()=>body};
    }};
  vm.createContext(context);vm.runInContext(src,context);
  context.window.StarterBundle.attach({anchor:anchorId,active:()=>available,onTask:t=>taskEvents.push(t)});
  await flush();
  const el=title=>all.find(n=>n.textContent===title);
  assert.deepEqual(row.children.map(n=>n.textContent),['自动下载（GitHub）','去夸克网盘下载（手动放入）','从小光服务器下载（较慢）']);
  assert.ok(el('已找到：Z:/app/开局数据/开局数据.zip'));
  assert.ok(el('文件名：开局数据.zip　整包大小：2.0 KiB（2,048 字节）')||all.some(n=>n.textContent.includes('2.0 KiB')));
  assert.equal(el('自动下载（GitHub）').disabled,false);
  await el('复制完整路径').events.click();
  assert.deepEqual(calls,[['copy','Z:/app/开局数据']]);
  await el('去夸克网盘下载（手动放入）').events.click();
  assert.deepEqual(calls.at(-1),['post',{action:'quark',sha256:'abcd'}]);
  await flush();
  await el('自动下载（GitHub）').events.click();
  assert.deepEqual(calls.at(-1),['post',{action:'github',confirm:true,sha256:'abcd'}]);
  await flush();
  function tick(){const t=[...timers].find(([,v])=>v.ms===2200||v.ms===1000);assert.ok(t);timers.delete(t[0]);t[1].fn();}
  snapshot.task={ok:true,stage:'supplement',source:'import',missing:['map-A'],mismatch:['map-A'],missingBytes:2048,stale:true,supplementId:'scope'};
  tick();await flush();
  assert.ok(all.some(n=>n.textContent.includes('需要从服务器补 1 个包，约 2.0 KiB')));
  assert.equal(el('确认从小光服务器补齐').hidden,false);
  assert.equal(el('删除已导入的整包').hidden,true);
  assert.ok(!calls.some(([,data])=>data?.action==='supplement'));
  await el('确认从小光服务器补齐').events.click();await flush();
  assert.deepEqual(calls.at(-1),['post',{action:'supplement',confirm:true,approval:'scope'}]);
  snapshot.task={stage:'done',ok:true,source:'github',deleteId:'receipt'};
  tick();await flush();
  assert.equal(el('删除已导入的整包').hidden,false);
  assert.ok(!calls.some(([,b])=>b?.action==='delete'));
  el('保留（默认）').events.click();assert.equal(el('删除已导入的整包').hidden,true);
  snapshot.notice=null;snapshot.noticeError='公告暂不可用';snapshot.task={};
  tick();await flush();
  assert.equal(el('自动下载（GitHub）').disabled,true);assert.notEqual(fallback.disabled,true);
}
(async()=>{await run('wz-starter-plan');await run('resource-starter-plan');console.log('round 2 wizard and desktop: order, paths, consent, gap, deletion and fallback OK');})().catch(e=>{console.error(e);process.exitCode=1;});

