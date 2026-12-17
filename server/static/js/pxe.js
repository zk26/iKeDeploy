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
      if (r.ok) {
        const s = await r.json();
        renderEvents(s);
        // DRY-RUN 开启期间顶部警示常驻：避免"有日志没应答"被误认为服务故障
        const banner = document.getElementById('dryrun-banner');
        if (banner) banner.style.display = (s.enabled && s.dry_run) ? 'flex' : 'none';
      }
    } catch (e) { /* 网络抖动时保留旧状态 */ }
  }

  /* 任务状态全局快照：refreshBootFiles 渲染按钮时据此显示进度 */
  let dlStatus = { state: 'idle', name: null, percent: null };
  let autoStatus = { stage: 'idle' };

  function autoBusy() {
    return !['idle', 'done', 'error'].includes(autoStatus.stage);
  }

  /* 按钮位内嵌进度条：有百分比显示实进度，无百分比（未知总量/构建阶段）用滚动动画占位 */
  function renderCellProgress(percent, label) {
    const fill = percent != null
      ? '<div class="cell-progress-fill" style="width:' + percent + '%"></div>'
      : '<div class="cell-progress-fill indeterminate"></div>';
    const text = percent != null ? label + ' ' + percent + '%' : label + '…';
    return '<div class="cell-progress"><div class="cell-progress-bar">' + fill + '</div>' +
      '<span class="cell-progress-text">' + text + '</span></div>';
  }

  async function refreshBootFiles() {
    try {
      const r = await fetch('/api/v1/boot/catalog');
      if (!r.ok) return;
      const files = (await r.json()).files;
      const rows = files.map(f => {
        let action = '<span class="placeholder-tip">-</span>';
        if (f.kind === 'download') {
          if (dlStatus.state === 'downloading' && dlStatus.name === f.name) {
            // 当前下载任务：按钮位置变为进度条（服务器未给出总大小时用滚动动画占位）
            action = renderCellProgress(dlStatus.percent, '下载中');
          } else if (dlStatus.state === 'downloading') {
            action = '<button class="btn btn-plain" disabled>排队等待</button>';
          } else {
            action = f.exists
              ? '<button class="btn btn-plain" onclick="downloadBootfile(\'' + f.name + '\')">重新下载</button>'
              : '<button class="btn" onclick="downloadBootfile(\'' + f.name + '\')">在线下载</button>';
          }
        } else if (f.kind === 'build') {
          if (autoBusy()) {
            // 一键部署进行中：四个 WinPE 文件的按钮位置变为滚动进度条，结束后恢复按钮
            action = renderCellProgress(null, '部署中');
          } else {
            action = f.exists
              ? '<span class="badge ok">ADK 构建</span>'
              : '<button class="btn" onclick="autoDeployWinpe()">一键部署</button>';
          }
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

  /* 下载任务 1 秒轮询：按钮位进度条实时推进，结束后刷新清单并提示失败原因 */
  let dlTimer = null;

  async function pollDownload() {
    try {
      const r = await fetch('/api/v1/boot/download-status');
      if (!r.ok) return;
      dlStatus = await r.json();
    } catch (e) { return; }
    refreshBootFiles();
    if (dlStatus.state === 'downloading') {
      if (!dlTimer) dlTimer = setInterval(pollDownload, 1000);
      return;
    }
    clearInterval(dlTimer); dlTimer = null;
    if (dlStatus.state === 'error') {
      alert('下载失败（' + dlStatus.name + '）：' + dlStatus.error);
    }
  }

  window.downloadBootfile = async function (name) {
    const r = await fetch('/api/v1/boot/download/' + name, { method: 'POST' });
    if (!r.ok) {
      alert('启动下载失败：' + (await r.json()).detail);
      return;
    }
    dlStatus = { state: 'downloading', name: name, percent: null };
    refreshBootFiles();
    pollDownload();
  };

  let autoDeployTimer = null;

  window.autoDeployWinpe = async function () {
    if (!confirm('将自动完成：下载安装 Windows ADK（约 1GB，10-20 分钟）→ 构建 WinPE 引导文件。\n' +
      '期间请勿关闭本页面，确认开始？')) return;
    const r = await fetch('/api/v1/boot/winpe/auto-deploy', { method: 'POST' });
    if (!r.ok) { alert('启动失败：' + (await r.json()).detail); return; }
    pollAutoDeploy();
  };

  async function pollAutoDeploy() {
    try {
      const r = await fetch('/api/v1/boot/winpe/auto-status');
      if (!r.ok) return;
      autoStatus = await r.json();
    } catch (e) { return; }
    const s = autoStatus;
    const bar = document.getElementById('autodeploy-status');
    if (bar) {
      if (s.stage === 'idle') {
        bar.style.display = 'none';
      } else if (s.stage === 'error') {
        bar.innerHTML = '<span class="danger-text">一键部署失败：' + escDetail(s.error) + '</span>';
      } else if (s.stage === 'done') {
        bar.innerHTML = '<span class="badge ok">WinPE 引导文件部署完成</span> ' +
          '<span class="small">' + escDetail(s.message) + '</span>';
      } else {
        bar.innerHTML = '<span class="badge run">进行中</span> ' +
          '<span class="small">' + escDetail(s.message || s.stage) + '</span>';
        bar.style.display = 'block';
      }
    }
    // 一键部署期间四个 WinPE 按钮位置显示滚动进度条，结束后恢复按钮并刷新清单
    refreshBootFiles();
  }

  refresh();
  refreshBootFiles();
  pollAutoDeploy();
  pollDownload();
  setInterval(refresh, 3000);
  setInterval(pollAutoDeploy, 3000);
  setInterval(refreshBootFiles, 15000);
})();
