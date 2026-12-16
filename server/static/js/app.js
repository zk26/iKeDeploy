/* iKeDeploy 控制台前端逻辑：更新芯片（Electron 环境）+ 版本展示 */

/* 浏览文件/文件夹（Electron 环境弹系统对话框，写入 input；浏览器环境提示手动输入）
   mode: 'file' | 'folder' | 'both'；filters 仅 file 模式有效，如 [{name:'镜像文件', extensions:['iso','wim','esd']}] */
window.browseFor = async function (inputId, mode, title, filters) {
  const input = document.getElementById(inputId);
  if (!input) return;
  const api = window.ikedeploy;
  if (api && api.pickPath) {
    const picked = await api.pickPath({ mode: mode || 'file', title: title || '选择路径', filters: filters });
    if (picked) input.value = picked;
    return;
  }
  alert('当前环境不支持系统文件对话框，请在输入框中手动输入完整路径');
};

(function () {
  'use strict';
  const chip = document.getElementById('update-chip');
  if (!chip) return;

  const api = window.ikedeploy; // 仅 Electron 环境存在（preload 注入）
  if (!api) return;

  /* 更新进度弹窗：下载/安装过程必须明显可见，否则用户以为没点到更新 */
  let modal = null;

  function ensureModal() {
    if (modal) return modal;
    const mask = document.createElement('div');
    mask.id = 'update-progress-mask';
    mask.style.cssText = 'position:fixed;left:0;top:0;right:0;bottom:0;'
      + 'background:rgba(15,23,42,.45);display:none;align-items:center;'
      + 'justify-content:center;z-index:9999';
    const box = document.createElement('div');
    box.style.cssText = 'width:440px;background:#fff;border-radius:10px;'
      + 'padding:22px 24px;box-shadow:0 12px 40px rgba(0,0,0,.28)';
    box.innerHTML =
      '<div style="font-size:16px;font-weight:600;color:#0f172a;margin-bottom:6px">正在更新 iKeDeploy</div>'
      + '<div id="update-progress-text" style="color:#64748b;font-size:13px;margin-bottom:14px">准备中…</div>'
      + '<div style="height:10px;background:#e2e8f0;border-radius:6px;overflow:hidden">'
      + '<div id="update-progress-bar" style="height:100%;width:0;background:#2563eb;transition:width .3s"></div>'
      + '</div>'
      + '<div style="display:flex;justify-content:space-between;align-items:center;margin-top:12px">'
      + '<span id="update-progress-percent" style="font-size:13px;color:#2563eb;font-weight:600">0%</span>'
      + '<button id="update-progress-cancel" class="btn btn-plain">取消下载</button>'
      + '</div>';
    mask.appendChild(box);
    document.body.appendChild(mask);
    mask.querySelector('#update-progress-cancel').addEventListener('click', async () => {
      const button = mask.querySelector('#update-progress-cancel');
      button.disabled = true;
      button.textContent = '正在取消…';
      await api.updateCancel();
    });
    modal = mask;
    return modal;
  }

  function renderProgress(state) {
    const status = state.status || '';
    // 检查更新阶段不弹进度窗（右上角 chip 显示状态即可），只有下载/安装才弹
    if (!state.busy || /检查更新/.test(status)) {
      if (modal) modal.style.display = 'none';
      return;
    }
    const mask = ensureModal();
    mask.style.display = 'flex';
    const text = mask.querySelector('#update-progress-text');
    const bar = mask.querySelector('#update-progress-bar');
    const percent = mask.querySelector('#update-progress-percent');
    const cancel = mask.querySelector('#update-progress-cancel');
    text.textContent = status;

    if (typeof state.progress === 'number') {
      bar.style.width = state.progress + '%';
      bar.style.opacity = '1';
      percent.textContent = state.progress + '%';
    } else {
      // 测速 / 校验等进度未知阶段：满格半透明条
      bar.style.width = '100%';
      bar.style.opacity = '.35';
      percent.textContent = '';
    }
    // 已进入安装阶段后不可取消
    const installing = /安装程序|即将关闭/.test(status);
    cancel.style.display = installing ? 'none' : 'inline-block';
    if (!installing && cancel.disabled) {
      cancel.disabled = false;
      cancel.textContent = '取消下载';
    }
  }

  function render(state) {
    chip.classList.toggle('busy', !!state.busy);
    chip.classList.toggle('has-update', !!state.offer);
    // 「暂不更新」后红点提醒：版本号右上角小红圆点
    chip.classList.toggle('has-dot', !!state.dismissed);
    chip.textContent = state.offer ? ('新版本 v' + state.offer.version + ' · 点击更新')
      : (state.busy ? (state.status || '处理中…') : ('v' + (state.appVersion || window.__APP__.version)));
    chip.title = state.offer ? ('发现新版本 v' + state.offer.version + '，点击立即更新')
      : (state.status || '点击检查更新');
    renderProgress(state);
  }

  chip.addEventListener('click', async () => {
    const state = await api.updateState();
    if (!state) return;
    if (state.busy) {
      if (confirm('更新正在处理中，是否取消下载？')) await api.updateCancel();
      return;
    }
    if (state.offer) {
      const notes = state.offer.notes ? ('\n\n更新说明：\n' + state.offer.notes) : '';
      if (confirm('发现新版本 v' + state.offer.version + '，是否立即下载并安装？（来源：' +
          state.offer.source + '）' + notes)) {
        await api.updateChoice('now');
      } else {
        // 手动检查时选择暂不更新 → 同样挂红点
        const latest = await api.updateDismiss();
        if (latest) render(latest);
      }
      return;
    }
    await api.updateCheck();
  });

  api.onUpdateState(render);
  api.updateState().then(state => { if (state) render(state); });
})();
