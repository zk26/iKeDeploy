/* iKeDeploy 自动更新器
 * 更新源策略（与 iKeeTeacherTool 同一套已验证机制）：
 * 1. 元数据按顺序尝试：Gitee（国内可直连）→ GitHub API → jsDelivr 等镜像；
 *    每次检测并发/顺序探测，哪个源先返回有效新版本就用哪个。
 * 2. 下载地址候选：latest.json 的 urls（GitHub + Gitee）→ 官方直链 → 国内加速代理兜底。
 * 3. 下载前并发测速（Range 取首块），自动选择最快节点。
 * 4. 最终完整性由 SHA-256 校验兜底，任何镜像被篡改都会校验失败。
 */

const { createHash } = require('crypto');
const fs = require('fs');
const os = require('os');
const path = require('path');
const { Readable, Transform } = require('stream');
const { pipeline } = require('stream/promises');

const githubRepo = 'zk26/iKeDeploy';
const giteeRepo = 'ikee002/iKeDeploy';
const LATEST_PATH = 'updates/latest.json';
// 安装包上限 2GB（含服务端内核，留足余量）
const MAX_INSTALLER = 2 * 1024 * 1024 * 1024;

const GITHUB_REDIRECTS = ['release-assets.githubusercontent.com', 'objects.githubusercontent.com', 'github-releases.githubusercontent.com'];
const GITEE_REDIRECTS = ['gitee.com', 'raw.giteeusercontent.com', 'gitee-releases.oss-cn-beijing.aliyuncs.com'];
const MIRROR_REDIRECTS = GITHUB_REDIRECTS.concat(GITEE_REDIRECTS);
// latest.json 未提供 urls 时的兜底下载基地址（正常情况下不会走到）
const FALLBACK_ASSETS = 'https://github.com/' + githubRepo + '/releases/download/';
// 国内下载加速代理（最终完整性由 SHA-256 校验兜底）
const PROXY_PREFIXES = ['https://ghfast.top/', 'https://gh-proxy.com/'];

/* 更新源按顺序尝试：先元数据镜像（国内可直连，秒级返回），再官方 API。
   latest.json 由发布 workflow 自动生成；CDN 缓存旧版本时客户端自动跳下一个源。 */
const sources = [
  {
    name: 'Gitee',
    kind: 'latest',
    metadata: 'https://gitee.com/' + giteeRepo + '/raw/main/' + LATEST_PATH,
    assets: FALLBACK_ASSETS,
    redirects: GITEE_REDIRECTS
  },
  {
    name: 'GitHub',
    kind: 'github',
    metadata: 'https://api.github.com/repos/' + githubRepo + '/releases?per_page=10',
    assets: 'https://github.com/' + githubRepo + '/releases/download/',
    redirects: GITHUB_REDIRECTS
  },
  {
    name: 'jsDelivr',
    kind: 'latest',
    metadata: 'https://fastly.jsdelivr.net/gh/' + githubRepo + '@main/' + LATEST_PATH,
    assets: FALLBACK_ASSETS,
    redirects: MIRROR_REDIRECTS
  },
  {
    name: '国内镜像 A',
    kind: 'latest',
    metadata: 'https://jsd.onmicrosoft.cn/gh/' + githubRepo + '@main/' + LATEST_PATH,
    assets: FALLBACK_ASSETS,
    redirects: MIRROR_REDIRECTS
  },
  {
    name: '国内镜像 B',
    kind: 'latest',
    metadata: 'https://cdn.jsdmirror.com/gh/' + githubRepo + '@main/' + LATEST_PATH,
    assets: FALLBACK_ASSETS,
    redirects: MIRROR_REDIRECTS
  }
];

function versionParts(value) {
  const match = /^v?(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})$/.exec(value);
  return match ? match.slice(1).map(Number) : null;
}

function compareVersions(left, right) {
  const a = versionParts(left);
  const b = versionParts(right);
  return a[0] - b[0] || a[1] - b[1] || a[2] - b[2];
}

function isInstaller(name, version) {
  // 归一化匹配：忽略分隔符差异，要求 iKedeploy 安装包名 + 版本号 + exe 后缀
  const norm = String(name).toLowerCase().replace(/[^a-z0-9]/g, '');
  const digits = version.replace(/\./g, '');
  return norm.indexOf('ikedeploy') === 0 && norm.indexOf(digits) >= 0 && norm.lastIndexOf('exe') === norm.length - 3;
}

function digest(value) {
  const match = /^(?:sha256:)?([a-f0-9]{64})(?:\s|$)/i.exec(String(value || '').trim());
  return match ? match[1].toLowerCase() : '';
}

function parseUrl(value) {
  try {
    const url = new URL(value);
    return url.protocol === 'https:' && !url.port && !url.username && !url.password ? url : null;
  } catch {
    return null;
  }
}

/* 单个资产的候选下载地址：latest.json 的 urls 优先，官方直链次之，最后拼代理兜底 */
function assetUrls(source, tag, asset) {
  const urls = [];
  const push = value => {
    const url = parseUrl(value);
    if (url && urls.indexOf(url.href) < 0) urls.push(url.href);
  };
  if (Array.isArray(asset.urls)) asset.urls.forEach(push);
  const published = typeof asset.browser_download_url === 'string' ? parseUrl(asset.browser_download_url) : null;
  if (published) {
    if (source.kind === 'github') {
      if (published.origin === 'https://github.com' && published.pathname.startsWith('/' + githubRepo + '/releases/download/')) push(published.href);
    } else if (source.kind === 'gitee') {
      if (published.origin === 'https://gitee.com' && (published.pathname.startsWith('/' + giteeRepo + '/attach_files/') ||
          published.pathname.startsWith('/' + giteeRepo + '/releases/download/'))) push(published.href);
    } else {
      push(published.href);
    }
  }
  if (!urls.length) {
    const base = source.kind === 'latest' ? source.assets : source.assets + encodeURIComponent(tag) + '/';
    push(base + encodeURIComponent(asset.name));
  }
  // 追加国内代理地址兜底：直链被墙/重定向异常时仍可下载
  urls.slice().forEach(u => PROXY_PREFIXES.forEach(px => push(px + u)));
  return urls;
}

function releaseInfo(source, release) {
  const tag = String(release.tag_name || release.version || '');
  const parts = versionParts(tag);
  if (!parts || release.draft || release.prerelease) return null;
  const version = parts.join('.');
  const assets = Array.isArray(release.assets) ? release.assets : [];
  const asset = assets.find(item => item && isInstaller(item.name, version));
  if (!asset) return null;

  const urls = assetUrls(source, tag, asset);
  if (!urls.length) throw new Error('安装包下载地址无效');

  const base = source.kind === 'latest' ? source.assets : source.assets + encodeURIComponent(tag) + '/';
  const sidecar = assets.find(item => item && (item.name === asset.name + '.sha256' || item.name === asset.name + '.sha256.txt'));
  const sidecarUrl = sidecar && typeof sidecar.browser_download_url === 'string' ? parseUrl(sidecar.browser_download_url) : null;
  const checksumUrl = sidecarUrl ? sidecarUrl.href : base + encodeURIComponent(asset.name + '.sha256');
  const sha256 = digest(asset.digest || asset.sha256);
  if (!sha256 && !sidecar) throw new Error('缺少安装包 SHA-256');
  return {
    source,
    version,
    notes: String(release.body || release.notes || '').slice(0, 3000),
    urls,
    checksumUrl,
    sha256
  };
}

function createUpdater(fetch, currentVersion, updateStatus) {
  let candidate;
  let rankedPromise; // 检测到新版本后立即预选最快下载节点（检测期间后台测速）
  let checking;
  let work;
  let activeDownload;
  let cancelled = false;

  async function request(url, source, signal, follow) {
    if (follow) {
      // 下载走自动跟随重定向；镜像域名白名单由最终 SHA-256 校验兜底
      const response = await fetch(url, { redirect: 'follow', signal,
        headers: { 'User-Agent': 'iKeDeploy/' + currentVersion } });
      if (!response.ok) {
        if (response.body) await response.body.cancel();
        throw new Error('HTTP ' + response.status);
      }
      return response;
    }
    for (let redirect = 0; redirect < 5; redirect++) {
      const response = await fetch(url, {
        redirect: 'manual',
        signal,
        headers: { 'User-Agent': 'iKeDeploy/' + currentVersion }
      });
      if (![301, 302, 303, 307, 308].includes(response.status)) {
        if (!response.ok) {
          if (response.body) await response.body.cancel();
          throw new Error('HTTP ' + response.status);
        }
        return response;
      }
      const location = response.headers.get('location');
      if (response.body) await response.body.cancel();
      if (!location || !source) throw new Error('更新地址重定向无效');
      const next = new URL(location, url);
      if (next.protocol !== 'https:' || next.port || next.username || next.password ||
          !source.redirects.includes(next.hostname)) throw new Error('更新地址重定向无效');
      url = next.href;
    }
    throw new Error('更新地址重定向次数过多');
  }

  async function readText(url, source, limit) {
    const response = await request(url, source, AbortSignal.timeout(10000));
    const chunks = [];
    let size = 0;
    for await (const chunk of Readable.fromWeb(response.body)) {
      size += chunk.length;
      if (size > limit) throw new Error('更新信息超出大小限制');
      chunks.push(chunk);
    }
    return Buffer.concat(chunks).toString('utf8');
  }

  async function findRelease(source, wantedVersion) {
    // CDN 镜像可能长期缓存旧内容：附加时间戳参数绕过边缘缓存
    const bust = source.kind === 'latest'
      ? source.metadata + (source.metadata.includes('?') ? '&' : '?') + '_=' + Date.now()
      : source.metadata;
    const data = JSON.parse(await readText(bust, source, 1024 * 1024));
    const releases = source.kind === 'latest' && data && data.version ? [data] : data;
    if (!Array.isArray(releases)) throw new Error('更新源返回格式无效');
    let unusable = false;
    const updates = [];
    for (const release of releases) {
      if (!release || typeof release !== 'object' || release.draft || release.prerelease) continue;
      const tag = String(release.tag_name || release.version || '');
      if (!versionParts(tag) || compareVersions(tag, currentVersion) <= 0) continue;
      if (wantedVersion && compareVersions(tag, wantedVersion) !== 0) continue;
      try {
        const info = releaseInfo(source, release);
        if (info) updates.push(info);
        else unusable = true;
      } catch {
        unusable = true;
      }
    }
    updates.sort((a, b) => compareVersions(b.version, a.version));
    if (!updates.length && unusable) throw new Error('发行版缺少可校验的安装包');
    return updates[0];
  }

  async function checkSources() {
    candidate = undefined;
    rankedPromise = undefined;
    let successful = 0;
    let failed = 0;
    for (const source of sources) {
      try {
        candidate = await findRelease(source);
        successful++;
        if (candidate) {
          // 检测到新版本后立即后台测速预选最快下载节点，点「立即更新」时无需再等
          rankedPromise = rankUrls(candidate.urls, true)
            .then(urls => ({ version: candidate.version, urls }))
            .catch(() => undefined);
          return { version: candidate.version, notes: candidate.notes, source: source.name };
        }
      } catch {
        failed++;
      }
    }
    if (!successful || failed === sources.length) throw new Error('暂时无法连接更新源');
    return null;
  }

  async function fetchInstaller(release, url, expected, partial, folder) {
    updateStatus('正在从 ' + release.source.name + ' 下载更新…');
    const controller = new AbortController();
    const overall = AbortSignal.timeout(30 * 60 * 1000);
    const signal = typeof AbortSignal.any === 'function' ? AbortSignal.any([controller.signal, overall]) : controller.signal;
    activeDownload = { controller, stream: null };
    try {
      const response = await request(url, release.source, signal, true);
      if (cancelled) {
        if (response.body) await response.body.cancel();
        throw new Error('下载已取消');
      }
      const hash = createHash('sha256');
      const total = Number(response.headers.get('content-length'));
      let bytes = 0;
      let progress = -1;
      let watchdog = null;
      // 看门狗：60 秒没有新数据视为连接停滞，中止本次请求换下一个地址
      const arm = () => {
        if (watchdog) clearTimeout(watchdog);
        watchdog = setTimeout(() => {
          watchdog = null;
          const err = new Error('下载连接停滞（超过 60 秒无数据）');
          try { controller.abort(err); } catch (e) {}
          try { if (activeDownload && activeDownload.stream) activeDownload.stream.destroy(err); } catch (e) {}
        }, 60000);
      };
      const meter = new Transform({
        transform(chunk, encoding, callback) {
          bytes += chunk.length;
          if (bytes > MAX_INSTALLER) return callback(new Error('安装包超出大小限制'));
          hash.update(chunk);
          arm();
          const percent = total > 0 ? Math.min(99, Math.floor(bytes * 100 / total)) : null;
          if (percent !== progress && (percent === null || percent >= progress + 1)) {
            progress = percent;
            updateStatus(percent === null ? '正在从 ' + release.source.name + ' 下载更新…' :
              '正在从 ' + release.source.name + ' 下载更新 · ' + percent + '%');
          }
          callback(null, chunk);
        }
      });
      const source = Readable.fromWeb(response.body);
      if (activeDownload) activeDownload.stream = source;
      arm();
      try {
        await pipeline(source, meter, fs.createWriteStream(partial, { flags: 'w' }));
      } finally {
        if (watchdog) clearTimeout(watchdog);
      }
      if (hash.digest('hex') !== expected) throw new Error('安装包 SHA-256 校验失败');
      const file = path.join(folder, 'installer.exe');
      await fs.promises.rename(partial, file);
      return { file, folder };
    } finally {
      activeDownload = undefined;
    }
  }

  function hostLabel(url) {
    try { return new URL(url).host; } catch (e) { return url; }
  }

  /* 并发探测全部候选节点首块响应耗时（Range 只取 1KB 即断开），按耗时排序 */
  async function probeUrl(url, timeoutMs) {
    const t0 = Date.now();
    const response = await fetch(url, { redirect: 'follow', signal: AbortSignal.timeout(timeoutMs),
      headers: { 'Range': 'bytes=0-1023', 'User-Agent': 'iKeDeploy/' + currentVersion } });
    const reader = response.body.getReader();
    const first = await reader.read();
    const ms = Date.now() - t0;
    try { await reader.cancel(); } catch (e) {}
    if (!response.ok && response.status !== 206) throw new Error('HTTP ' + response.status);
    if (first.done) throw new Error('无响应数据');
    return ms;
  }

  async function rankUrls(urls, quiet) {
    if (!quiet) updateStatus('正在测速 ' + urls.length + ' 个下载节点，选择最快的一条…');
    const probed = await Promise.all(urls.map(async url => {
      try { return { url, ms: await probeUrl(url, 8000) }; }
      catch (e) { return { url, ms: Infinity }; }
    }));
    probed.sort((a, b) => a.ms - b.ms);
    const best = probed[0];
    if (best.ms === Infinity) throw new Error('所有下载节点测速失败');
    if (!quiet) updateStatus('已选定最快节点：' + hostLabel(best.url) + '（' + (best.ms < 1000 ? best.ms + 'ms' : (best.ms / 1000).toFixed(1) + 's') + '），开始下载…');
    return probed.map(p => p.url);
  }

  async function downloadAsset(release, folder) {
    const expected = release.sha256 || digest(await readText(release.checksumUrl, release.source, 4096));
    if (!expected) throw new Error('安装包 SHA-256 无效');
    const partial = path.join(folder, 'installer.part');
    // 优先用检测阶段预选好的最快节点；预选结果只消费一次，重试时重新测速
    let ordered;
    if (rankedPromise) {
      const pre = await rankedPromise;
      rankedPromise = undefined;
      if (pre && pre.version === release.version) {
        updateStatus('已选定最快节点：' + hostLabel(pre.urls[0]) + '，开始下载…');
        ordered = pre.urls;
      }
    }
    if (!ordered) ordered = await rankUrls(release.urls);
    let failure;
    for (const url of ordered) {
      if (cancelled) throw new Error('下载已取消');
      try {
        return await fetchInstaller(release, url, expected, partial, folder);
      } catch (error) {
        if (cancelled) throw new Error('下载已取消');
        failure = error;
        await fs.promises.rm(partial, { force: true });
      }
    }
    throw new Error('安装包下载失败' + (failure ? '：' + failure.message : ''));
  }

  async function downloadWithFallback(selected) {
    const folder = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'ikedeploy-update-'));
    let failure;
    try {
      for (const source of sources.slice(sources.indexOf(selected.source))) {
        if (cancelled) throw new Error('下载已取消');
        try {
          const release = source === selected.source ? selected : await findRelease(source, selected.version);
          if (!release) continue;
          updateStatus('正在从 ' + source.name + ' 下载更新…');
          return await downloadAsset(release, folder);
        } catch (error) {
          if (cancelled) throw new Error('下载已取消');
          failure = error;
          await fs.promises.rm(path.join(folder, 'installer.part'), { force: true });
        }
      }
      throw new Error('下载更新失败' + (failure ? '：' + failure.message : ''));
    } catch (error) {
      await fs.promises.rm(folder, { recursive: true, force: true });
      throw error;
    }
  }

  return {
    check() {
      if (!checking) checking = checkSources().finally(() => { checking = undefined; });
      return checking;
    },
    download() {
      if (!candidate) return Promise.reject(new Error('没有待安装的更新'));
      if (!work) {
        cancelled = false;
        work = downloadWithFallback(candidate).finally(() => { work = undefined; activeDownload = undefined; });
      }
      return work;
    },
    cancelDownload() {
      if (!work) return false;
      cancelled = true;
      if (activeDownload) {
        try { activeDownload.controller.abort(new Error('下载已取消')); } catch (e) {}
        try { if (activeDownload.stream) activeDownload.stream.destroy(new Error('下载已取消')); } catch (e) {}
      }
      return true;
    }
  };
}

module.exports = { createUpdater };
