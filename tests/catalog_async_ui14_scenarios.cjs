'use strict';
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict');
const web=path.join(__dirname,'../app/web');
const desktop=fs.readFileSync(path.join(web,'desktop.js'),'utf8');
const wizard=fs.readFileSync(path.join(web,'wizard.js'),'utf8');
function things(){
  const nodes=new Map();return id=>{
    if(!nodes.has(id))nodes.set(id,{value:0,hidden:false,textContent:'',replaceChildren(){},append(){},
      removeAttribute(name){if(name==='value')this.value=null;}});
    return nodes.get(id);
  };
}
function desktopRun(starter, onboarding){
  const id=things();
  const ctx={parity:{starter,summary:{onboarding}},byId:id,setText:(k,v)=>{id(k).textContent=v;},parityMsg:(k,v)=>{id(k).textContent=v||'';}};
  vm.runInNewContext(desktop.slice(desktop.indexOf('function resourceSize('),desktop.indexOf('async function loadResources('))+
    '\nrenderResources();',ctx);
  return id;
}
function wizardRun(flow, task){
  const id=things();
  const ctx={state:{summary:{onboarding:flow}},document:{createElement(){return {};}},$ : id,flow,task,retryState(){}};
  vm.runInNewContext(wizard.slice(wizard.indexOf('  function renderStarter('),wizard.indexOf('  async function pollStarter('))+
    '\nrenderStarter(flow); if(task)renderDownload(task);',ctx);
  return id;
}
let passed=0;
function check(fn){fn();passed++;}
const flow={accounts:[{id:'fixture-a',alias:'Example'}],selected:'fixture-a',checking:true};
const during={stage:'install',ok:true,running:true,message:'正在校验开局数据…'};
const failure={stage:'done',ok:false,running:false,message:'fixture validation failure'};
const done={stage:'done',ok:true,running:false,message:'开局数据校验完成'};
check(()=>{const ui=desktopRun({},flow);assert.match(ui('resource-starter-state').textContent,/正在校验/);assert.equal(ui('resource-starter-progress').hidden,true);});
check(()=>{const ui=desktopRun(during,flow);assert.equal(ui('resource-starter-progress').value,null);assert.equal(ui('resource-starter-cancel').hidden,true);});
check(()=>{const ui=desktopRun(failure,{...flow,ready:true});assert.equal(ui('resource-starter-state').textContent,failure.message);assert.equal(ui('resource-starter-progress').hidden,true);});
check(()=>{const ui=desktopRun(done,{...flow,ready:true});assert.equal(ui('resource-starter-progress').value,100);assert.equal(ui('resource-starter-progress').hidden,false);});
check(()=>{const ui=desktopRun({...done,ok:null},flow);assert.equal(ui('resource-starter-progress').hidden,true);});
check(()=>{const ui=desktopRun({stage:'download',running:true,bytes:3,total:5},flow);assert.equal(ui('resource-starter-progress').value,60);assert.equal(ui('resource-starter-cancel').hidden,false);});
check(()=>{const ui=wizardRun(flow);assert.match(ui('wz-starter-msg').textContent,/正在校验/);});
check(()=>{const ui=wizardRun(flow,{...during,account:'legacy-selected'});assert.equal(ui('wz-starter-progress').value,null);assert.equal(ui('wz-starter-plan').disabled,true);});
check(()=>{const ui=wizardRun({...flow,ready:true},failure);assert.equal(ui('wz-starter-msg').textContent,failure.message);assert.equal(ui('wz-starter-progress').hidden,true);});
check(()=>{const ui=wizardRun({...flow,ready:true},done);assert.equal(ui('wz-starter-progress').value,100);assert.equal(ui('wz-starter-plan').disabled,false);});
console.log(JSON.stringify({passed,failed:0}));
