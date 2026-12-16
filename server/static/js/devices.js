/* 设备管理页：设备列表（PXE 应答自动登记）/ 快速装机 */
(function () {
  'use strict';

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g,
      c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  function stageBadge(stage) {
    const map = {
      registered: ['', '已登记'],
      online: ['ok', '在线'], deploying: ['run', '部署中'],
      driver_problem: ['warn', '驱动异常'], finished: ['', '已完成'],
      refresh_pending: ['run', '采集中'],
    };
    const entry = map[stage] || ['', stage || '未知'];
    return '<span class="badge ' + entry[0] + '">' + esc(entry[1]) + '</span>';
  }

  /* ---------------- 设备列表 ---------------- */

  window.loadMachines = async function () {
    const stage = document.getElementById('machine-stage').value;
    const keyword = document.getElementById('machine-search').value.trim();
    const params = new URLSearchParams();
    if (stage) params.set('stage', stage);
    if (keyword) params.set('keyword', keyword);
    const r = await fetch('/api/v1/machines?' + params);
    if (!r.ok) return;
    const machines = (await r.json()).machines;
    const tbody = document.getElementById('machine-rows');
    if (!machines.length) {
      tbody.innerHTML = '<tr><td colspan="12" class="placeholder-tip">暂无设备——在 PXE 管理设置应答范围并开启 PXE 服务后，机器从网络启动（PXE）即自动登记到这里</td></tr>';
      return;
    }
    tbody.innerHTML = machines.map(m =>
      '<tr><td><input type="checkbox" class="machine-check" data-id="' + esc(m.id) + '"' +
      (m.stage === 'deploying' ? ' disabled' : '') + '></td>' +
      '<td><a href="#" onclick="showDetail(\'' + esc(m.id) + '\');return false">' +
      esc(m.hostname || m.id.slice(0, 12)) + '</a></td>' +
      '<td class="mono">' + esc(m.mac || '-') + '</td>' +
      '<td>' + esc((m.board_vendor || '') + ' ' + (m.board_product || '') || '-') + '</td>' +
      '<td class="small">' + esc(m.cpu || '-') + '</td>' +
      '<td>' + (m.memory_gb ? m.memory_gb + ' GB' : '-') + '</td>' +
      '<td>' + esc(m.os_name || '-') + '</td>' +
      '<td class="mono">' + (m.static_ip
        ? '<span class="badge ok">' + esc(m.static_ip) + '</span>' : '-') + '</td>' +
      '<td>' + (m.problem_count ? '<span class="badge warn">' + m.problem_count + '</span>' : '-') + '</td>' +
      '<td>' + stageBadge(m.stage) + '</td>' +
      '<td class="small">' + esc((m.last_seen || '').replace('T', ' ').slice(0, 19)) + '</td>' +
      '<td><button class="btn btn-plain" onclick="openEdit(\'' + esc(m.id) + '\')">固定IP</button> ' +
      '<button class="btn btn-plain" onclick="refreshMachine(\'' + esc(m.id) + '\')">采集</button> ' +
      (m.problem_count
        ? '<button class="btn btn-plain" onclick="repairDrivers(\'' + esc(m.id) + '\')">修复驱动</button> '
        : '') +
      '<button class="btn btn-plain danger-text" onclick="deleteMachine(\'' + esc(m.id) + '\')">删除</button></td></tr>'
    ).join('');
  };

  window.toggleMachineCheckAll = function (box) {
    document.querySelectorAll('.machine-check:not(:disabled)').forEach(cb => { cb.checked = box.checked; });
  };

  /* ---------------- 快速装机 ---------------- */

  window.openDeployModal = async function () {
    const ids = Array.from(document.querySelectorAll('.machine-check:checked')).map(cb => cb.dataset.id);
    if (!ids.length) { alert('请先在设备列表勾选要装机的设备'); return; }
    document.getElementById('deploy-machine-count').textContent = ids.length + ' 台';
    const r = await fetch('/api/v1/images');
    if (r.ok) {
      const images = (await r.json()).images.filter(img => img.status === 'ready');
      const select = document.getElementById('deploy-image');
      select.innerHTML = images.map(img =>
        '<option value="' + esc(img.id) + '">' +
        esc((img.image_name || img.name) + ' · 索引 ' + (img.image_index || 1)) + '</option>').join('') ||
        '<option value="">（没有可用的镜像，请先到镜像管理导入 ISO）</option>';
    }
    document.getElementById('deploy-modal').style.display = 'flex';
  };

  window.closeDeployModal = function () {
    document.getElementById('deploy-modal').style.display = 'none';
  };

  window.startQuickDeploy = async function () {
    const ids = Array.from(document.querySelectorAll('.machine-check:checked')).map(cb => cb.dataset.id);
    const imageId = document.getElementById('deploy-image').value;
    if (!ids.length) { alert('请先勾选设备'); return; }
    if (!imageId) { alert('没有可用镜像，请先到镜像管理导入 ISO'); return; }
    if (!confirm('即将对 ' + ids.length + ' 台设备重新分区并安装系统，数据将全部丢失，确认？')) return;
    const r = await fetch('/api/v1/deploy/quick', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        machine_ids: ids,
        image_id: imageId,
        unattended: document.getElementById('deploy-unattended').checked,
        hostname_prefix: document.getElementById('deploy-hostname-prefix').value.trim(),
        admin_password: document.getElementById('deploy-password').value.trim(),
      })
    });
    const body = await r.json();
    if (!r.ok) { alert('装机启动失败：' + body.detail); return; }
    closeDeployModal();
    alert('装机任务已启动！将选中的设备重启并从网络（PXE）启动，即自动进入装机流程。');
    loadMachines();
  };

  /* ---------------- 批量采集 / 批量删除 ---------------- */

  function selectedMachineIds() {
    return Array.from(document.querySelectorAll('.machine-check:checked')).map(cb => cb.dataset.id);
  }

  window.batchRefresh = async function () {
    const ids = selectedMachineIds();
    if (!ids.length) { alert('请先勾选要采集的设备'); return; }
    for (const id of ids) {
      await fetch('/api/v1/machines/' + encodeURIComponent(id) + '/refresh', { method: 'POST' });
    }
    alert('已对 ' + ids.length + ' 台设备下发采集任务，Agent 下个轮询周期执行');
    loadMachines();
  };

  window.batchDelete = async function () {
    const ids = selectedMachineIds();
    if (!ids.length) { alert('请先勾选要删除的设备'); return; }
    if (!confirm('删除选中的 ' + ids.length + ' 台设备记录及其令牌？Agent 重新注册后会重建。')) return;
    for (const id of ids) {
      await fetch('/api/v1/machines/' + encodeURIComponent(id), { method: 'DELETE' });
    }
    loadMachines();
  };

  /* ---------------- 详情 / 固定IP / 采集 / 删除 / 驱动修复（沿用台账能力） ---------------- */

  window.repairDrivers = async function (id) {
    const planRes = await fetch('/api/v1/machines/' + encodeURIComponent(id) + '/drivers/plan');
    if (!planRes.ok) { alert('无法获取修复计划'); return; }
    const plan = await planRes.json();
    const packNames = (plan.packs || []).map(p => p.name).join('、') || '（无匹配驱动包）';
    const uncovered = (plan.uncovered_hwids || []).length;
    const lines = [
      '异常设备：' + plan.problem_count + ' 个',
      '匹配驱动包：' + packNames,
      uncovered ? '未覆盖硬件 ID：' + uncovered + ' 条（修复后可能仍异常）' : '硬件 ID 已全部覆盖',
      '',
      '确认下发修复任务？Agent 将下载驱动包并安装（可能需要重启生效）。'
    ];
    if (!plan.can_repair) { alert('没有匹配的驱动包，请先导入驱动并配置主板映射'); return; }
    if (!confirm(lines.join('\n'))) return;
    const r = await fetch('/api/v1/machines/' + encodeURIComponent(id) + '/drivers/install',
      { method: 'POST' });
    const result = await r.json();
    if (!r.ok) { alert('下发失败：' + result.detail); return; }
    alert(result.dedup ? '该设备已有排队中的修复任务' : '修复任务已下发，Agent 下个轮询周期执行');
    loadMachines();
  };

  window.batchRepair = async function () {
    const res = await fetch('/api/v1/drivers/repair/candidates');
    if (!res.ok) { alert('获取候选失败'); return; }
    const candidates = (await res.json()).candidates.filter(c => c.can_repair);
    if (!candidates.length) { alert('没有可修复的设备（需存在异常设备且能匹配到驱动包）'); return; }
    if (!confirm('将为 ' + candidates.length + ' 台设备下发驱动修复任务，确认？')) return;
    const r = await fetch('/api/v1/drivers/repair/batch', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ machine_ids: [] })
    });
    const result = await r.json();
    alert('已下发 ' + result.queued.length + ' 台' +
      (result.skipped.length ? '，跳过 ' + result.skipped.length + ' 台' : ''));
    loadMachines();
  };

  window.showDetail = async function (id) {
    const r = await fetch('/api/v1/machines/' + encodeURIComponent(id));
    if (!r.ok) return;
    const m = await r.json();
    document.getElementById('machine-detail').style.display = 'flex';
    const problems = (m.problem_devices || []).map(p =>
      '<div class="event-row"><b>' + esc(p.name) + '</b> <span class="mono small">' +
      esc(p.instance_id) + '</span> ProblemCode=' + esc(p.problem_code) + '</div>').join('') ||
      '<p class="placeholder-tip">无异常设备</p>';
    const hwids = (m.hwids || []).slice(0, 30).map(h =>
      '<div class="mono small">' + esc(h) + '</div>').join('') || '-';
    const kindNames = { collect_inventory: '硬件采集', install_drivers: '驱动修复' };
    const statusNames = { pending: '排队', dispatched: '已下发', succeeded: '成功', failed: '失败' };
    const tasks = (m.recent_tasks || []).map(t =>
      '<div class="event-row">#' + t.id + ' ' + esc(kindNames[t.kind] || t.kind) +
      ' · ' + esc(statusNames[t.status] || t.status) +
      (t.error_message ? ' <span class="danger-text small">' + esc(t.error_message) + '</span>' : '') +
      ' <span class="small">' + esc((t.created_at || '').replace('T', ' ').slice(0, 19)) + '</span></div>'
    ).join('') || '<p class="placeholder-tip">暂无任务</p>';
    document.getElementById('machine-detail-body').innerHTML =
      '<div class="kv"><span>机器 ID (SMBIOS UUID)</span><b class="mono small">' + esc(m.id) + '</b></div>' +
      '<div class="kv"><span>固定 IP</span><b class="mono">' +
      (m.static_ip ? esc(m.static_ip) + ' / ' + esc(m.static_netmask || '') +
        (m.static_gateway ? '  网关 ' + esc(m.static_gateway) : '') +
        (m.static_dns ? '  DNS ' + esc(m.static_dns) : '')
        : '未设置（DHCP）') + '</b></div>' +
      '<div class="kv"><span>主板</span><b>' + esc((m.board_vendor || '') + ' ' + (m.board_product || '')) + '</b></div>' +
      '<div class="kv"><span>CPU</span><b>' + esc(m.cpu || '-') + '</b></div>' +
      '<div class="kv"><span>内存</span><b>' + (m.memory_gb || '-') + ' GB</b></div>' +
      '<div class="kv"><span>系统</span><b>' + esc((m.os_name || '') + ' Build ' + (m.os_build || '')) + '</b></div>' +
      '<div class="kv"><span>Agent 版本</span><b>' + esc(m.agent_version || '-') + '</b></div>' +
      '<h3 style="margin:12px 0 6px">异常设备</h3>' + problems +
      '<h3 style="margin:12px 0 6px">最近任务</h3>' + tasks +
      '<h3 style="margin:12px 0 6px">硬件 ID（前 30 条）</h3>' + hwids;
  };

  window.closeDetail = function () {
    document.getElementById('machine-detail').style.display = 'none';
  };

  window.refreshMachine = async function (id) {
    await fetch('/api/v1/machines/' + encodeURIComponent(id) + '/refresh', { method: 'POST' });
    alert('已下发重新采集任务，Agent 下个轮询周期执行');
  };

  window.deleteMachine = async function (id) {
    if (!confirm('删除该设备记录及其令牌？Agent 重新注册后会重建。')) return;
    await fetch('/api/v1/machines/' + encodeURIComponent(id), { method: 'DELETE' });
    loadMachines();
  };

  let editingMachineId = '';

  window.openEdit = async function (id) {
    const r = await fetch('/api/v1/machines/' + encodeURIComponent(id));
    if (!r.ok) { alert('获取设备信息失败'); return; }
    const m = await r.json();
    editingMachineId = id;
    document.getElementById('edit-machine-name').textContent =
      (m.hostname || m.id.slice(0, 12)) + '（' + (m.mac || '-') + '）';
    document.getElementById('edit-static-ip').value = m.static_ip || '';
    document.getElementById('edit-static-netmask').value = m.static_netmask || '';
    document.getElementById('edit-static-gateway').value = m.static_gateway || '';
    document.getElementById('edit-static-dns').value = m.static_dns || '';
    document.getElementById('machine-edit').style.display = 'flex';
  };

  window.closeEdit = function () {
    document.getElementById('machine-edit').style.display = 'none';
    editingMachineId = '';
  };

  window.saveFixedIp = async function () {
    const payload = {
      static_ip: document.getElementById('edit-static-ip').value.trim(),
      static_netmask: document.getElementById('edit-static-netmask').value.trim(),
      static_gateway: document.getElementById('edit-static-gateway').value.trim(),
      static_dns: document.getElementById('edit-static-dns').value.trim(),
    };
    const r = await fetch('/api/v1/machines/' + encodeURIComponent(editingMachineId), {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const result = await r.json();
    if (!r.ok) { alert('保存失败：' + result.detail); return; }
    closeEdit();
    loadMachines();
  };

  window.clearFixedIp = async function () {
    if (!confirm('清除固定 IP 并恢复 DHCP？')) return;
    const r = await fetch('/api/v1/machines/' + encodeURIComponent(editingMachineId), {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ static_ip: '', static_netmask: '', static_gateway: '', static_dns: '' })
    });
    const result = await r.json();
    if (!r.ok) { alert('保存失败：' + result.detail); return; }
    closeEdit();
    loadMachines();
  };

  loadMachines();
  setInterval(loadMachines, 10000);
})();
