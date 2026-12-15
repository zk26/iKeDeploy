/* 设置页：服务状态 / DRY-RUN / 引导文件清单 */
(function () {
  'use strict';

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g,
      c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  function fmtSize(bytes) {
    if (!bytes) return '-';
    if (bytes < 1048576) return (bytes / 1024).toFixed(1) + ' KB';
    if (bytes < 1073741824) return (bytes / 1048576).toFixed(1) + ' MB';
    return (bytes / 1073741824).toFixed(2) + ' GB';
  }

  let dirsLoaded = false;

  function fillDirs(s) {
    document.getElementById('set-data-dir').value = s.data_dir_configured || '';
    document.getElementById('set-payload-dir').value = s.payload_dir_configured || '';
    dirsLoaded = true;
  }

  window.loadSettings = async function () {
    const r = await fetch('/api/v1/settings');
    if (!r.ok) return;
    const s = await r.json();
    document.getElementById('settings-summary').innerHTML =
      '<div class="kv"><span>版本</span><b>' + esc(s.version) + '</b></div>' +
      '<div class="kv"><span>PXE 服务</span><b>' + (s.pxe_running ? '运行中' : '已停止') +
      '（DRY-RUN ' + (s.dry_run ? '开启' : '关闭') + '）</b></div>' +
      '<div class="kv"><span>数据目录</span><b class="mono small">' + esc(s.data_dir) + '</b></div>' +
      '<div class="kv"><span>数据库</span><b class="mono small">' + esc(s.database) +
      '（' + fmtSize(s.db_size) + '）</b></div>' +
      '<div class="kv"><span>payload 目录</span><b class="mono small">' + esc(s.payload_dir) + '</b></div>';
    document.getElementById('dry-run-switch').checked = s.dry_run;
    if (!dirsLoaded) fillDirs(s);
    document.getElementById('payload-rows').innerHTML = s.payload.length
      ? s.payload.map(f =>
        '<tr><td><span class="badge">' + esc(f.scope) + '</span></td>' +
        '<td class="mono small">' + esc(f.name) + '</td>' +
        '<td>' + fmtSize(f.size) + '</td></tr>').join('')
      : '<tr><td colspan="3" class="placeholder-tip">payload 为空，请运行 build_winpe.ps1 并放置 iPXE/wimboot</td></tr>';
  };

  window.openDataDir = async function () {
    const api = window.ikedeploy;
    if (api && api.openPath) {
      api.openPath(document.getElementById('set-data-dir').value.trim() || (await (await fetch('/api/v1/settings')).json()).data_dir);
      return;
    }
    alert('当前环境不支持打开文件夹，路径：' +
      document.getElementById('set-data-dir').value);
  };

  window.saveDirs = async function () {
    const r = await fetch('/api/v1/settings/dirs', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        data_dir: document.getElementById('set-data-dir').value.trim(),
        payload_dir: document.getElementById('set-payload-dir').value.trim()
      })
    });
    const result = await r.json();
    if (!r.ok) { alert(result.detail || '保存失败'); return; }
    alert(result.message || '已保存，重启应用后生效');
    loadSettings();
  };

  window.resetDirs = async function () {
    if (!confirm('恢复默认目录位置？（重启应用后生效）')) return;
    document.getElementById('set-data-dir').value = '';
    document.getElementById('set-payload-dir').value = '';
    await saveDirs();
  };

  window.toggleDryRun = async function () {
    const enabled = document.getElementById('dry-run-switch').checked;
    if (!enabled && !confirm('关闭 DRY-RUN 后 PXE 将真实响应客户端并可能触发部署，确认？')) {
      document.getElementById('dry-run-switch').checked = true;
      return;
    }
    await fetch('/api/v1/settings/dry-run', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ dry_run: enabled })
    });
    loadSettings();
  };

  loadSettings();
  setInterval(loadSettings, 15000);
})();
