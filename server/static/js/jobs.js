/* 批量装机页：批次创建 / 启停 / 进度 */
(function () {
  'use strict';

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g,
      c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  async function loadImagesAndMachines() {
    const [imgRes, machRes] = await Promise.all([
      fetch('/api/v1/images'), fetch('/api/v1/machines')]);
    const images = (await imgRes.json()).images.filter(i => i.status === 'ready');
    const machines = (await machRes.json()).machines;
    document.getElementById('job-image').innerHTML = images.length
      ? images.map(i => '<option value="' + esc(i.id) + '">' +
        esc(i.image_name || i.name) + ' 索引' + i.image_index + '</option>').join('')
      : '<option value="">（无可用镜像，请先导入）</option>';
    document.getElementById('target-list').innerHTML = machines.length
      ? machines.map(m =>
        '<label class="target-item"><input type="checkbox" value="' + esc(m.id) + '"> ' +
        esc(m.hostname || m.id.slice(0, 10)) +
        ' <span class="mono small">' + esc(m.mac || '') + '</span></label>').join('')
      : '<span class="placeholder-tip">暂无设备，请让 Agent 注册</span>';
  }

  window.createJob = async function () {
    const name = document.getElementById('job-name').value.trim();
    const imageId = document.getElementById('job-image').value;
    const targets = [...document.querySelectorAll('#target-list input:checked')]
      .map(cb => cb.value);
    if (!name || !imageId || !targets.length) {
      alert('请填写批次名称、选择镜像并勾选目标设备'); return;
    }
    const r = await fetch('/api/v1/jobs', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, image_id: imageId, target_machine_ids: targets })
    });
    if (!r.ok) { alert('创建失败：' + (await r.json()).detail); return; }
    document.getElementById('job-name').value = '';
    loadJobs();
  };

  function statusBadge(status) {
    const map = {
      draft: ['', '草稿'], running: ['run', '运行中'], paused: ['warn', '已暂停'],
      stopped: ['warn', '已停止'], finished: ['ok', '已完成'],
    };
    const entry = map[status] || ['', status];
    return '<span class="badge ' + entry[0] + '">' + esc(entry[1]) + '</span>';
  }

  window.loadJobs = async function () {
    const r = await fetch('/api/v1/jobs');
    if (!r.ok) return;
    const jobs = (await r.json()).jobs;
    const tbody = document.getElementById('job-rows');
    if (!jobs.length) {
      tbody.innerHTML = '<tr><td colspan="6" class="placeholder-tip">暂无批次</td></tr>';
      return;
    }
    tbody.innerHTML = jobs.map(j => {
      const id = esc(j.id);
      let actions = '';
      if (j.status === 'draft') {
        actions = '<button class="btn btn-plain" onclick="startJob(\'' + id +
          '\')">启动</button> ';
      } else if (j.status === 'running') {
        actions = '<button class="btn btn-plain" onclick="pauseJob(\'' + id +
          '\')">暂停</button> <button class="btn btn-plain danger-text" onclick="stopJob(\'' +
          id + '\')">停止</button> ';
      } else if (j.status === 'paused') {
        actions = '<button class="btn btn-plain" onclick="resumeJob(\'' + id +
          '\')">恢复</button> <button class="btn btn-plain danger-text" onclick="stopJob(\'' +
          id + '\')">停止</button> ';
      }
      if (j.status !== 'running') {
        actions += '<button class="btn btn-plain danger-text" onclick="deleteJob(\'' +
          id + '\')">删除</button>';
      }
      const progress = j.total
        ? '<span class="badge ok">' + j.done + '</span>/' + j.total +
          (j.failed ? ' <span class="badge warn">失败 ' + j.failed + '</span>' : '')
        : '-';
      return '<tr><td>' + esc(j.name) + '</td><td>' + statusBadge(j.status) + '</td>' +
        '<td>' + (j.destructive_authorized ? '<span class="badge warn">已授权擦盘</span>'
          : '<span class="badge">未授权</span>') + '</td>' +
        '<td>' + progress + '</td>' +
        '<td class="small">' + esc((j.created_at || '').replace('T', ' ').slice(0, 19)) + '</td>' +
        '<td>' + actions + '</td></tr>';
    }).join('');
  };

  async function jobAction(id, action, confirmText, body) {
    if (confirmText && !confirm(confirmText)) return;
    const r = await fetch('/api/v1/jobs/' + id + '/' + action, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {})
    });
    if (!r.ok) { alert((await r.json()).detail); return; }
    loadJobs();
  }

  window.startJob = id => jobAction(id, 'start',
    '启动批次将授权擦除目标机器磁盘并开始 PXE 部署，确认？',
    { destructive_authorized: true });
  window.pauseJob = id => jobAction(id, 'pause');
  window.resumeJob = id => jobAction(id, 'resume');
  window.stopJob = id => jobAction(id, 'stop', '停止批次？目标机器将回退本地引导。');
  window.deleteJob = async id => {
    if (!confirm('删除该批次记录？')) return;
    await fetch('/api/v1/jobs/' + id, { method: 'DELETE' });
    loadJobs();
  };

  loadImagesAndMachines();
  loadJobs();
  setInterval(loadJobs, 10000);
})();
