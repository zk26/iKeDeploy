const { app, BrowserWindow, Menu, dialog, ipcMain, net, shell } = require('electron');
const { createUpdater } = require('./iKeDeploy-update');
const fs = require('fs');
const http = require('http');
const os = require('os');
const path = require('path');
const { spawn } = require('child_process');

/* 主进程文件日志：Electron GUI 输出无法重定向，统一写 data/electron.log 排障 */
function logLine(level, message) {
  try {
    const packaged = fs.existsSync(path.join(process.resourcesPath, 'server', 'ikedeploy-server.exe'));
    const dir = packaged ? path.join(app.getPath('userData'), 'data') : path.join(__dirname, '..', 'data');
    fs.mkdirSync(dir, { recursive: true });
    fs.appendFileSync(path.join(dir, 'electron.log'),
      new Date().toISOString() + ' | ' + level + ' | ' + message + '\n');
  } catch (e) { /* 日志失败不影响运行 */ }
}

/* ------------------------------------------------------------------ *
 * 运行模式与数据目录
 * - 开发模式：源码目录运行 Python 服务端，数据放在项目 data/
 * - 安装模式：启动打包好的 ikedeploy-server.exe（extraResources），
 *   数据放在 %APPDATA%/iKeDeploy，升级重装不影响数据
 * ------------------------------------------------------------------ */

const SERVER_PORT = Number(process.env.IKEDEPLOY_PORT) || 8080;
const BASE_URL = 'http://127.0.0.1:' + SERVER_PORT;

/* 运行模式检测：Electron 33 的 app.isPackaged 在开发模式也可能为 true，
   改用「resources/server/ikedeploy-server.exe 是否存在」判断安装模式 */
const PACKAGED_SERVER_EXE = path.join(process.resourcesPath, 'server', 'ikedeploy-server.exe');
const IS_PACKAGED = fs.existsSync(PACKAGED_SERVER_EXE);

logLine('info', '主进程模块加载：port=' + SERVER_PORT + ' packaged=' + IS_PACKAGED);

/* 安装目录可写探测：写入测试文件后立即删除 */
function isWritable(dir) {
  try {
    fs.mkdirSync(dir, { recursive: true });
    const probe = path.join(dir, '.write-test');
    fs.writeFileSync(probe, 'ok');
    fs.unlinkSync(probe);
    return true;
  } catch (e) { return false; }
}

function resolveDataDir() {
  if (!IS_PACKAGED) {
    const devDir = path.join(__dirname, '..', 'data');
    fs.mkdirSync(devDir, { recursive: true });
    return devDir;
  }
  /* 默认跟随安装路径：<安装目录>\data（用户要求，不落 C 盘 AppData）。
     仅当装进受保护目录（如 Program Files）不可写时才回退 AppData */
  const installDataDir = path.join(path.dirname(process.execPath), 'data');
  if (isWritable(installDataDir)) return installDataDir;
  const fallback = path.join(app.getPath('userData'), 'data');
  fs.mkdirSync(fallback, { recursive: true });
  logLine('warn', '安装目录下 data 不可写，数据目录回退 AppData：' + fallback);
  return fallback;
}

function resolveServerCommand() {
  if (!IS_PACKAGED) {
    return { command: process.env.IKEDEPLOY_PYTHON || 'python', args: ['main.py', '--port', String(SERVER_PORT)], cwd: path.join(__dirname, '..') };
  }
  if (!fs.existsSync(PACKAGED_SERVER_EXE)) throw new Error('找不到服务端内核：' + PACKAGED_SERVER_EXE);
  return { command: PACKAGED_SERVER_EXE, args: ['--port', String(SERVER_PORT)], cwd: path.dirname(PACKAGED_SERVER_EXE) };
}

/* ------------------------------------------------------------------ *
 * Python 服务端生命周期
 * ------------------------------------------------------------------ */

let serverProcess = null;
let quitting = false;

/* 目录覆盖配置：data/data-config.json 由设置页写入，重启生效
   { "data_dir": "...", "payload_dir": "..." } */
function resolveDirOverrides(defaultDataDir) {
  try {
    const configPath = path.join(defaultDataDir, 'data-config.json');
    if (!fs.existsSync(configPath)) return {};
    const config = JSON.parse(fs.readFileSync(configPath, 'utf8'));
    const overrides = {};
    if (config.data_dir && fs.existsSync(config.data_dir)) {
      overrides.dataDir = config.data_dir;
    }
    if (config.payload_dir && fs.existsSync(config.payload_dir)) {
      overrides.payloadDir = config.payload_dir;
    }
    return overrides;
  } catch (e) {
    logLine('warn', '读取目录覆盖配置失败：' + e.message);
    return {};
  }
}

function startServer() {
  const defaultDataDir = resolveDataDir();
  const overrides = resolveDirOverrides(defaultDataDir);
  const dataDir = overrides.dataDir || defaultDataDir;
  const { command, args, cwd } = resolveServerCommand();
  logLine('info', '启动服务端内核：' + command + ' ' + args.join(' ') +
    ' data=' + dataDir +
    (overrides.payloadDir ? ' payload=' + overrides.payloadDir : ''));
  serverProcess = spawn(command, args, {
    cwd,
    env: {
      ...process.env,
      IKEDEPLOY_DATA_DIR: dataDir,
      ...(overrides.payloadDir ? { IKEDEPLOY_PAYLOAD_DIR: overrides.payloadDir } : {}),
      IKEDEPLOY_PORT: String(SERVER_PORT),
      PYTHONUNBUFFERED: '1'
    },
    windowsHide: true,
    stdio: ['ignore', 'pipe', 'pipe']
  });
  serverProcess.stdout.on('data', d => logLine('server', String(d).trim()));
  serverProcess.stderr.on('data', d => logLine('server-err', String(d).trim()));
  serverProcess.on('error', err => logLine('error', '服务端内核启动失败：' + err.message));
  serverProcess.on('exit', code => {
    logLine('info', '服务端内核退出，code=' + code);
    serverProcess = null;
  });
  return serverProcess;
}

function stopServer() {
  if (!serverProcess) return;
  const child = serverProcess;
  serverProcess = null;
  try { child.kill(); } catch (e) {}
  // 给内核 3 秒优雅退出，超时强杀（防止占用端口残留）
  setTimeout(() => {
    try { if (!child.killed) child.kill('SIGKILL'); } catch (e) {}
  }, 3000).unref();
}

function waitForServer(timeoutMs) {
  // 打包版 PyInstaller 内核冷启动实测约 20 秒，超时取 90 秒留足余量
  const deadline = Date.now() + (timeoutMs || 90000);
  return new Promise((resolve, reject) => {
    const attempt = () => {
      const request = http.get(BASE_URL + '/api/v1/health', { timeout: 2000 }, response => {
        response.resume();
        if (response.statusCode === 200) return resolve();
        retry();
      });
      request.on('error', retry);
      request.on('timeout', () => { request.destroy(); retry(); });
    };
    const retry = () => {
      if (Date.now() > deadline) return reject(new Error('服务端内核启动超时（' + BASE_URL + '）'));
      setTimeout(attempt, 400);
    };
    attempt();
  });
}

/* ------------------------------------------------------------------ *
 * 更新（软件内直接更新，多源测速选节点，SHA-256 校验兜底）
 * ------------------------------------------------------------------ */

let updater = null;
let updateState = { status: '', offer: null, busy: false };
let lastOffer = null;
/* 用户对某版本选择「暂不更新」后记录版本号：右上角版本号挂红点，不再重复弹窗；
   出现更新的版本号时重新弹窗提醒 */
let dismissedVersion = null;

function readAppVersion() {
  return app.getVersion();
}

function currentDismissed() {
  return !updateState.busy && !!lastOffer && dismissedVersion === lastOffer.version;
}

function setUpdateState(state) {
  updateState = { ...updateState, ...state };
  // 从状态文字解析下载百分比，供前端进度条使用（无百分比表示进度未知）
  const match = /(\d+)%/.exec(String(updateState.status || ''));
  updateState.progress = match ? Number(match[1]) : null;
  updateState.dismissed = currentDismissed();
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send('ikedeploy:update-state', { ...updateState, appVersion: readAppVersion() });
  }
}

async function checkForUpdates() {
  if (!updater || updateState.busy) return updateState;
  setUpdateState({ status: '正在检查更新…', busy: true, offer: null });
  try {
    const offer = await updater.check();
    if (offer) lastOffer = offer;
    setUpdateState({
      status: offer ? '发现新版本 v' + offer.version : '已是最新版本 v' + readAppVersion(),
      offer, busy: false
    });
    // 启动自动检查 / 手动检查发现新版本：弹窗提醒（用户「暂不更新」过的版本不再打扰）
    if (offer && dismissedVersion !== offer.version &&
        mainWindow && !mainWindow.isDestroyed()) {
      const { response } = await dialog.showMessageBox(mainWindow, {
        type: 'info',
        title: 'iKeDeploy 更新',
        message: '发现新版本 v' + offer.version,
        detail: '当前版本 v' + readAppVersion() + '，是否立即更新？\n'
          + '下载安装约需 1-2 分钟，期间软件会自动关闭并重新启动。\n'
          + '选择「暂不更新」后，右上角版本号会显示红点提醒。',
        buttons: ['立即更新', '暂不更新'],
        defaultId: 0,
        cancelId: 1,
        noLink: true,
      });
      if (response === 0) {
        installUpdate();
      } else {
        dismissedVersion = offer.version;
        setUpdateState({});
      }
    }
    return updateState;
  } catch (error) {
    setUpdateState({ status: error.message, busy: false });
    return updateState;
  }
}

/* 清理历次更新残留的临时安装包（更新成功路径下安装程序运行中被锁定无法即时删除，
   启动时兜底清扫；个别仍被占用的文件删除失败静默跳过） */
async function cleanupUpdateTemp() {
  try {
    const entries = await fs.promises.readdir(os.tmpdir(), { withFileTypes: true });
    await Promise.all(entries.filter(e => e.isDirectory() && e.name.startsWith('ikedeploy-update-'))
      .map(e => fs.promises.rm(path.join(os.tmpdir(), e.name), { recursive: true, force: true }).catch(() => {})));
  } catch (e) { /* 清理失败不影响运行 */ }
}

async function installUpdate() {
  dismissedVersion = null; // 用户选择了更新，红点提示清除
  setUpdateState({ busy: true, status: '正在下载更新…' });
  let downloaded;
  let keep = false;
  try {
    downloaded = await updater.download();
    if (!mainWindow || mainWindow.isDestroyed()) return;
    // 安装前明确提示：软件即将关闭并打开安装向导，避免用户误以为没反应
    setUpdateState({ status: '更新包已下载完成' });
    const { response } = await dialog.showMessageBox(mainWindow, {
      type: 'info',
      title: 'iKeDeploy 更新',
      message: '更新包已下载完成',
      detail: '点击「立即安装」后软件将自动关闭并打开安装向导，'
        + '按提示点击「下一步 → 安装 → 完成」即可（约 1 分钟），'
        + '向导最后可勾选立即启动新版本。',
      buttons: ['立即安装', '稍后'],
      defaultId: 0,
      cancelId: 1,
      noLink: true,
    });
    if (response !== 0) {
      setUpdateState({
        status: '更新包已下载完成，稍后可重新点击版本号更新',
        busy: false,
        offer: lastOffer,
      });
      return;
    }
    setUpdateState({ status: '正在启动安装程序，软件即将关闭…' });
    // 给界面留出渲染提示文字的时间
    await new Promise(resolve => setTimeout(resolve, 800));
    // 显示安装向导（不加 /S 静默参数）：用户能看到安装进度，完成即更新；
    // 远程/自动化场景自行运行 setup.exe 并附加 /S 仍可静默安装
    const args = ['--updated', '--force-run', '/D=' + path.dirname(process.execPath)];
    const installer = spawn(downloaded.file, args, { detached: true, stdio: 'ignore', windowsHide: true });
    await new Promise((resolve, reject) => {
      installer.once('error', reject);
      installer.once('spawn', () => { installer.unref(); resolve(); });
    });
    keep = true;
    quitting = true;
    app.quit();
  } catch (error) {
    const cancelled = String(error.message || '').indexOf('已取消') >= 0;
    setUpdateState({
      status: cancelled ? '已取消下载更新，可重新点击版本号检测更新' : '更新未完成：' + error.message,
      busy: false,
      offer: cancelled ? null : lastOffer
    });
  } finally {
    if (downloaded && !keep) {
      await fs.promises.rm(downloaded.folder, { recursive: true, force: true }).catch(() => {});
    }
  }
}

function registerUpdateIpc() {
  const trusted = event => mainWindow && !mainWindow.isDestroyed() &&
    event.sender === mainWindow.webContents;
  ipcMain.handle('ikedeploy:update-state', event => trusted(event) ? { ...updateState, appVersion: readAppVersion() } : null);
  ipcMain.handle('ikedeploy:update-check', async event => {
    if (trusted(event)) await checkForUpdates();
    return { ...updateState, appVersion: readAppVersion() };
  });
  ipcMain.handle('ikedeploy:update-choice', (event, choice) => {
    if (!trusted(event) || updateState.busy) return;
    if (choice === 'now' && updateState.offer) void installUpdate();
  });
  ipcMain.handle('ikedeploy:update-cancel', event => trusted(event) ? !!(updater && updater.cancelDownload()) : false);
  ipcMain.handle('ikedeploy:update-dismiss', event => {
    if (!trusted(event)) return null;
    // 用户在手动检查弹窗选择「暂不更新」：记录版本号 → 红点提示
    if (lastOffer) dismissedVersion = lastOffer.version;
    setUpdateState({});
    return { ...updateState, appVersion: readAppVersion() };
  });
}

function registerAppIpc() {
  ipcMain.handle('ikedeploy:info', () => ({
    dataDir: resolveDataDir(),
    appVersion: readAppVersion(),
    serverUrl: BASE_URL,
    platform: process.platform
  }));
}

/* ------------------------------------------------------------------ *
 * 目录选择 / 打开目录（页面"浏览"按钮使用）
 * ------------------------------------------------------------------ */
ipcMain.handle('ikedeploy:pick-path', async (_event, options) => {
  const props = options && options.mode === 'folder'
    ? ['openDirectory']
    : (options && options.mode === 'both' ? ['openFile', 'openDirectory'] : ['openFile']);
  const dialogOptions = {
    title: (options && options.title) || '选择路径',
    properties: props,
  };
  if (Array.isArray(options && options.filters)) {
    dialogOptions.filters = options.filters;
  }
  const result = await dialog.showOpenDialog(mainWindow, dialogOptions);
  if (result.canceled || !result.filePaths.length) return null;
  return result.filePaths[0];
});

ipcMain.handle('ikedeploy:open-path', async (_event, target) => {
  if (typeof target !== 'string' || !target) return false;
  return shell.openPath(target);
});

/* ------------------------------------------------------------------ *
 * 应用窗口
 * ------------------------------------------------------------------ */

let mainWindow = null;

/* 装机任务进行中时关闭软件需二次确认（服务端 /deploy/active 判定） */
let closeConfirmed = false;

function fetchActiveTasks(timeoutMs) {
  return new Promise(resolve => {
    const request = http.get(BASE_URL + '/api/v1/deploy/active', { timeout: timeoutMs || 2000 }, response => {
      let data = '';
      response.on('data', chunk => { data += chunk; });
      response.on('end', () => {
        try { resolve(JSON.parse(data)); } catch (e) { resolve(null); }
      });
    });
    request.on('error', () => resolve(null));
    request.on('timeout', () => { request.destroy(); resolve(null); });
  });
}

async function confirmClose() {
  const state = await fetchActiveTasks();
  if (!state || !state.active) {
    closeConfirmed = true;
    app.quit();
    return;
  }
  const { response } = await dialog.showMessageBox(mainWindow, {
    type: 'warning',
    title: 'iKeDeploy',
    message: '有任务正在进行中，确定要关闭软件吗？',
    detail: state.detail +
      '\n\n任务完成前请保持软件运行；如确认关闭，进行中的装机将失败。',
    buttons: ['取消', '仍要关闭'],
    defaultId: 0,
    cancelId: 0,
    noLink: true,
  });
  if (response === 1) {
    closeConfirmed = true;
    app.quit();
  }
}

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1440,
    height: 900,
    minWidth: 1080,
    minHeight: 700,
    show: false,
    backgroundColor: '#f5f7fb',
    title: 'iKeDeploy｜ikee装机中心',
    /* 打包模式用 exe 内嵌图标，开发模式用 assets/icon.png */
    icon: IS_PACKAGED ? undefined : path.join(__dirname, '..', 'assets', 'icon.png'),
    webPreferences: {
      preload: path.join(__dirname, 'iKeDeploy-preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true
    }
  });
  Menu.setApplicationMenu(null);
  mainWindow.once('ready-to-show', () => mainWindow.show());
  mainWindow.on('close', event => {
    // 关闭确认必须同步拦截：先阻止默认关闭，再异步查询任务状态
    if (quitting || closeConfirmed) return;
    event.preventDefault();
    confirmClose();
  });
  mainWindow.on('closed', () => { mainWindow = null; });
  mainWindow.loadURL(BASE_URL + '/');
  // 控制台内链接一律走系统浏览器，避免窗口被跳走
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (/^https?:/i.test(url)) shell.openExternal(url);
    return { action: 'deny' };
  });
}

const gotLock = app.requestSingleInstanceLock();
if (!gotLock) {
  app.quit();
} else {
  app.on('second-instance', () => {
    if (mainWindow && !mainWindow.isDestroyed()) {
      if (mainWindow.isMinimized()) mainWindow.restore();
      mainWindow.focus();
    }
  });

  app.whenReady().then(async () => {
    logLine('info', '应用就绪，开始启动服务端内核');
    void cleanupUpdateTemp(); // 后台清理历次更新残留的临时安装包
    try {
      startServer();
      await waitForServer(90000);
      updater = createUpdater(net.fetch, readAppVersion(), status => setUpdateState({ status }));
    } catch (error) {
      logLine('error', '启动失败：' + String(error.message || error));
      dialog.showErrorBox('iKeDeploy 启动失败', String(error.message || error));
      app.quit();
      return;
    }
    logLine('info', '服务端内核就绪，创建主窗口');
    registerAppIpc();
    registerUpdateIpc();
    createWindow();
    mainWindow.webContents.once('did-finish-load', () => {
      // 启动后自动检查一次更新
      void checkForUpdates();
    });
  });

  process.on('uncaughtException', err => logLine('error', 'uncaughtException: ' + (err.stack || err.message)));
  process.on('unhandledRejection', reason => logLine('error', 'unhandledRejection: ' + String(reason)));

  app.on('before-quit', () => { quitting = true; stopServer(); });
  app.on('window-all-closed', () => app.quit());
  app.on('quit', () => stopServer());
}
