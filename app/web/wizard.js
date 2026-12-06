/* 小光首次安装向导：先确认风险，再准备开局数据。 */
(function () {
  "use strict";

  const DEFAULT_STEPS = ["risk", "service", "login", "starter", "ai", "owner", "finish"];
  const state = { summary: null, step: "risk", aiFilled: false, pending: "", riskConfirmed: false };

  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  // Native title-bar controls only; this bridge cannot read files or credentials.
  function setupWindowControls() {
    const controls = document.getElementById("window-controls") || document.querySelector(".window-controls");
    if (!controls) return;
    const defs = [["win-min", "minimize"], ["win-max", "toggle_maximize"], ["win-close", "close"]];
    const api = window.pywebview && window.pywebview.api;
    let available = 0;
    defs.forEach(([id, method]) => {
      const button = document.getElementById(id);
      if (!button) return;
      const enabled = !!(api && typeof api[method] === "function");
      button.disabled = !enabled;
      if (enabled) available += 1;
      if (button.dataset.nativeWired === "true") return;
      button.dataset.nativeWired = "true";
      button.addEventListener("click", () => {
        const current = window.pywebview && window.pywebview.api;
        if (!current || typeof current[method] !== "function") return;
        try {
          const result = current[method]();
          if (result && typeof result.catch === "function") result.catch(() => {});
        } catch (_) {}
      });
    });
    controls.hidden = available === 0;
  }

  function setupMotionPreference() {
    try {
      const value = window.localStorage.getItem("xg.desktop.motion");
      if (["auto", "soft", "off"].includes(value)) document.documentElement.setAttribute("data-motion", value);
    } catch (_) {}
  }

  async function api(path, opts) {
    const init = Object.assign({ credentials: "same-origin", cache: "no-store" }, opts || {});
    if (init.body && typeof init.body !== "string") {
      init.headers = Object.assign({ "Content-Type": "application/json" }, init.headers || {});
      init.body = JSON.stringify(init.body);
    }
    const timeoutMs = init.timeoutMs; delete init.timeoutMs;
    const controller = Number.isFinite(timeoutMs) ? new AbortController() : null;
    if (controller) init.signal = controller.signal;
    const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : null;
    try {
      const r = await fetch(path, init);
      let body = {};
      try { body = await r.json(); } catch (e) { body = null; }
      if (!body || typeof body !== "object") {
        body = { ok: false, message: "本机服务返回异常。请重新打开小光后重试。" };
      }
      if (r.ok === false && !Array.isArray(body)) body.ok = false;
      body.__http = r.status;
      return body;
    } finally { if (timer !== null) clearTimeout(timer); }
  }

  function showResult(el, text, ok) {
    if (!el) return;
    el.hidden = false;
    el.className = "wz-result " + (ok ? "ok" : "bad");
    el.textContent = text || "";
  }

  function retryState(button, failed) {
    if (!button) return;
    if (!button.dataset.wzOriginalLabel) button.dataset.wzOriginalLabel = button.textContent;
    button.textContent = failed ? "重试 · " + button.dataset.wzOriginalLabel : button.dataset.wzOriginalLabel;
  }

  function bindAction(buttonId, run, messageId, hint) {
    const button = $(buttonId);
    if (!button) return;
    let active = false;
    button.addEventListener("click", async () => {
      if (active) return;
      active = true;
      retryState(button, false);
      try {
        if (await run() === false) retryState(button, true);
      } catch (_) {
        button.disabled = false;
        retryState(button, true);
        const el = $(messageId);
        const message = hint || "本机服务未返回结果。等待片刻后点“重试”；仍失败请重新打开小光。";
        if (messageId === "wz-starter-msg" || (el && el.classList.contains("wz-result"))) showResult(el, message, false);
        else if (el) el.textContent = message;
      } finally { active = false; }
    });
  }

  function stepRows(s) {
    const byId = new Map((s.onboarding?.steps || s.steps || []).map(x => [x.id, x]));
    const signedIn = !!window.XGServiceAccountStatus?.authenticated;
    return DEFAULT_STEPS.map(id => {
      const row = byId.get(id) || {id, done: false, title: id === "risk" ? "风险告知" : ""};
      return id === "service" ? {...row, done: signedIn || !!s.onboarding?.ready || row.done} : row;
    });
  }

  function firstStep(s) {
    return (stepRows(s).find(x => !x.done) || {id: "finish"}).id;
  }

  function go(id, push) {
    if (!DEFAULT_STEPS.includes(id)) id = firstStep(state.summary || {});
    if (!state.riskConfirmed) id = "risk";
    state.step = id;
    document.querySelectorAll("[data-panel]").forEach((p) => { p.hidden = p.dataset.panel !== id; });
    document.querySelectorAll("#wz-steps li").forEach((li) => {
      const active = li.dataset.step === id;
      li.classList.toggle("active", active);
      if (active) li.setAttribute("aria-current", "step");
      else li.removeAttribute("aria-current");
    });
    if (push !== false) {
      state.initialTarget = "";
      history.replaceState(null, "", "#" + id);
    }
    const index = DEFAULT_STEPS.indexOf(id);
    $("wz-prev").disabled = index <= 0;
    $("wz-next").disabled = !state.riskConfirmed || index >= DEFAULT_STEPS.length - 1;
    $("wz-footer-note").textContent = "";
    if (id === "ai" && !state.aiFilled) loadAI().catch(() => {
      state.aiFilled = false;
      $("wz-ai-msg").textContent = "读取 AI 设置失败。请重新进入这一步重试，也可以手动填写。";
    });
    if (id === "login") ensureDevice();
    if (id === "starter" && $("wz-starter-plan")) {
      window.StarterBundle?.attach({anchor:"wz-starter-plan",active:()=>state.step==="starter"&&!document.hidden,
        onTask:task=>{const was=state.starterRunning;renderDownload(task);
          if(was && !task?.running && task?.stage==="done")refresh().catch(()=>{});}});
      pollStarter();
    }
    if (id === "data" && state.summary && state.summary.task) pollTask();
    if (id === "owner" && !state.personasLoaded) {
      state.personasLoaded = true;
      loadPersonas().catch(() => {
        state.personasLoaded = false;
        $("wz-owner-msg").textContent = "人设未加载；重新进入这一步可重试读取。";
      });
    }
    if (id === "finish") renderSummary();
  }

  function render(summary) {
    if (!summary || summary.ok === false) return;
    state.summary = summary;
    const byId = {};
    (summary.steps || []).forEach((s) => { byId[s.id] = s; });
    const rows = stepRows(summary);
    rows.forEach(s => { byId[s.id] = s; });
    state.riskConfirmed = byId.risk?.done === true;
    syncRisk();
    if (!state.riskConfirmed && state.step !== "risk") go("risk");
    document.querySelectorAll("#wz-steps li").forEach((li) => {
      const s = byId[li.dataset.step] || {};
      li.classList.toggle("done", !!s.done);
      li.title = s.done ? ("已完成" + (s.at ? "：" + s.at : "")) : (s.hint || "");
    });
    const doneCount = rows.filter(s => s.done).length;
    $("wz-badge").textContent = summary.completed ? "已完成" : ("已完成 " + doneCount + " / " + rows.length);
    if (summary.device) renderDevice(summary.device);
    if (summary.onboarding) renderStarter(summary.onboarding);
    const freed = summary.resourceCleanup?.freedBytes;
    $("wz-cleanup-freed").hidden = !Number.isSafeInteger(freed) || freed <= 0;
    $("wz-cleanup-freed").textContent = $("wz-cleanup-freed").hidden ? "" : "自动清理：已释放 " + sizeText(freed);
    renderSummary();
  }

  function renderSummary() {
    const s = state.summary;
    if (!s) return;
    $("wz-summary").innerHTML = stepRows(s).map((x) =>
      "<li>" + (x.done ? "✓ " : "· ") + esc(x.title) + (x.done ? "" : "（未完成）") + "</li>").join("");
  }

  async function refresh() {
    let s;
    try {
      s = await api("/api/wizard", { timeoutMs: 8000 });
    } catch (_) { s = { ok: false }; }
    const failed = s.ok === false || !Array.isArray(s.steps);
    if ($("wz-summary-error")) $("wz-summary-error").hidden = !failed;
    if (failed) {
      const expired = s.__http === 403;
      $("wz-badge").textContent = expired ? "请从小光启动器重新打开" : "未读取到安装状态";
      if ($("wz-summary-error-text")) $("wz-summary-error-text").textContent = expired ?
        "本机界面会话已失效。请关闭小光窗口，从启动器重新打开。" :
        "读取安装状态失败。请点“重试读取向导”；若仍失败，请关闭并重新打开小光。";
      return { ...s, ok: false };
    }
    const warning = $("wz-environment-warnings");
    if (warning) {
      warning.textContent = Array.isArray(s.environmentWarnings) ? s.environmentWarnings.join("\n") : "";
      warning.hidden = !warning.textContent;
    }
    render(s);
    return s;
  }

  function platform() {
    const el = document.querySelector("input[name=wz-platform]:checked");
    return el ? el.value : "android";
  }

  // 私有登录服务负责设备登记；这里仅展示连接状态。
  function deviceLine(d) {
    if (!d) return "正在检查…";
    if (d.managed) return d.message || "设备由私有登录服务管理";
    if (d.registered) {
      return "已注册（" + (d.device_name || "WindowsPC") + "，id 末 4 位 " +
        (d.device_id_tail || "----") + "）" + (d.platform === "ios" ? " · iOS 档" : "");
    }
    return d.message || "未注册（首次登录会自动注册）";
  }

  function renderDevice(r) {
    const d = (r && (r.current || r.device)) || {};
    const el = $("wz-device-status");
    if (!el) return;
    el.textContent = deviceLine(d);
    if (r && r.pool) el.title = "设备池：" + r.pool.total + " 台（安卓 " +
      r.pool.android + " / iOS " + r.pool.ios + "）";
  }

  async function ensureDevice() {
    try {
      const r = await api("/api/device/ensure", { method: "POST", body: { platform: platform() } });
      renderDevice(r);
      return r;
    } catch (e) {
      $("wz-device-msg").textContent = e.message || "登录服务连接失败，请重试";
      return null;
    }
  }

  async function reRegisterDevice() {
    const b = $("wz-device-register");
    b.disabled = true;
    $("wz-device-msg").textContent = "正在检查私有登录服务连接…";
    try {
      const r = await api("/api/device/register", { method: "POST",
        body: { platform: platform(), confirm: true } });
      renderDevice(r);
      $("wz-device-msg").textContent = r.message || (r.ok ? "服务连接正常" : "连接失败。请确认已配置服务并恢复联网后重试。");
      return !!r.ok;
    } catch (_) { $("wz-device-msg").textContent = "服务未回应。请检查网络和服务设置后重试。"; return false; }
    finally { b.disabled = false; }
  }

  function showRisk(info, retry) {
    if (!info) return;
    state.retry = retry || null;
    // 后台把短信号码/内容放在 verify（上行短信验证）或 device（设备风控）里，这里摊平
    const nested = info.verify || info.device || {};
    info = Object.assign({}, info, nested, {
      tips: nested.tips || info.tips || info.message,
      alt_number: nested.alt || info.alt_number || "",
    });
    const card = $("wz-risk-card");
    card.hidden = false;
    $("wz-risk-tips").textContent = info.tips || "按提示完成验证后回来重试。";
    const extra = $("wz-risk-extra");
    extra.innerHTML = "";
    const row = (label, value) => {
      const p = document.createElement("p");
      const b = document.createElement("strong");
      b.textContent = label + "：";
      const code = document.createElement("code");
      code.textContent = value;
      code.style.cssText = "font-size:1.15em;user-select:all;padding:2px 6px;border-radius:6px;background:rgba(0,0,0,.06)";
      const copy = document.createElement("button");
      copy.type = "button"; copy.className = "wz-btn"; copy.textContent = "复制";
      copy.style.marginLeft = "8px";
      copy.addEventListener("click", async () => {
        try { await navigator.clipboard.writeText(value); copy.textContent = "已复制"; }
        catch (e) { copy.textContent = "请手动选中复制"; }
      });
      p.append(b, code, copy);
      extra.appendChild(p);
    };
    const isSms = (info.risk === "sms_verify") || (!info.risk && info.content);
    if (isSms && (info.content || info.number)) {
      const how = document.createElement("p");
      how.textContent = "请用这个游戏号绑定的手机，编辑一条短信：内容填下面的“短信内容”，发到下面的号码。发完回来点“我已发送，继续验证”。";
      extra.appendChild(how);
      if (info.content) row("短信内容", info.content);
      if (info.number) row("发送到", info.number);
      if (info.alt_number && info.alt_number !== info.number) row("发不出去可试", info.alt_number);
      if (info.number) {
        const a = document.createElement("a");
        a.href = "sms:" + info.number + "?body=" + encodeURIComponent(info.content || "");
        a.textContent = "（在手机上打开本页时，可直接点这里打开发短信）";
        a.className = "wz-note";
        extra.appendChild(a);
      }
    }
    if (info.url) {
      const p = document.createElement("p");
      if (!isSms) {
        const how = document.createElement("p");
        how.textContent = "网易没有给可发送的验证码，而是要求账号本人在网易的页面上处理（例如换设备、或在网易大神 App 里做账号修复）。请点下面的链接看网易具体要求，处理完再点“处理完了，重新登录”。";
        extra.appendChild(how);
      }
      const a = document.createElement("a");
      a.href = info.url; a.target = "_blank"; a.rel = "noopener noreferrer";
      a.textContent = "打开网易的验证页面";
      p.appendChild(a);
      extra.appendChild(p);
    }
    if (!isSms) {
      const b = document.createElement("button");
      b.className = "wz-btn"; b.type = "button"; b.textContent = "处理完了，重新登录";
      b.addEventListener("click", async () => {
        $("wz-risk-card").hidden = true;
        if (state.retry) await state.retry();
      });
      extra.appendChild(b);
      return;
    }
    if (info.ticket) {
      const b = document.createElement("button");
      b.className = "wz-btn";
      b.type = "button";
      b.textContent = "我已发送，继续验证";
      b.addEventListener("click", async () => {
        b.disabled = true;
        $("wz-login-msg").textContent = "正在向网易确认…";
        const r = await api("/login/confirm-sms", { method: "POST", body: { ticket: info.ticket } });
        b.disabled = false;
        if (!r.ok) { $("wz-login-msg").textContent = r.message || "网易还没确认到短信，等一会儿再点一次"; return; }
        $("wz-risk-card").hidden = true;
        $("wz-login-msg").textContent = "验证通过，正在用刚才填的信息重新登录…";
        // 网易流程：上行短信验证通过后要再登录一次才拿到登录态（与服务器后台 riskSent 一致）
        if (r.account) { state.retry = null; await loginDone(); }
        else if (state.retry) await state.retry(); else await loginDone();
      });
      extra.appendChild(b);
    }
  }

  async function sendSms() {
    const mobile = $("wz-mobile").value.trim();
    if (!/^\d{11}$/.test(mobile)) { $("wz-login-msg").textContent = "手机号要 11 位数字，改正后重试。"; return false; }
    $("wz-login-msg").textContent = "正在连接私有登录服务…";
    if (!await ensureDevice()) { $("wz-login-msg").textContent = $("wz-device-msg").textContent || "登录服务暂不可用，请检查服务连接后重试。"; return false; }
    const r = await api("/login/send-sms", { method: "POST", body: { mobile: mobile, platform: platform() } });
    $("wz-login-msg").textContent = r.message || (r.ok ? "验证码已发出" : "发送失败");
    if (r.ok) { $("wz-step2").hidden = false; state.pending = r.pending || r.ticket || ""; }
    if (r.manual) showRisk({ tips: r.message, content: r.manual.content, number: r.manual.number });
    if (r.need_risk || r.risk) showRisk(r);
    return !!r.ok;
  }

  async function verifySms() {
    const r = await api("/login/verify", { method: "POST",
      body: { pending: state.pending || "", code: $("wz-code").value.trim() } });
    $("wz-login-msg").textContent = r.message || (r.ok ? "登录成功" : "登录失败");
    if (r.need_risk || r.risk) showRisk(r, verifySms);
    if (r.ok) await loginDone();
    return !!r.ok;
  }

  async function emailLogin() {
    if (state.loginBusy) return;
    state.loginBusy = true;
    try { return await emailLoginInner(); } finally { state.loginBusy = false; }
  }

  async function emailLoginInner() {
    $("wz-login-msg").textContent = "正在连接私有登录服务…";
    if (!await ensureDevice()) { $("wz-login-msg").textContent = $("wz-device-msg").textContent || "登录服务暂不可用，请检查服务连接后重试。"; return false; }
    const r = await api("/login/email", { method: "POST",
      body: { email: $("wz-email").value.trim(), password: $("wz-password").value, platform: platform(),
        remember: !!($("wz-remember") && $("wz-remember").checked) } });
    $("wz-login-msg").textContent = r.message || (r.ok ? "登录成功" : "登录失败");
    if (r.need_risk || r.risk) showRisk(r, emailLogin);
    if (r.ok) await loginDone();
    return !!r.ok;
  }

  async function loginDone() {
    if (state.summary && state.summary.onboarding) {
      $("wz-password").value = "";
      $("wz-code").value = "";
      state.retry = null;
      await refresh();
      $("wz-account-msg").textContent = "已添加，请从列表选用这个游戏号。";
      return true;
    }
    const r = await api("/api/wizard/login/done", { method: "POST", body: {} });
    $("wz-login-msg").textContent = r.message || (r.ok ? "这一步完成了" : "还没登录成功");
    if (r.ok) {
      $("wz-password").value = "";
      $("wz-code").value = "";
      state.retry = null;
      await refresh(); await ensureDevice();
    }
    return !!r.ok;
  }

  function renderStarter(flow) {
    const select = $("wz-account-choice"), plan = $("wz-starter-plan");
    if (!select || !plan) return;
    const ids = (flow.accounts || []).map(x => [x.id, x.alias]);
    const signature = JSON.stringify(ids);
    if (state.accountOptions !== signature) {
      const old = select.value;
      select.replaceChildren();
      for (const [id, alias] of ids) {
        const option = document.createElement("option");
        option.value = id; option.textContent = alias;
        select.append(option);
      }
      select.value = ids.some(x => x[0] === old) ? old : (flow.selected || (ids[0] || [])[0] || "");
      state.accountOptions = signature;
    }
    $("wz-account-select").disabled = !ids.length;
    if (state.offer && flow.selected !== state.offer.account) resetOffer();
    plan.disabled = !ids.length || !!state.starterRunning || !!state.previewing;
    if (!state.starterRunning && !state.starterSettled && !state.offer && !state.previewing && !state.pollError)
      $("wz-starter-msg").textContent = flow.ready ? "当前游戏号开局数据已可用，可检查其他游戏号和下载状态。" :
        (flow.checking ? "正在校验开局数据…" : "请查看下载大小，再为本机游戏号准备开局数据。");
  }

  async function selectGameAccount() {
    const account = $("wz-account-choice").value;
    if (!account) return false;
    const r = await api("/xiaoguang/accounts/select", { method: "POST", body: {account}, timeoutMs: 30000 });
    $("wz-account-msg").textContent = r.message || (r.ok ? "已选择" : "未能选择，请重试。");
    if (!r.ok) return false;
    resetOffer();
    state.starterSettled = false;
    await refresh();
    go("starter");
    return true;
  }

  function resetOffer() {
    state.offer = null;
    if ($("wz-starter-start")) $("wz-starter-start").hidden = true;
    if ($("wz-starter-size")) $("wz-starter-size").textContent = "";
  }

  function sizeText(n) {
    if (n < 1024) return n + " B";
    if (n < 1024 ** 2) return (n / 1024).toFixed(1) + " KiB";
    if (n < 1024 ** 3) return (n / (1024 ** 2)).toFixed(1) + " MiB";
    return (n / (1024 ** 3)).toFixed(2) + " GiB";
  }

  async function previewStarter() {
    resetOffer();
    state.previewing = true;
    state.starterSettled = true;
    const msg = $("wz-starter-msg");
    msg.className = "wz-note";
    let r;
    try {
      let ticket;
      const end = Date.now() + 10 * 60 * 1000;
      msg.textContent = "正在读取资源清单、校验本地缓存…";
      do {
        r = await api("/api/wizard/starter/plan", {method:"POST", body:{background:true, planId:ticket}, timeoutMs:8000});
        if (!r.planning) break;
        if (!r.planId || Date.now() >= end) {
          showResult(msg, "本机缓存预检时间过长，请检查磁盘后点“重试”。", false);
          return false;
        }
        ticket = r.planId;
        msg.textContent = "正在读取清单、校验本地缓存… 已用时 " + r.elapsedSeconds + " 秒";
        await new Promise(resolve => setTimeout(resolve, 1000));
      } while (true);
    } finally {
      state.previewing = false;
      if (state.summary?.onboarding) renderStarter(state.summary.onboarding);
    }
    if (!r.ok) showResult(msg, r.message || "预检未完成，请重试。", false);
    else msg.textContent = r.message || "";
    if (r.existing) { await refresh(); return true; }
    if (!r.ok || !r.approval || !Number.isSafeInteger(r.bytes) || r.bytes < 0) return false;
    state.offer = r;
    $("wz-starter-size").textContent = "本批包总大小：" + sizeText(r.bytes) + "（" + r.count +
      " 个包，已校验的缓存可复用；已有断点可续传）。" + (Number.isSafeInteger(r.accountCount) ? " 将处理 " + r.accountCount + " 个游戏号。" : "");
    $("wz-starter-start").hidden = false;
    return true;
  }

  function renderDownload(task) {
    if (!task || !task.stage || (!task.running && (state.offer || state.previewing))) return;
    if (task.running) resetOffer();
    state.starterRunning = !!task.running;
    state.starterSettled = !task.running;
    const p = $("wz-starter-progress");
    const measurable = Number.isSafeInteger(task.bytes) && Number.isSafeInteger(task.total) && task.total > 0;
    p.hidden = task.stage === "supplement" || (!task.running && task.ok !== true);
    if (task.running && (!["download","import"].includes(task.stage) || !measurable)) p.removeAttribute("value");
    else p.value = task.running ? Math.max(0, Math.min(99, 100 * task.bytes / task.total)) : 100;
    $("wz-starter-cancel").hidden = !task.running || !["download","import"].includes(task.stage);
    const failed = task.ok === false && !task.running;
    const msg = $("wz-starter-msg");
    const text = [task.message || "", task.stage === "import" ? task.label : "", ["download","import"].includes(task.stage) && measurable ?
      sizeText(Math.max(0, task.bytes)) + " / " + sizeText(task.total) : "", task.detail].filter(Boolean).join(" · ");
    msg.className = failed ? "wz-result bad" : "wz-note";
    msg.textContent = text;
    state.lastTransfer = task.running && measurable ? sizeText(task.bytes) + " / " + sizeText(task.total) : "";
    if (failed) retryState($("wz-starter-plan"), true);
    if (state.summary?.onboarding) renderStarter(state.summary.onboarding);
  }

  async function pollStarter() {
    if (state.pollBusy) return;
    clearTimeout(state.starterTimer);
    state.pollBusy = true;
    try {
      const r = await api("/api/wizard/starter", { timeoutMs: 8000 });
      if (!r.ok) throw new Error("status");
      if (state.pollError && !r.task?.stage && !state.offer && !state.previewing) {
        $("wz-starter-msg").className = "wz-note";
        $("wz-starter-msg").textContent = "已恢复读取状态。请查看下载大小。";
      }
      state.pollError = false;
      const wasRunning = state.starterRunning;
      renderDownload(r.task);
      if (wasRunning && !r.task?.running) await refresh();
    } catch (_) {
      state.pollError = true;
      if (!state.previewing)
        showResult($("wz-starter-msg"), "暂时读不到本机任务状态，将自动重试查询；这不代表下载失败。" +
          (state.lastTransfer ? " 上次状态（未更新）：" + state.lastTransfer : ""), false);
    } finally {
      state.pollBusy = false;
      if (state.step === "starter" && (state.pollError || state.starterRunning))
        state.starterTimer = setTimeout(pollStarter, 1000);
    }
  }

  async function startStarter() {
    if (!state.offer) return false;
    const approval = state.offer.approval;
    resetOffer();
    let r;
    try {
      r = await api("/api/wizard/starter/start", {
        method: "POST", body: {approval, confirm: true}, timeoutMs: 8000
      });
    } catch (_) {
      // A timeout is not proof that the worker failed to start. Reattach without submitting again.
      await pollStarter();
      if (state.starterRunning) return true;
      showResult($("wz-starter-msg"), "未确认任务是否启动；请重试查询，或重新查看大小。", false);
      return false;
    }
    if (!r.ok) { showResult($("wz-starter-msg"), r.message || "请重新查看大小并确认。", false); return false; }
    renderDownload(r);
    await pollStarter();
    return true;
  }

  // ---------------------------------------------------------------- 第 7 步
  async function loadAI() {
    state.aiFilled = true;
    const p = await api("/xiaoguang/ai/providers");
    const cur = await api("/xiaoguang/ai");
    if (!Array.isArray(p.providers) || cur.ok === false) throw new Error("AI settings unavailable");
    $("wz-provider").innerHTML = p.providers.map((x) =>
      '<option value="' + esc(x.id) + '">' + esc(x.name) + "</option>").join("");
    const pick = (cur && cur.provider) || "deepseek";
    $("wz-provider").value = pick;
    $("wz-key-hint").textContent = (cur && cur.key_hint) || "未设置";
    $("wz-model").value = (cur && cur.model) || "";
    await fillProvider(cur && cur.base_url);
  }

  async function fillProvider(base) {
    const p = await api("/xiaoguang/ai/providers");
    const id = $("wz-provider").value;
    const item = (p.providers || []).find((x) => x.id === id) || {};
    $("wz-provider-note").textContent = item.note || "";
    $("wz-base").value = base || item.base_url || "";
    if (item.needs_key === false) $("wz-key-hint").textContent = "这个服务商不需要 Key";
  }

  async function aiModels() {
    $("wz-models-msg").textContent = "正在拉…";
    const r = await api("/xiaoguang/ai/models", { method: "POST", body: aiPayload() });
    if (!r.ok) { $("wz-models-msg").textContent = r.error || r.message || "读取失败。请检查地址和 Key 后重试，或手填模型。"; return false; }
    const list = r.models || [];
    $("wz-model-list").innerHTML = list.map((m) => '<option value="' + esc(m) + '"></option>').join("");
    // 原生 datalist 在部分环境里展不开，这里同时渲染一个真正可点的列表。
    const menu = $("wz-model-menu");
    menu.innerHTML = list.map((m) => '<button type="button" class="wz-menu-item" data-v="' + esc(m) + '">' + esc(m) + "</button>").join("");
    menu.hidden = list.length === 0;
    $("wz-models-msg").textContent = "拉到 " + list.length + " 个，点下面的列表选一个";
    if (!$("wz-model").value && list.length) $("wz-model").value = list[0];
    return true;
  }

  function aiPayload() {
    return { provider: $("wz-provider").value, base_url: $("wz-base").value.trim(),
      model: $("wz-model").value.trim(), key: $("wz-key").value };
  }

  async function aiTest() {
    $("wz-ai-msg").textContent = "正在测试…";
    const r = await api("/xiaoguang/ai/test", { method: "POST", body: aiPayload() });
    $("wz-ai-msg").textContent = r.ok ? (r.tool_support ? "支持工具调用" : "不支持工具调用，建议换模型") :
      (r.message || r.error || "测试失败");
    showResult($("wz-ai-result"), r.ok ?
      ("回复：" + (r.reply || "") + "\n耗时：" + (r.elapsed_s || "?") + " 秒；工具调用：" + (r.tool_support ? "支持" : "不支持")) :
      (r.message || r.error || "测试失败"), !!r.ok);
    return !!r.ok;
  }

  async function aiSave() {
    $("wz-ai-msg").textContent = "正在保存…";
    const r = await api("/xiaoguang/ai", { method: "POST", body: aiPayload() });
    $("wz-ai-msg").textContent = r.message || (r.ok ? "已保存" : "保存失败");
    if (r.ok) { $("wz-key").value = ""; await refresh(); }
    return !!r.ok;
  }

  async function aiDone() {
    const r = await api("/api/wizard/ai/done", { method: "POST", body: {} });
    $("wz-ai-msg").textContent = r.message || (r.ok ? "这一步完成了" : "还没配齐");
    if (r.ok) await refresh();
    return !!r.ok;
  }

  // ---------------------------------------------------------------- 第 8 步
  let friendsRecovering = false;
  async function recoverFriends() {
    if (friendsRecovering) return;
    if (!window.confirm("恢复会话会续期当前小光账号，可能使游戏里的旧登录退出。请确认已在游戏客户端退出小光账号，再继续。")) return;
    friendsRecovering = true;
    const button = $("wz-friends-recover");
    const refreshButton = $("wz-friends-refresh");
    if (button) button.disabled = true;
    if (refreshButton) refreshButton.disabled = true;
    $("wz-friends-msg").textContent = "正在恢复会话，请等待；此操作只提交一次，最多约 6 分钟。";
    try {
      const r = await api("/renew", { method: "POST", body: { confirm: true, source: "friends" } });
      if (!r.ok) {
        $("wz-friends-msg").textContent = r.message || r.detail || "恢复未完成，请查看登录验证提示。";
        return;
      }
      await refreshFriends();
    } catch (e) {
      $("wz-friends-msg").textContent = "恢复结果尚未确认：" + (e.message || "网络连接中断") + "；不会自动重复提交。";
    } finally {
      friendsRecovering = false;
      if (button) button.disabled = false;
      if (refreshButton) refreshButton.disabled = false;
    }
  }

  async function refreshFriends() {
    $("wz-friends-msg").textContent = "正在读好友…";
    const r = await api("/friends");
    const recoveryButton = $("wz-friends-recover");
    if (recoveryButton) recoveryButton.hidden = r.recoverable !== true;
    const list = $("wz-friends");
    list.innerHTML = "";
    const rows = r.friends || r.rows || r.list || (Array.isArray(r) ? r : []);
    if (!r.ok) { $("wz-friends-msg").textContent = r.message || "读不到好友。请先完成游戏号登录，再重试。"; return false; }
    if (!rows.length) { $("wz-friends-msg").textContent = "好友列表是空的：先在游戏里互加好友，再重试。"; return false; }
    $("wz-friends-msg").textContent = "点一个好友选为主人。";
    rows.forEach((f) => {
      const li = document.createElement("li");
      const name = f.name || f.nickname || f.alias || (f.uuid || "").slice(0, 8);
      li.innerHTML = "<span>" + esc(name) + "</span><small>" + esc((f.uuid || "").slice(0, 8)) + "</small>";
      const b = document.createElement("button");
      b.className = "wz-btn quiet";
      b.type = "button";
      b.textContent = "选择";
      b.addEventListener("click", () => {
        $("wz-owner-uuid").value = f.uuid || "";
        list.querySelectorAll("li").forEach((x) => x.classList.remove("sel"));
        li.classList.add("sel");
      });
      li.appendChild(b);
      list.appendChild(li);
    });
    return true;
  }

  async function loadPersonas() {
    const r = await api("/personas");
    const sel = $("wz-persona");
    const rows = r.personas || r.rows || [];
    if (Array.isArray(rows)) {
      rows.forEach((p) => {
        const o = document.createElement("option");
        o.value = p.id || p.name || "";
        o.textContent = p.name || p.id || "人设";
        sel.appendChild(o);
      });
    }
  }

  async function ownerSave() {
    const r = await api("/api/wizard/owner", { method: "POST", body: {
      uuid: $("wz-owner-uuid").value.trim(), title: $("wz-title").value.trim(),
      persona: $("wz-persona").value } });
    $("wz-owner-msg").textContent = r.message || (r.ok ? "已保存" : "保存失败");
    if (r.ok) await refresh();
    return !!r.ok;
  }

  // ---------------------------------------------------------------- 第 9 步
  async function finishWizard() {
    if (!state.riskConfirmed) { go("risk"); return false; }
    const b = $("wz-finish");
    b.disabled = true;
    try {
      const r = await api("/api/wizard/finish", { method: "POST", body: {} });
      if (!r.ok) { $("wz-finish-msg").textContent = r.message || "还没完成。请补齐未完成步骤再重试。"; await refresh(); return false; }
      $("wz-finish-msg").textContent = "完成，正在让小光上线…";
      const start = await api("/xiaoguang/start", { method: "POST", body: {} });
      $("wz-finish-msg").textContent = start.ok ? "已提交上线，正在回遇境（约半分钟）。" :
        (start.message || "上线未完成，请在主界面确认状态后重试。");
      if (start.ok) setTimeout(() => { location.href = "/desktop"; }, 1200);
      return !!start.ok;
    } finally { b.disabled = false; }
  }

  // ---------------------------------------------------------------- 绑定
  function syncRisk() {
    const risk = stepRows(state.summary || {})[0];
    $("wz-risk-choice").hidden = state.riskConfirmed;
    $("wz-risk-save").hidden = state.riskConfirmed;
    $("wz-risk-accept").disabled = !state.summary || state.riskConfirmed || !!state.riskSaving;
    $("wz-risk-save").disabled = $("wz-risk-accept").disabled || !$("wz-risk-accept").checked;
    $("wz-next").disabled = !state.riskConfirmed || state.step === "finish";
    if (!state.riskSaving)
      $("wz-risk-state").textContent = state.riskConfirmed ? "已同意（" + (risk.at || "已记录") + "）。" :
        (state.summary ? "请先阅读并勾选确认。" : "读取同意状态…");
  }

  async function acceptRisk() {
    if (state.riskConfirmed || state.riskSaving || !$("wz-risk-accept").checked || !state.summary) return false;
    state.riskSaving = true;
    syncRisk();
    $("wz-risk-state").textContent = "正在保存…";
    let error = "";
    try {
      const response = await api("/api/consent", {method:"POST", body:{accepted:true}, timeoutMs:8000});
      if (!response.ok) {
        error = response.message || "未能保存同意状态，请重试。";
        return false;
      }
      const summary = await refresh();
      if (!state.riskConfirmed || !summary.ok) {
        error = "同意状态未确认，请重试。";
        return false;
      }
      go(firstStep(summary));
      return true;
    } finally {
      state.riskSaving = false;
      syncRisk();
      if (error) $("wz-risk-state").textContent = error;
    }
  }

  function bind() {
    syncRisk();
    $("wz-risk-accept").addEventListener("change", syncRisk);
    bindAction("wz-risk-save", acceptRisk, "wz-risk-state");
    function navigate(id) {
      if (state.summary?.onboarding && DEFAULT_STEPS.includes(id)) {
        const target = DEFAULT_STEPS.indexOf(id);
        const missing = stepRows(state.summary).slice(0, target).find(row => !row.done);
        if (missing) {
          go(missing.id);
          $("wz-footer-note").textContent = "先完成：" + missing.title;
          return;
        }
      }
      go(id);
    }
    document.querySelectorAll("#wz-steps li").forEach((li) => {
      li.addEventListener("click", () => navigate(li.dataset.step));
      if (!li.querySelector("button,a")) {
        li.tabIndex = 0;
        li.setAttribute("role", "button");
        li.addEventListener("keydown", (event) => {
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
          navigate(li.dataset.step);
          }
        });
      }
    });
    $("wz-prev").addEventListener("click", () => go(DEFAULT_STEPS[Math.max(0, DEFAULT_STEPS.indexOf(state.step) - 1)]));
    $("wz-next").addEventListener("click", () => navigate(DEFAULT_STEPS[Math.min(DEFAULT_STEPS.length - 1, DEFAULT_STEPS.indexOf(state.step) + 1)]));
    bindAction("wz-account-select", selectGameAccount, "wz-account-msg");
    bindAction("wz-starter-plan", previewStarter, "wz-starter-msg");
    bindAction("wz-starter-start", startStarter, "wz-starter-msg");
    bindAction("wz-starter-cancel", async () => {
      const r = await api("/api/wizard/starter/cancel", { method: "POST", body: {}, timeoutMs: 8000 });
      if (!r.ok) {
        $("wz-starter-msg").textContent = r.message || "取消未完成，请刷新状态后重试。";
        return false;
      }
      $("wz-starter-msg").textContent = r.message || "";
      await pollStarter();
      return true;
    }, "wz-starter-msg");

    $("wz-tab-sms").addEventListener("click", () => {
      $("wz-pane-sms").hidden = false; $("wz-pane-email").hidden = true;
      $("wz-tab-sms").classList.add("active"); $("wz-tab-email").classList.remove("active");
    });
    $("wz-tab-email").addEventListener("click", () => {
      $("wz-pane-sms").hidden = true; $("wz-pane-email").hidden = false;
      $("wz-tab-email").classList.add("active"); $("wz-tab-sms").classList.remove("active");
    });
    bindAction("wz-send", sendSms, "wz-login-msg",
      "未确认短信是否发送。有收到验证码就用当前验证码；没有收到时稍后重试。");
    bindAction("wz-verify", verifySms, "wz-login-msg", "登录结果未确认。先检查账号状态，再用当前有效验证码重试。");
    bindAction("wz-email-btn", emailLogin, "wz-login-msg", "登录结果未确认。请检查账号状态和服务连接后重试。");
    bindAction("wz-login-done", loginDone, "wz-login-msg");
    bindAction("wz-device-register", reRegisterDevice, "wz-device-msg");

    $("wz-provider").addEventListener("change", () => fillProvider("").catch(() => {
      $("wz-ai-msg").textContent = "读取服务商配置失败；可以手填地址，也可以切换服务商后重试。";
    }));
    bindAction("wz-models", aiModels, "wz-models-msg");
  $("wz-model").addEventListener("focus", () => {
    const m = $("wz-model-menu");
    if (m && m.innerHTML.trim()) m.hidden = false;
  });
  $("wz-model-menu").addEventListener("click", (e) => {
    const b = e.target.closest(".wz-menu-item");
    if (!b) return;
    $("wz-model").value = b.dataset.v || "";
    $("wz-model-menu").hidden = true;
  });
  document.addEventListener("click", (e) => {
    const menu = $("wz-model-menu");
    if (!menu) return;
    if (!e.target.closest("#wz-model-menu") && e.target.id !== "wz-model") menu.hidden = true;
  });
    bindAction("wz-ai-test", aiTest, "wz-ai-msg", "接口未响应。请核对服务地址、代理和模型，再重试。");
    bindAction("wz-ai-save", aiSave, "wz-ai-msg");
    bindAction("wz-ai-done", aiDone, "wz-ai-msg");

    bindAction("wz-friends-refresh", refreshFriends, "wz-friends-msg");
    const recoveryButton = document.createElement("button");
    recoveryButton.id = "wz-friends-recover";
    recoveryButton.type = "button";
    recoveryButton.className = "wz-btn quiet";
    recoveryButton.textContent = "恢复会话并重试";
    recoveryButton.hidden = true;
    recoveryButton.addEventListener("click", recoverFriends);
    $("wz-friends-refresh").insertAdjacentElement("afterend", recoveryButton);

    bindAction("wz-owner-save", ownerSave, "wz-owner-msg");
    bindAction("wz-finish", finishWizard, "wz-finish-msg", "上线结果未确认。请从主界面检查状态，确认未上线后再重试。");
  }

  async function boot() {
    setupMotionPreference();
    setupWindowControls();
    window.addEventListener("pywebviewready", setupWindowControls);
    bind();
    let initialized = false;
    async function load() {
      const s = await refresh();
      if (!s || s.ok === false) return false;
      if (!initialized) {
        initialized = true;
        state.initialTarget = (location.hash || "").replace("#", "");
        go(approvedTarget(s) || firstStep(s), false);
        setInterval(refresh, 5000);
      }
      return true;
    }
    if ($("wz-summary-retry")) $("wz-summary-retry").addEventListener("click", load);
    await load();
  }

  function approvedTarget(summary) {
    const index = DEFAULT_STEPS.indexOf(state.initialTarget);
    return index > 0 && stepRows(summary).slice(0, index).every(row => row.done) ? state.initialTarget : "";
  }

  window.addEventListener("xg-service-account-status", () => {
    if (!state.summary?.onboarding) return;
    render(state.summary);
    const target = state.step === "service" && approvedTarget(state.summary);
    if (target) go(target);
  });
  window.addEventListener("xg-service-account-changed", async () => {
    resetOffer();
    const s = await refresh();
    if (state.step === "service" && s?.onboarding && window.XGServiceAccountStatus?.authenticated)
      go(firstStep(s));
  });

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})();
