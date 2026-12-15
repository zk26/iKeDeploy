/* 镜像管理页：导入、状态轮询、校验、删除 */
(function () {
  'use strict';
  let importing = false;

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g,
      c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  function statusBadge(status) {
    if (status === 'ready') return '<span class="badge ok">已验证</span>';
    if (status === 'importing') return '<span class="badge run">导入中…</span>';
    return '<span class="badge warn" title="' + esc(status) + '">失败</span>';
  }

  window.loadImages = async function () {
    const r = await fetch('/api/v1/images');
    if (!r.ok) return;
    const images = (await r.json()).images;
    importing = images.some(i => i.status === 'importing');
    const tbody = document.getElementById('image-rows');
    if (!images.length) {
      tbody.innerHTML = '<tr><td colspan="8" class="placeholder-tip">暂无镜像，请先导入</td></tr>';
      return;
    }
    tbody.innerHTML = images.map(i =>
      '<tr><td>' + esc(i.image_name || i.name) + '</td>' +
      '<td>' + esc(i.version || '-') + '</td>' +
      '<td>' + esc(i.architecture || '-') + '</td>' +
      '<td>' + (i.image_index || '-') + '</td>' +
      '<td>' + (i.size ? (i.size / 1073741824).toFixed(2) + ' GB' : '-') + '</td>' +
      '<td>' + statusBadge(i.status) + '</td>' +
      '<td class="mono small" title="' + esc(i.sha256 || '') + '">' +
        (i.sha256 ? esc(i.sha256.slice(0, 12)) + '…' : '-') + '</td>' +
      '<td>' + (i.status === 'ready'
        ? '<button class="btn btn-plain" onclick="verifyImage(\'' + i.id + '\')">校验</button> '
        : '') +
        '<button class="btn btn-plain danger-text" onclick="deleteImage(\'' + i.id + '\')">删除</button>' +
      '</td></tr>').join('');
  };

  window.startImport = async function () {
    const path = document.getElementById('import-path').value.trim();
    const index = parseInt(document.getElementById('import-index').value, 10) || 0;
    if (!path) { alert('请输入镜像文件路径'); return; }
    const r = await fetch('/api/v1/images/import', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ source_path: path, image_index: index })
    });
    if (!r.ok) { alert('导入失败：' + (await r.json()).detail); return; }
    document.getElementById('import-path').value = '';
    loadImages();
  };

  window.verifyImage = async function (id) {
    const r = await fetch('/api/v1/images/' + id + '/verify', { method: 'POST' });
    const result = await r.json();
    if (!r.ok) { alert(result.detail); return; }
    alert(result.ok ? 'SHA256 校验通过，镜像完整' : '校验失败：文件已被修改');
  };

  window.deleteImage = async function (id) {
    if (!confirm('删除该镜像及其文件？此操作不可恢复。')) return;
    await fetch('/api/v1/images/' + id, { method: 'DELETE' });
    loadImages();
  };

  loadImages();
  setInterval(() => { if (importing) loadImages(); }, 3000);
})();
