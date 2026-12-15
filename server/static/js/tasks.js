/* 任务中心：列表 / 筛选 / 重试 */
(function () {
  'use strict';

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g,
      c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  const KINDS = { collect_inventory: '硬件采集', install_drivers: '驱动修复' };
  const STATUSES = {
    pending: ['', '排队中'], dispatched: ['run', '已下发'],
    succeeded: ['ok', '成功'], failed: ['warn', '失败'],
  };

  window.loadTasks = async function () {
    const params = new URLSearchParams();
    const status = document.getElementById('task-status').value;
    const kind = document.getElementById('task-kind').value;
    if (status) params.set('status', status);
    if (kind) params.set('kind', kind);
    const r = await fetch('/api/v1/tasks?' + params);
    if (!r.ok) return;
    const tasks = (await r.json()).tasks;
    const tbody = document.getElementById('task-rows');
    if (!tasks.length) {
      tbody.innerHTML = '<tr><td colspan="7" class="placeholder-tip">暂无任务</td></tr>';
      return;
    }
    tbody.innerHTML = tasks.map(t => {
      const st = STATUSES[t.status] || ['', t.status];
      const outcome = t.error_message
        ? '<span class="danger-text">' + esc(t.error_message) + '</span>'
        : (t.result ? '<span class="mono small">' +
            esc(JSON.stringify(t.result).slice(0, 80)) + '</span>' : '-');
      const retryable = t.status === 'failed' || t.status === 'succeeded';
      return '<tr><td>' + t.id + '</td>' +
        '<td>' + esc(t.hostname || t.machine_id.slice(0, 12)) + '</td>' +
        '<td>' + esc(KINDS[t.kind] || t.kind) + '</td>' +
        '<td><span class="badge ' + st[0] + '">' + esc(st[1]) + '</span></td>' +
        '<td>' + outcome + '</td>' +
        '<td class="small">' + esc((t.created_at || '').replace('T', ' ').slice(0, 19)) + '</td>' +
        '<td>' + (retryable
          ? '<button class="btn btn-plain" onclick="retryTask(' + t.id + ')">重新排队</button>'
          : '-') + '</td></tr>';
    }).join('');
  };

  window.retryTask = async function (id) {
    const r = await fetch('/api/v1/tasks/' + id + '/retry', { method: 'POST' });
    if (!r.ok) { alert((await r.json()).detail); return; }
    loadTasks();
  };

  loadTasks();
  setInterval(loadTasks, 10000);
})();
