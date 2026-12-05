(() => {
  'use strict';
  const main = document.querySelector('main');
  if (!main) return;
  const panel = document.createElement('aside');
  panel.className = 'notice';
  panel.hidden = true;
  panel.setAttribute('aria-label', '按需下载地图地形');
  const caption = document.createElement('p');
  caption.setAttribute('role', 'status');
  const bar = document.createElement('progress');
  bar.setAttribute('aria-label', '地形下载进度');
  const action = document.createElement('button');
  action.className = 'btn btn-small';
  action.type = 'button';
  panel.append(caption, bar, action);
  main.prepend(panel);

  let current = {}, busy = false, loading = false, error = '';
  function size(n) {
    return `${(n / (1024 * 1024)).toFixed(2)} MiB（${n.toLocaleString('zh-CN')} 字节）`;
  }
  function render() {
    const {request, plan, job} = current;
    panel.hidden = !request;
    if (!request) return;
    const running = job?.state === 'running';
    bar.hidden = !running;
    if (running) {
      bar.max = Math.max(1, job.total);
      bar.value = job.done;
    }
    const labels = {failed: '下载未完成，可重试。', cancelled: '已取消，可重试。', done: '地形已下载。'};
    const note = error || (running ? `已下载 ${size(job.done)} / ${size(job.total)}` :
      plan ? `需下载 ${size(plan.total)}；确认后才开始。` :
        labels[job?.state] || '这张图的地形文件缺失或损坏，需要重新下载才能走动。');
    caption.textContent = `${request.scene}：${note}`;
    action.disabled = busy;
    action.hidden = job?.state === 'done';
    action.textContent = running ? '取消下载' : plan ? '确认下载' : job ? '重试并查看大小' : '查看下载大小';
  }
  async function call(suffix, data) {
    const options = {credentials: 'same-origin', cache: 'no-store'};
    if (data) Object.assign(options, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data)});
    const response = await fetch('/api/starter-terrain' + suffix, options);
    const result = await response.json();
    if (!response.ok || result.ok !== true) throw new Error(result.message || '本地地形服务暂不可用。');
    return result;
  }
  async function refresh() {
    if (loading || busy) return;
    loading = true;
    try {
      const status = await call('');
      if (status.request?.id !== current.request?.id) error = '';
      if (!busy) {
        current = status;
        render();
      }
    } catch (_) { /* optional; ordinary desktop features never depend on this */ }
    finally { loading = false; }
  }
  action.addEventListener('click', async () => {
    if (!current.request || busy) return;
    busy = true;
    error = '';
    const {request, plan, job} = current;
    const operation = job?.state === 'running' ? '/cancel' : plan ? '/start' : '/plan';
    render();
    try {
      const result = await call(operation, {id: request.id, ...(operation === '/start' ? {key: plan.key, confirm: true} : {})});
      if (result.plan) current.plan = result.plan;
      if (operation === '/start') Object.assign(current, {plan: null, job: {state: 'running', done: 0, total: plan.total}});
    } catch (exc) { error = exc.message; }
    finally {
      busy = false;
      render();
      refresh();
    }
  });
  refresh();
  window.setInterval(refresh, 2500);
})();
