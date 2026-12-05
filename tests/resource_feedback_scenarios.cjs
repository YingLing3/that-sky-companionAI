'use strict';
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm'), assert = require('node:assert/strict');
const web = path.join(__dirname, '../app/web');
const source = name => fs.readFileSync(path.join(web, name), 'utf8');
const desktop = source('desktop.js'), wizard = source('wizard.js'), markup = source('wizard.html');
let passed = 0;

function nodes() {
  const elements = new Map();
  return id => {
    if (!elements.has(id)) elements.set(id, {
      value:0, hidden:false, disabled:false, checked:false, dataset:{}, textContent:'',
      classList:{toggle(){},contains(){return false;}},
      addEventListener(){}, replaceChildren(){}, append(){}, setAttribute(){}, removeAttribute(key){if (key === 'value') this.value = null;},
    });
    return elements.get(id);
  };
}
function wizardEnv(accepted, request = async () => ({ok:true})) {
  const byId = nodes(), calls = [], panels = ['risk','service','login','starter','ai','owner','finish'].map(panel => ({dataset:{panel}}));
  const summary = {ok:true, steps:[], onboarding:{steps:panels.map(p => ({
    id:p.dataset.panel, title:p.dataset.panel, done:p.dataset.panel === 'risk' && accepted,
  })), accounts:[]}};
  const context = vm.createContext({
    document:{readyState:'loading', addEventListener(){}, getElementById:byId,
      querySelectorAll(selector){return selector === '[data-panel]' ? panels : [];}},
    window:{addEventListener(){}},
    history:{replaceState(){}}, clearTimeout(){}, setTimeout(){}, AbortController,
    fetch:async (url, init) => {
      calls.push([url, init]);
      const body = url === '/api/wizard' ? summary : await request(url, init, summary);
      return {ok:body.ok, status:body.ok ? 200 : 409, json:async () => body};
    },
  });
  vm.runInContext(wizard.replace(/\}\)\(\);\s*$/, 'globalThis.ui={state,render,go,firstStep,acceptRisk,renderDownload,previewStarter,startStarter};})();'),context);
  context.ui.render(summary);
  return {ui:context.ui, byId, calls, panels, summary};
}
function desktopEnv() {
  const byId = nodes(), calls = [];
  const first = desktop.indexOf('function resourceSize('), last = desktop.indexOf('function wireParity(');
  assert(first >= 0 && last > first);
  let fail = false;
  const parity = {summary:{onboarding:{ready:false}}, starter:{}, offer:null};
  const context = vm.createContext({
    parity, byId, state:{page:'settings'}, window:{clearTimeout(){}}, document:{},
    setText:(id,message)=>{byId(id).textContent=message;},
    parityMsg:(id,message,bad)=>{byId(id).textContent=message;byId(id).bad=!!bad;},
    friendlyError:e=>e.message,
    parityApi:async (url, body) => {
      calls.push([url,body]);
      if (url === '/api/wizard/starter/plan') return {approval:'fixture',bytes:2048,accountCount:2};
      if (url === '/api/wizard/starter/start') return {running:true,stage:'download',bytes:1024,total:2048};
      if (url === '/api/wizard/starter/cancel') return {ok:true,message:'已取消'};
      if (fail) throw new Error('读取失败');
      return {starterTask:{running:true,stage:'download',bytes:1024,total:2048},resourceCleanup:{freedBytes:1024}};
    },
  });
  vm.runInContext(desktop.slice(first,last),context);
  return {...context, byId, calls, fail(){fail=true;}};
}
async function test(name, fn) {
  try { await fn(); passed++; } catch(error) { error.message = name + ': ' + error.message; throw error; }
}
(async ()=>{
  await test('retired capture, self-build and manual cleanup entries are absent',()=>{
    const combined = ['wizard.html','wizard.js','desktop.html','desktop.js','xiaoguang.html','xiaoguang.js','w4b.js']
      .map(source).join('\n');
    assert.doesNotMatch(combined, /录图|自建与录图|遇境采集|检查 MuMu|构建地图目录|补生成道具形状|\/api\/capture|reset_cleanup|\/wizard\/(?:mumu|apk|props|capture|catalog)\b/);
    assert.match(combined,/开局数据与地形/); assert.match(source('xiaoguang.html'),/href="\/wizard#starter">准备开局数据/);
  });
  await test('risk controls, notice and ordering are explicit in markup',()=>{
    assert.match(markup, /<ol class='wz-steps' id='wz-steps'>\s*<li data-step='risk'>/);
    assert.match(markup, /data-panel='risk'[^>]*>[\s\S]*不得使用主号/);
    assert.match(markup, /type='checkbox' id='wz-risk-accept' disabled/);
    assert.match(markup, /id='wz-risk-save' disabled/);
  });
  await test('even direct navigation to finish cannot skip risk',()=>{
    const e=wizardEnv(false);e.ui.go('finish');assert.equal(e.ui.state.step,'risk');
    assert.equal(e.byId('wz-next').disabled,true);
    assert.equal(e.panels.filter(p=>!p.hidden).map(p=>p.dataset.panel).join(), 'risk');
  });
  await test('unchecked risk never sends a request',async()=>{
    const e=wizardEnv(false);assert.equal(await e.ui.acceptRisk(),false);assert.equal(e.calls.length,0);
  });
  await test('checked consent is saved as true, then confirmed by refreshed backend',async()=>{
    const e=wizardEnv(false,async(url,init,summary)=>{
      assert.equal(url,'/api/consent');assert.equal(init.method,'POST');assert.deepEqual(JSON.parse(init.body),{accepted:true});
      summary.onboarding.steps[0].done=true; return {ok:true};
    });
    e.byId('wz-risk-accept').checked=true;assert.equal(await e.ui.acceptRisk(),true);
    assert.equal(e.ui.state.step,'service');assert.equal(e.byId('wz-risk-choice').hidden,true);
  });
  await test('failed persistence does not advance',async()=>{
    const e=wizardEnv(false,async()=>({ok:false,message:'本机写入失败'}));e.byId('wz-risk-accept').checked=true;
    assert.equal(await e.ui.acceptRisk(),false);assert.equal(e.ui.state.step,'risk');
    assert.match(e.byId('wz-risk-state').textContent,/本机写入失败/);
  });
  await test('prior confirmed users advance without submitting',()=>{
    const e=wizardEnv(true);assert.equal(e.ui.firstStep(e.summary),'service');e.ui.go('service');
    assert.equal(e.ui.state.step,'service');assert.equal(e.calls.length,0);
    assert.equal(e.byId('wz-risk-choice').hidden,true);
  });
  await test('idle status is not a task and does not clear an offered plan',()=>{
    const e=wizardEnv(true);e.ui.state.offer={approval:'fixture'};e.ui.renderDownload({});
    assert.equal(e.ui.state.offer.approval,'fixture');
  });
  await test('unknown or invalid progress is indeterminate',()=>{
    const e=wizardEnv(true);
    e.ui.renderDownload({running:true,stage:'download',total:20,bytes:NaN});
    assert.equal(e.byId('wz-starter-progress').value,null);
  });
  await test('download total reached is not final 100%; old data remains while validation runs',()=>{
    const e=wizardEnv(true);
    e.ui.renderDownload({running:true,stage:'download',total:20,bytes:20});
    assert.equal(e.byId('wz-starter-progress').value,99);
    e.ui.renderDownload({running:true,stage:'install',message:'验证中'});
    assert.equal(e.byId('wz-starter-progress').value,null);
    assert.equal(e.byId('wz-starter-cancel').hidden,true);
  });
  await test('terminal failure remains visible without fake successful progress',()=>{
    const e=wizardEnv(true);
    e.ui.renderDownload({ok:false,running:false,stage:'done',message:'缺少地形文件；请重试'});
    assert.equal(e.byId('wz-starter-progress').hidden,true);
    assert.match(e.byId('wz-starter-msg').textContent,/缺少地形文件/);
  });
  await test('starter wizard normalizes negative and valid progress',()=>{
    const e=wizardEnv(true);
    e.ui.renderDownload({running:true,stage:'download',total:20,bytes:-1});
    assert.equal(e.byId('wz-starter-progress').value,0);
    e.ui.renderDownload({running:true,stage:'download',total:20,bytes:10});
    assert.equal(e.byId('wz-starter-progress').value,50);
    e.ui.renderDownload({ok:true,running:false,stage:'done'});
    assert.equal(e.byId('wz-starter-progress').value,100);
  });
  await test('desktop download requires preview then explicit start with one-use token',async()=>{
    const e=desktopEnv();e.syncResourceButtons();await e.resourceAction('start');assert.equal(e.calls.length,0);
    await e.resourceAction('plan');assert.equal(e.byId('resource-starter-start').hidden,false);
    assert.match(e.byId('resource-starter-size').textContent,/2.0 KiB.*2 个游戏号/);
    await e.resourceAction('start');assert.equal(e.calls[1][0],'/api/wizard/starter/start');
    assert.deepEqual(JSON.parse(JSON.stringify(e.calls[1][1])),{approval:'fixture',confirm:true});
    assert.equal(e.byId('resource-starter-progress').value,50);
    assert.equal(e.byId('resource-starter-cancel').hidden,false);
    assert.match(e.byId('resource-cleanup-freed').textContent,/1.0 KiB/);
  });
  await test('desktop status transport failure clears previous success and disables start',async()=>{
    const e=desktopEnv();await e.loadResources();e.fail();await e.loadResources();
    assert.equal(e.byId('resource-starter-progress').hidden,true);
    assert.equal(e.byId('resource-starter-plan').disabled,true);
    assert.match(e.byId('resources-feedback').textContent,/读取失败/);
  });
  console.log(JSON.stringify({passed,failed:0}));
})().catch(error=>{console.error(error);process.exitCode=1;});
