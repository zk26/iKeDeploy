/* 驱动中心页：驱动包 / 主板映射 */
(function () {
  'use strict';

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g,
      c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  window.loadPacks = async function () {
    const r = await fetch('/api/v1/drivers');
    if (!r.ok) return;
    const packs = (await r.json()).packs;
    const tbody = document.getElementById('pack-rows');
    const select = document.getElementById('map-pack');
    if (!packs.length) {
      tbody.innerHTML = '<tr><td colspan="6" class="placeholder-tip">暂无驱动包，请先导入</td></tr>';
    } else {
      tbody.innerHTML = packs.map(p =>
        '<tr><td>' + esc(p.name) + '</td>' +
        '<td>' + (p.inf_count || 0) + '</td>' +
        '<td>' + (p.hwid_count || 0) + '</td>' +
        '<td>' + (p.size ? (p.size / 1048576).toFixed(1) + ' MB' : '-') + '</td>' +
        '<td><span class="badge ' + (p.status === 'ready' ? 'ok' : 'warn') + '">' +
        esc(p.status || '-') + '</span></td>' +
        '<td><button class="btn btn-plain" onclick="showPack(\'' + esc(p.id) + '\')">hwids</button> ' +
        '<button class="btn btn-plain danger-text" onclick="deletePack(\'' + esc(p.id) + '\')">删除</button></td></tr>'
      ).join('');
    }
    select.innerHTML = '<option value="">选择驱动包…</option>' +
      packs.map(p => '<option value="' + esc(p.id) + '">' + esc(p.name) + '</option>').join('');
  };

  window.importDriver = async function () {
    const path = document.getElementById('driver-path').value.trim();
    const name = document.getElementById('driver-name').value.trim();
    if (!path) { alert('请输入驱动包路径'); return; }
    const r = await fetch('/api/v1/drivers/import', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ source_path: path, name: name })
    });
    if (!r.ok) { alert('导入失败：' + (await r.json()).detail); return; }
    document.getElementById('driver-path').value = '';
    loadPacks();
  };

  window.showPack = async function (id) {
    const r = await fetch('/api/v1/drivers/' + id);
    if (!r.ok) return;
    const pack = await r.json();
    const sample = (pack.hwids || []).slice(0, 20)
      .map(h => '<div class="mono small">' + esc(h) + '</div>').join('') || '-';
    alert_dialog(pack.name, (pack.hwids || []).length + ' 条硬件 ID（前 20）<hr>' + sample);
  };

  function alert_dialog(title, html) {
    document.getElementById('machine-detail').style.display = 'flex';
    document.querySelector('#machine-detail .panel-head').childNodes[0].textContent = title + ' ';
    document.getElementById('machine-detail-body').innerHTML = html;
  }
  window.closeDetail = function () {
    document.getElementById('machine-detail').style.display = 'none';
  };

  window.deletePack = async function (id) {
    if (!confirm('删除该驱动包及其文件？')) return;
    await fetch('/api/v1/drivers/' + id, { method: 'DELETE' });
    loadPacks();
  };

  window.loadMappings = async function () {
    const r = await fetch('/api/v1/drivers/mappings/board');
    if (!r.ok) return;
    const mappings = (await r.json()).mappings;
    document.getElementById('map-rows').innerHTML = mappings.length
      ? mappings.map(m =>
        '<tr><td>' + esc(m.board_vendor) + '</td><td>' + esc(m.board_product) + '</td>' +
        '<td>' + esc(m.pack_name || m.pack_id) + '</td><td>' + m.priority + '</td>' +
        '<td>' + (m.auto_suggested ? '<span class="badge">自动建议</span>' : '<span class="badge ok">手动</span>') + '</td>' +
        '<td><button class="btn btn-plain danger-text" onclick="removeMapping(\'' +
        esc(m.board_vendor) + '\',\'' + esc(m.board_product) + '\',\'' + esc(m.pack_id) +
        '\')">删除</button></td></tr>').join('')
      : '<tr><td colspan="6" class="placeholder-tip">暂无映射，可从设备详情页批准推荐</td></tr>';
  };

  window.addMapping = async function () {
    const vendor = document.getElementById('map-vendor').value.trim();
    const product = document.getElementById('map-product').value.trim();
    const packId = document.getElementById('map-pack').value;
    if (!vendor || !product || !packId) { alert('请填写主板厂商、型号并选择驱动包'); return; }
    await fetch('/api/v1/drivers/mappings/board', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ board_vendor: vendor, board_product: product, pack_id: packId })
    });
    loadMappings();
  };

  window.removeMapping = async function (vendor, product, packId) {
    const params = new URLSearchParams({ board_vendor: vendor, board_product: product, pack_id: packId });
    await fetch('/api/v1/drivers/mappings/board?' + params, { method: 'DELETE' });
    loadMappings();
  };

  loadPacks();
  loadMappings();
  setInterval(loadPacks, 30000);
})();
