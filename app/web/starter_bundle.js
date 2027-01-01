/* Shared by both step-four screens. All local actions use the same-origin session.
   URLs, filesystem paths and release metadata are never supplied by an action caller. */
(() => {
  "use strict";
  const path = "/api/wizard/starter/bundle";
  let current;
  const size = n => n >= 1024**2 ? (n / 1024**2).toFixed(1)+" MiB" :
    n >= 1024 ? (n / 1024).toFixed(1)+" KiB" : n+" B";
  async function rpc(body) {
    const controller = new AbortController(), timer = setTimeout(()=>controller.abort(), 8000);
    try {
      const opts = {credentials:"same-origin",cache:"no-store",signal:controller.signal};
      if (body !== undefined) Object.assign(opts,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
      const response=await fetch(path,opts), value=await response.json();
      if (!response.ok || !value?.ok) throw new Error(value?.message || "本机开局数据服务暂不可用，请重试。");
      return value;
    } finally {clearTimeout(timer);}
  }

  function attach(conf) {
    if (!conf.active()) return;
    if (current && current.anchor===conf.anchor) { current.wake(); return; }
    const anchor=document.getElementById(conf.anchor);
    if (!anchor) return;
    const wizard=conf.anchor==="wz-starter-plan";
    const buttonClass=wizard?"wz-btn":"btn";
    const noteClass=wizard?"wz-note":"mini-note";
    const row=anchor.parentElement;
    const panel=document.createElement("section");
    panel.setAttribute("aria-label","开局数据下载与导入");
    function text(kind,base){const n=document.createElement(kind);n.className=base||noteClass;return n;}
    function button(title,listener,primary=false) {
      const b=text("button",buttonClass+(primary?(wizard?" primary":" btn-primary"):""));
      b.type="button";b.textContent=title;b.addEventListener("click",listener);return b;
    }
    let model={}, inflight=false, acting=false, timer=null, kept="", label="", reqSeq=0;
    const git=button("自动下载（GitHub）",()=>act("github"),true);
    const quark=button("去夸克网盘下载（手动放入）",()=>act("quark"));
    row.insertBefore(git,anchor);row.insertBefore(quark,anchor);
    const file=text("p"), dir=text("input"), found=text("p"), note=text("p"), feedback=text("p");
    const copy=button("复制完整路径",async()=>{
      try {
        if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(dir.value);
        else {dir.select();if(!document.execCommand("copy"))throw Error();}
        say("已复制开局数据目录。");
      } catch (_) {dir.select();say("已选中完整路径，请按 Ctrl+C 复制。",true);}
    });
    dir.type="text";dir.readOnly=true;dir.style.width="100%";dir.setAttribute("aria-label","开局数据完整放置路径");
    const open=button("打开这个文件夹",()=>act("folder"));
    const refresh=button("刷新公告与检测",()=>act("refresh"));
    const manual=button("我放好了，开始导入",()=>act("import"));
    const gap=text("p"), list=text("details");const summary=text("summary"), names=text("p");
    summary.textContent="查看需要补齐的包";list.append(summary,names);
    const getMissing=button("确认从小光服务器补齐",()=>act("supplement"));
    const suggestion=text("p"), prune=text("p");
    const drop=button("删除已导入的整包",()=>act("delete"));
    const retain=button("保留（默认）",()=>{kept=model.task?.deleteId||""; draw();});
    const controls=text("div",wizard?"wz-actions":"action-row");
    controls.append(copy,open,refresh,manual);
    note.textContent="夸克手动下载：不用解压，直接把下载好的 .zip 放进下面的开局数据目录。已解压的 manifest.json 和 packs 文件夹也能导入，可放在一层同名文件夹内。程序也会在 Windows 的“下载”文件夹中查找同名 ZIP。";
    feedback.setAttribute("role","status");feedback.setAttribute("aria-live","polite");
    const pathTitle=text("p");pathTitle.textContent="固定放置目录：XiaoGuang.exe 所在文件夹下的“开局数据”。完整路径如下：";
    panel.append(file,note,pathTitle,dir,controls,found,suggestion,gap,list,getMissing,prune,retain,drop,feedback);
    row.insertAdjacentElement("afterend",panel);
    function say(s,bad=false){
      feedback.textContent=s;feedback.className=wizard?(bad?"wz-result bad":"wz-note"):(bad?"parity-feedback is-error":"mini-note");
    }
    function draw() {
      const t=model.task||{}, n=model.notice, p=model.probe||{};
      const bundled=!!p.bundled && t.code!=="bundle_local_digest";
      manual.textContent=bundled?"校验并导入随包数据":p.bundled?"按普通整包导入":"我放好了，开始导入";
      manual.className=buttonClass+(bundled?(wizard?" primary":" btn-primary"):"");
      git.hidden=quark.hidden=note.hidden=bundled;
      git.disabled=!n||acting||!!t.running;
      quark.disabled=!n||acting;
      const msg=n? "文件名："+n.fileName+"　整包大小："+size(n.size)+"（"+n.size.toLocaleString()+" 字节）":
        model.noticeError || (model.noticeLoading?"正在读取开局数据公告…":"暂未取得开局数据公告；仍可从小光服务器下载。");
      file.textContent=msg; file.className=!n&&model.noticeError?(wizard?"wz-result bad":"parity-feedback is-error"):noteClass;
      if(bundled){
        file.className=noteClass;
        file.textContent="已在安装目录找到 433999 随包文件，尚需校验。无需另下整包；请登录并联网核对清单。缺件将在确认后补齐。";
      }
      dir.value=p.folder||"";dir.placeholder="正在获取开局数据目录…";
      copy.disabled=!p.folder;open.disabled=!p.folder||acting;manual.disabled=!!t.running||acting;
      found.textContent=p.path?"已找到："+p.path : p.code==="bundle_incomplete"?"解压出的开局数据不完整：缺少 manifest.json 或 packs 文件夹。请放入完整 ZIP，或重新解压。":
        p.code==="bundle_folder_crowded"?"开局数据目录中的文件太多。请把无关文件移走后再试。":
        p.wrongName?"发现名称不符的 ZIP。请核对公告里的完整文件名。":
        p.code?"开局数据目录不可用，请确认安装目录有写入权限。":"尚未找到开局数据。放入后会自动检测，也可以点“我放好了，开始导入”。";
      suggestion.hidden=!t.suggestQuark;
      suggestion.textContent=t.suggestQuark?"GitHub 连接不稳定。可点击“去夸克网盘下载（手动放入）”，将文件放入上面显示的目录。若 GitHub 还在重试，请先取消原任务再导入。":"";
      const waiting=t.stage==="supplement"&&!t.running, ids=Array.isArray(t.missing)?t.missing:[];
      getMissing.hidden=gap.hidden=list.hidden=!waiting;getMissing.disabled=acting;
      if(waiting){
        gap.textContent=(t.outdatedBundle?"整包版本与当前在线清单不同。":"")+"需要从服务器补 "+ids.length+" 个包，约 "+size(t.missingBytes)+"。校验通过的开局数据不会重复下载。";
        names.textContent=ids.join("、")+(t.mismatch?.length?"；校验不符："+t.mismatch.join("、"):"");
      }
      const canDelete=t.ok&&!t.running&&t.deleteId&&t.deleteId!==kept;
      drop.hidden=retain.hidden=prune.hidden=!canDelete;drop.disabled=acting;retain.disabled=acting;
      if(canDelete)prune.textContent="开局数据已导入。是否删除开局数据目录里的整包"+(t.deleteName?"“"+t.deleteName+"”":"")+"以释放"+(Number.isSafeInteger(t.deleteBytes)?size(t.deleteBytes):"空间")+"？默认保留，不会删除已安装的数据。";
    }
    async function act(op){
      if(acting)return;
      acting=true;draw();
      try {
        const body={action:op};
        if(op==="github"||op==="quark")body.sha256=model.notice?.sha256;
        if(["github","import","supplement","delete"].includes(op))body.confirm=true;
        if(op==="import"&&model.probe?.bundled&&model.task?.code!=="bundle_local_digest")body.bundled=true;
        if(op==="supplement")body.approval=model.task?.supplementId;
        if(op==="delete")body.ticket=model.task?.deleteId;
        const response=await rpc(body);
        if(response.task){model=response;conf.onTask(response.task);}
        else if(response.stage){model.task=response;conf.onTask(response);}
        if(op==="delete"){kept=body.ticket;say("已删除开局数据目录中的整包；已安装数据未改变。");}
        else if(op==="quark")say("已请求系统默认浏览器打开夸克分享页。下载完成后请放入上方目录。");
        else if(op==="folder")say("已请求资源管理器打开开局数据目录。");
        else say(response.message||"正在读取开局数据状态…");
      } catch(e){say(e.message==="Failed to fetch"?"本机服务不可读，请重试。":e.message,true);}
      finally{acting=false;reqSeq++;draw();update();}
    }
    async function update(){
      if (inflight || acting || !conf.active())return;
      inflight=true;const seq=reqSeq;
      clearTimeout(timer);timer=null;
      try {
        const data=await rpc();
        if(seq===reqSeq&&!acting){
          model=data;
          if(data.task?.source && data.task.stage)conf.onTask(data.task);
          if(label==="query"){say("已恢复检测开局数据。");label="";}
          draw();
        }
      }catch(_){label="query";say("暂时读不到开局数据状态，将自动重试。仍可尝试从小光服务器下载。",true);}
      finally{inflight=false;if(conf.active()){timer=setTimeout(()=>{timer=null;update()}, model.task?.running?1000:2200);}}
    }
    current={anchor:conf.anchor,wake(){if(!timer&&!inflight&&!acting)update()}};
    draw(); update();
  }
  document.addEventListener("visibilitychange",()=>{if(!document.hidden)current?.wake();});
  window.StarterBundle = {attach};
})();

