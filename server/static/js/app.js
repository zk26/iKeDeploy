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

  function render(state) {
    chip.classList.toggle('busy', !!state.busy);
    chip.classList.toggle('has-update', !!state.offer);
    chip.textContent = state.offer ? ('新版本 v' + state.offer.version + ' · 点击更新')
      : (state.busy ? (state.status || '处理中…') : ('v' + (state.appVersion || window.__APP__.version)));
    chip.title = state.offer ? ('发现新版本 v' + state.offer.version + '，点击立即更新')
      : (state.status || '点击检查更新');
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
      }
      return;
    }
    await api.updateCheck();
  });

  api.onUpdateState(render);
  api.updateState().then(state => { if (state) render(state); });
})();
