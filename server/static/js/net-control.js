/* 网络服务控制（系统概览页）：PXE 启停 / DRY-RUN / 应答范围。
   与 PXE 管理页解耦：概览页为主控制入口，PXE 页只保留引导文件与实时日志。 */
(function () {
  'use strict';
  let enabled = false;
  let dryRun = true;
  let rangesDirty = false;

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g,
      c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  function rangeRowHtml(start, end) {
    return '<div style="display:flex; gap:6px; margin-bottom:4px" class="nc-range-row">' +
      '<input class="input input-sm nc-range-start" style="flex:1" placeholder="起始 IP，如 192.168.110.1" value="' + (start || '') + '">' +
      '<span style="align-self:center;color:#94a3b8">~</span>' +
      '<input class="input input-sm nc-range-end" style="flex:1" placeholder="结束 IP，如 192.168.110.254" value="' + (end || '') + '">' +
      '<button class="btn btn-plain danger-text" onclick="ncRemoveRangeRow(this)">✕</button>' +
      '</div>';
  }

  function renderRangeRows(ranges, suggested) {
    if (rangesDirty) return; // 用户正在编辑，轮询不打扰
    const wrap = document.getElementById('nc-range-rows');
    if (!wrap) return;
    // 输入框持有焦点时跳过重绘：轮询每 3 秒重建 DOM 会打断点击/输入（点不到、输不进）
    if (wrap.contains(document.activeElement)) return;
    const list = (ranges && ranges.length) ? ranges : (suggested ? [suggested] : []);
    wrap.innerHTML = list.length
      ? list.map(r => rangeRowHtml(r.start, r.end)).join('')
      : rangeRowHtml('', '');
  }

  // 用户在任一范围输入框敲过字后视为"编辑中"，即使焦点离开也不再重绘（避免覆盖未保存内容），保存成功后才恢复
  document.addEventListener('input', function (e) {
    if (e.target && e.target.closest && e.target.closest('#nc-range-rows')) rangesDirty = true;
  });

  function render(s) {
    enabled = s.enabled;
    dryRun = s.dry_run;
    const btn = document.getElementById('nc-btn-pxe');
    if (btn) {
      btn.textContent = enabled ? '停止 PXE 服务' : '开启 PXE 服务';
      btn.classList.toggle('danger', enabled);
    }
    const dryBtn = document.getElementById('nc-btn-dryrun');
    if (dryBtn) {
      dryBtn.textContent = dryRun ? 'DRY-RUN 已开启（点击关闭）' : 'DRY-RUN 已关闭（点击开启）';
      dryBtn.classList.toggle('danger', !dryRun);
    }
    // 网络服务状态卡片的徽章随轮询同步（原为 Jinja 服务端渲染，切换后要整页刷新才变，显得"更新慢"）
    const pxeBadge = document.getElementById('ov-pxe-badge');
    if (pxeBadge) {
      pxeBadge.textContent = enabled ? '已开启' : '关闭';
      pxeBadge.className = enabled ? 'badge run' : 'badge';
    }
    const dryBadge = document.getElementById('ov-dryrun-badge');
    if (dryBadge) {
      dryBadge.textContent = dryRun ? '默认安全模式' : '正式应答';
      dryBadge.className = dryRun ? 'badge ok' : 'badge warn';
    }
    // DRY-RUN 开启期间警示条常驻（含一键关闭按钮），避免"不应答"被误认为服务故障
    const banner = document.getElementById('nc-dryrun-banner');
    if (banner) banner.style.display = (enabled && dryRun) ? 'flex' : 'none';
    renderRangeRows(s.answer_ranges, s.suggested_range);
  }

  async function refresh() {
    try {
      const r = await fetch('/api/v1/pxe/status');
      if (r.ok) render(await r.json());
    } catch (e) { /* 网络抖动时保留旧状态 */ }
  }

  window.ncTogglePxe = async function () {
    const r = await fetch('/api/v1/pxe/toggle', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: !enabled })
    });
    if (r.ok) render(await r.json());
    else alert('操作失败：' + (await r.json()).detail);
  };

  window.ncToggleDryRun = async function () {
    if (dryRun === false && !confirm('重新开启 DRY-RUN 后 PXE 将只记录日志不应答，确认？')) return;
    if (dryRun === true && !confirm('关闭 DRY-RUN 后 ProxyDHCP 将正式应答 PXE 请求！\n请确认已在隔离网络验证 DHCP 兼容性。')) return;
    const r = await fetch('/api/v1/pxe/dry-run', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ dry_run: !dryRun })
    });
    if (r.ok) render(await r.json());
  };

  window.ncAddRangeRow = function () {
    rangesDirty = true;
    const wrap = document.getElementById('nc-range-rows');
    if (wrap) wrap.insertAdjacentHTML('beforeend', rangeRowHtml('', ''));
  };

  window.ncRemoveRangeRow = function (btn) {
    rangesDirty = true; // 删除行也视为编辑中，防止轮询重绘把删掉的行加回来
    const row = btn.closest('.nc-range-row');
    const wrap = document.getElementById('nc-range-rows');
    if (row) row.remove();
    if (wrap && !wrap.querySelector('.nc-range-row')) wrap.innerHTML = rangeRowHtml('', '');
  };

  window.ncSaveRanges = async function () {
    const rows = Array.from(document.querySelectorAll('#nc-range-rows .nc-range-row'));
    const ranges = rows.map(row => ({
      start: row.querySelector('.nc-range-start').value.trim(),
      end: row.querySelector('.nc-range-end').value.trim(),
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

  refresh();
  setInterval(refresh, 3000);
})();
