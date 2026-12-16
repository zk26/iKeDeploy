/* PXE 管理页：状态轮询与开关控制 */
(function () {
  'use strict';
  let enabled = false;
  let dryRun = true;

  function render(s) {
    enabled = s.enabled;
    dryRun = s.dry_run;
    document.getElementById('pxe-server').textContent = s.server_ip + ' : ' + s.port;
    document.getElementById('dhcp-port').textContent = s.proxydhcp_port;
    document.getElementById('tftp-port').textContent = s.tftp_port;
    document.getElementById('btn-pxe').textContent = enabled ? '停止 PXE 服务' : '开启 PXE 服务';
    document.getElementById('btn-pxe').classList.toggle('danger', enabled);
    document.getElementById('tftp-state').textContent = s.tftp_running ? '运行中' : '未启动';
    document.getElementById('tftp-state').className = 'badge' + (s.tftp_running ? ' ok' : '');
    const dryBtn = document.getElementById('btn-dryrun');
    dryBtn.textContent = dryRun ? 'DRY-RUN 已开启（点击关闭）' : 'DRY-RUN 已关闭（点击开启）';
    dryBtn.classList.toggle('danger', !dryRun);

    // 应答范围：用户编辑过（rangesDirty）则不覆盖输入内容
    renderRangeRows(s.answer_ranges, s.suggested_range);

    const list = document.getElementById('pxe-events');
    if (!s.events.length) {
      list.innerHTML = '<p class="placeholder-tip">暂无事件</p>';
    } else {
      list.innerHTML = s.events.slice().reverse().map(e =>
        '<div class="event-row"><span class="mono small">' + e.time.replace('T', ' ') +
        '</span> <b>' + e.event + '</b> ' + (e.mac || '') +
        ' <span class="event-detail">' + (e.detail || '') + '</span></div>').join('');
    }
  }

  async function refresh() {
    try {
      const r = await fetch('/api/v1/pxe/status');
      if (r.ok) render(await r.json());
    } catch (e) { /* 网络抖动时保留旧状态 */ }
  }

  window.togglePxe = async function () {
    const r = await fetch('/api/v1/pxe/toggle', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: !enabled })
    });
    if (r.ok) render(await r.json());
    else alert('操作失败：' + (await r.json()).detail);
  };

  window.toggleDryRun = async function () {
    if (dryRun === false && !confirm('重新开启 DRY-RUN 后 PXE 将只记录日志不应答，确认？')) return;
    if (dryRun === true && !confirm('关闭 DRY-RUN 后 ProxyDHCP 将正式应答 PXE 请求！\n请确认已在隔离网络验证 DHCP 兼容性。')) return;
    const r = await fetch('/api/v1/pxe/dry-run', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ dry_run: !dryRun })
    });
    if (r.ok) render(await r.json());
  };

  /* ---------------- 应答范围（起始~结束 IP，多段） ---------------- */

  let rangesDirty = false;

  function rangeRowHtml(start, end) {
    return '<div style="display:flex; gap:6px; margin-bottom:4px" class="pxe-range-row">' +
      '<input class="input input-sm range-start" style="flex:1" placeholder="起始 IP，如 192.168.110.1" value="' + (start || '') + '">' +
      '<span style="align-self:center;color:#94a3b8">~</span>' +
      '<input class="input input-sm range-end" style="flex:1" placeholder="结束 IP，如 192.168.110.254" value="' + (end || '') + '">' +
      '<button class="btn btn-plain danger-text" onclick="removeRangeRow(this)">✕</button>' +
      '</div>';
  }

  function renderRangeRows(ranges, suggested) {
    if (rangesDirty) return; // 用户正在编辑，轮询不打扰
    const wrap = document.getElementById('pxe-range-rows');
    if (!wrap) return;
    const list = (ranges && ranges.length) ? ranges : (suggested ? [suggested] : []);
    wrap.innerHTML = list.length
      ? list.map(r => rangeRowHtml(r.start, r.end)).join('')
      : rangeRowHtml('', '');
  }

  window.addRangeRow = function () {
    rangesDirty = true;
    const wrap = document.getElementById('pxe-range-rows');
    if (wrap) wrap.insertAdjacentHTML('beforeend', rangeRowHtml('', ''));
  };

  window.removeRangeRow = function (btn) {
    const row = btn.closest('.pxe-range-row');
    const wrap = document.getElementById('pxe-range-rows');
    if (row) row.remove();
    if (wrap && !wrap.querySelector('.pxe-range-row')) wrap.innerHTML = rangeRowHtml('', '');
  };

  window.saveRanges = async function () {
    const rows = Array.from(document.querySelectorAll('#pxe-range-rows .pxe-range-row'));
    const ranges = rows.map(row => ({
      start: row.querySelector('.range-start').value.trim(),
      end: row.querySelector('.range-end').value.trim(),
    })).filter(r => r.start || r.end);
    const r = await fetch('/api/v1/pxe/ranges', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ranges })
    });
    if (r.ok) {
      rangesDirty = false;
      render(await r.json());
      alert(ranges.length ? '应答范围已保存并即时生效，范围内的机器 PXE 启动后会自动登记进设备管理'
        : '已清空应答范围（应答所有网段）');
    } else {
      alert('保存失败：' + (await r.json()).detail);
    }
  };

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

  function escDetail(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g,
      c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  refresh();
  refreshBootFiles();
  pollAutoDeploy();
  setInterval(refresh, 3000);
  setInterval(refreshBootFiles, 15000);
})();
