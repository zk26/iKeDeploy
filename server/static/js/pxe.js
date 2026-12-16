/* PXE 管理页：引导文件清单、WinPE 一键部署与实时日志。
   PXE 启停 / DRY-RUN / 应答范围控制已移至系统概览页（net-control.js）。 */
(function () {
  'use strict';

  function escDetail(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g,
      c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  function renderEvents(s) {
    const list = document.getElementById('pxe-events');
    if (!list) return;
    const events = s.events || [];
    if (!events.length) {
      list.innerHTML = '<p class="placeholder-tip">暂无事件</p>';
    } else {
      list.innerHTML = events.slice().reverse().map(e =>
        '<div class="event-row"><span class="mono small">' + e.time.replace('T', ' ') +
        '</span> <b>' + e.event + '</b> ' + (e.mac || '') +
        ' <span class="event-detail">' + (e.detail || '') + '</span></div>').join('');
    }
  }

  async function refresh() {
    try {
      const r = await fetch('/api/v1/pxe/status');
      if (r.ok) renderEvents(await r.json());
    } catch (e) { /* 网络抖动时保留旧状态 */ }
  }

  async function refreshBootFiles() {
    try {
      const r = await fetch('/api/v1/boot/catalog');
      if (!r.ok) return;
      const files = (await r.json()).files;
      const rows = files.map(f => {
        let action = '<span class="placeholder-tip">-</span>';
        if (f.kind === 'download') {
          action = f.exists
            ? '<button class="btn btn-plain" onclick="downloadBootfile(\'' + f.name + '\')">重新下载</button>'
            : '<button class="btn" onclick="downloadBootfile(\'' + f.name + '\')">在线下载</button>';
        } else if (f.kind === 'build') {
          action = f.exists
            ? '<span class="badge ok">ADK 构建</span>'
            : '<button class="btn" onclick="autoDeployWinpe()">一键部署</button>';
        } else {
          action = '<span class="badge ok">内置</span>';
        }
        return '<tr><td class="mono">' + f.name + '</td><td>' + f.label + '</td>' +
          '<td><span class="badge">' + f.scope.toUpperCase() + '</span></td>' +
          '<td>' + (f.exists ? '<span class="badge ok">就绪</span>' : '<span class="badge warn">缺失</span>') +
          '</td><td>' + (f.exists && f.size ? (f.size / 1024).toFixed(0) + ' KB' : '-') + '</td>' +
          '<td>' + action + '</td></tr>';
      });
      document.getElementById('boot-files').innerHTML = rows.join('');
    } catch (e) { /* 保留旧状态 */ }
  }

  window.downloadBootfile = async function (name) {
    const rows = document.getElementById('boot-files');
    const btn = Array.from(rows.querySelectorAll('button')).find(b => b.getAttribute('onclick').indexOf("'" + name + "'") >= 0);
    if (btn) { btn.disabled = true; btn.textContent = '下载中…'; }
    try {
      const r = await fetch('/api/v1/boot/download/' + name, { method: 'POST' });
      if (r.ok) {
        refreshBootFiles();
      } else {
        const detail = (await r.json()).detail || '下载失败';
        alert(detail);
        if (btn) { btn.disabled = false; btn.textContent = '重试下载'; }
      }
    } catch (e) {
      alert('下载失败：' + e);
      if (btn) { btn.disabled = false; btn.textContent = '重试下载'; }
    }
  };

  let autoDeployTimer = null;

  window.autoDeployWinpe = async function () {
    if (!confirm('将自动完成：下载安装 Windows ADK（约 1GB，10-20 分钟）→ 构建 WinPE 引导文件。\n' +
      '期间请勿关闭本页面，确认开始？')) return;
    const r = await fetch('/api/v1/boot/winpe/auto-deploy', { method: 'POST' });
    if (!r.ok) { alert('启动失败：' + (await r.json()).detail); return; }
    pollAutoDeploy();
    if (!autoDeployTimer) autoDeployTimer = setInterval(pollAutoDeploy, 3000);
  };

  async function pollAutoDeploy() {
    const r = await fetch('/api/v1/boot/winpe/auto-status');
    if (!r.ok) return;
    const s = await r.json();
    const bar = document.getElementById('autodeploy-status');
    if (!bar) return;
    if (s.stage === 'idle') { bar.style.display = 'none'; return; }
    bar.style.display = 'block';
    if (s.stage === 'error') {
      bar.innerHTML = '<span class="danger-text">一键部署失败：' + escDetail(s.error) + '</span>';
      clearInterval(autoDeployTimer); autoDeployTimer = null;
      refreshBootFiles();
      return;
    }
    if (s.stage === 'done') {
      bar.innerHTML = '<span class="badge ok">WinPE 引导文件部署完成</span> ' +
        '<span class="small">' + escDetail(s.message) + '</span>';
      clearInterval(autoDeployTimer); autoDeployTimer = null;
      refreshBootFiles();
      return;
    }
    bar.innerHTML = '<span class="badge run">进行中</span> ' +
      '<span class="small">' + escDetail(s.message || s.stage) + '</span>';
  }

  refresh();
  refreshBootFiles();
  pollAutoDeploy();
  setInterval(refresh, 3000);
  setInterval(refreshBootFiles, 15000);
})();
