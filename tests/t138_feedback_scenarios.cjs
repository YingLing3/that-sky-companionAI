// Run with node tests/t138_feedback_scenarios.cjs after applying the patch. No browser, network or native input.
'use strict';
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm'), assert = require('node:assert/strict');
const wizard = fs.readFileSync(path.join(__dirname,'../app/web/wizard.js'),'utf8');
const desktop = fs.readFileSync(path.join(__dirname,'../app/web/desktop.js'),'utf8');
const nodes = new Map();
const byId = id => {
  if (!nodes.has(id)) nodes.set(id,{dataset:{},classList:{toggle(){}},removeAttribute(){},setAttribute(){},
    value:0, textContent:'', hidden:false});
  return nodes.get(id);
};
(async()=>{
  const replies = [], timers = new Map(); let n=0;
  const context = vm.createContext({window:{addEventListener(){}},
    document:{readyState:'loading',addEventListener(){},getElementById:byId},
    setTimeout:(cb,ms)=>{timers.set(++n,{cb,ms});return n;},clearTimeout:id=>timers.delete(id),AbortController,
    fetch:async()=>{const v=replies.shift();if(!v)throw Error('injected poll failure');return {ok:true,status:200,json:async()=>v};}});
  const run = wizard.replace(/\}\)\(\);\s*$/, 'globalThis.ui={state,pollStarter,renderDownload};})();');
  vm.runInContext(run,context);
  context.ui.state.step='starter';
  await context.ui.pollStarter();
  assert.match(byId('wz-starter-msg').textContent,/自动重试查询/);
  assert.equal(byId('wz-starter-msg').className,'wz-result bad');
  async function next(body) {
    replies.push({ok:true, task:body});
    const row=[...timers.entries()].find(([,t])=>t.ms===1000);
    assert.ok(row,'should schedule another poll instead of stopping');
    timers.delete(row[0]);await row[1].cb();
  }
  const detail='已用时 0:02 · 当前包：map-A · 速度 600.0 KiB/s · 预计剩余 0:09';
  await next({running:true,stage:'download',bytes:32,total:64,message:'正在下载',detail});
  assert.match(byId('wz-starter-msg').textContent,/32 B \/ 64 B/);
  assert.ok(byId('wz-starter-msg').textContent.includes(detail));
  assert.equal(byId('wz-starter-progress').value,50);
  await next({ok:false,running:false,stage:'done',message:'未收到新数据，点“重试”；已保存断点。'});
  assert.equal(byId('wz-starter-msg').className,'wz-result bad');
  assert.match(byId('wz-starter-plan').textContent,/重试/);
  assert.equal(byId('wz-starter-progress').hidden,true);

  const parity={starter:{running:true,stage:'download',message:'正在下载',detail},summary:{starterTask:{running:true}}};
  const dctx=vm.createContext({parity,byId,state:{page:'settings'},window:{clearTimeout(){}},document:{},
    setText:(id,s)=>{byId(id).textContent=s},parityMsg:(id,s,bad)=>{byId(id).textContent=s;byId(id).bad=!!bad},
    parityApi:async route=>{assert.equal(route,'/api/wizard/starter');return {task:parity.starter}}});
  vm.runInContext(desktop.slice(desktop.indexOf('function resourceSize('),desktop.indexOf('function wireParity(')),dctx);
  await dctx.loadResources();
  assert.ok(byId('resource-starter-state').textContent.includes(detail));
  parity.starter={running:false,stage:'done',ok:false,message:'网络错误，请重试'};
  dctx.renderResources();
  assert.equal(byId('resource-starter-state').bad,true);
  assert.match(byId('resource-starter-plan').textContent,/重试/);
  console.log('wizard lost-poll recovery, metrics, terminal retry; desktop metrics, lightweight polling, terminal retry: OK');
})().catch(e=>{console.error(e);process.exitCode=1;});
