/* 预加载脚本：向控制台页面暴露受控的更新与信息接口 */
const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('ikedeploy', {
  info: () => ipcRenderer.invoke('ikedeploy:info'),
  /* 本地路径选择：mode = 'file' | 'folder' | 'both'（返回选中路径或 null） */
  pickPath: options => ipcRenderer.invoke('ikedeploy:pick-path', options),
  /* 在资源管理器中打开目录 */
  openPath: target => ipcRenderer.invoke('ikedeploy:open-path', target),
  updateState: () => ipcRenderer.invoke('ikedeploy:update-state'),
  updateCheck: () => ipcRenderer.invoke('ikedeploy:update-check'),
  updateChoice: choice => ipcRenderer.invoke('ikedeploy:update-choice', choice),
  updateCancel: () => ipcRenderer.invoke('ikedeploy:update-cancel'),
  updateDismiss: () => ipcRenderer.invoke('ikedeploy:update-dismiss'),
  onUpdateState: callback => {
    const handler = (_event, state) => callback(state);
    ipcRenderer.on('ikedeploy:update-state', handler);
    return () => ipcRenderer.removeListener('ikedeploy:update-state', handler);
  }
});
