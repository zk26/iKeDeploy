/* 日志中心：审计日志 / PXE 事件 */
(function () {
  'use strict';

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g,
      c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  window.loadAudit = async function () {
    const params = new URLSearchParams();
    const action = document.getElementById('audit-action').value.trim();
    if (action) params.set('action', action);
    const r = await fetch('/api/v1/audit?' + params);
    if (!r.ok) return;
    const logs = (await r.json()).logs;
    document.getElementById('audit-rows').innerHTML = logs.length
      ? logs.map(e =>
        '<tr><td>' + e.id + '</td>' +
        '<td class="small">' + esc((e.created_at || '').replace('T', ' ').slice(0, 19)) + '</td>' +
        '<td><span class="badge">' + esc(e.category || '-') + '</span></td>' +
        '<td>' + esc(e.action) + '</td>' +
        '<td class="mono small">' + esc(e.target || '-') + '</td>' +
        '<td class="mono small">' + esc(e.detail ? JSON.stringify(e.detail) : '-') + '</td></tr>'
      ).join('')
      : '<tr><td colspan="6" class="placeholder-tip">暂无日志</td></tr>';
  };

  window.loadPxeEvents = async function () {
    try {
      const r = await fetch('/api/v1/pxe/status');
      if (!r.ok) return;
      const events = (await r.json()).events || [];
      document.getElementById('pxe-events').innerHTML = events.length
        ? events.map(e => esc(e.time + '  ' + (e.message || JSON.stringify(e)))).join('<br>')
        : '暂无事件（PXE 未开启或无请求）';
    } catch { /* 服务异常时静默 */ }
  };

  loadAudit();
  loadPxeEvents();
  setInterval(loadPxeEvents, 5000);
})();
