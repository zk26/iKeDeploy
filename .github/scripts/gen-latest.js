/* 由发布 workflow 调用：把 GitHub Release 信息转成更新源使用的 updates/latest.json */

const fs = require('fs');

const releaseFile = process.argv[2];
const outFile = process.argv[3];
if (!releaseFile || !outFile) {
  console.error('用法: node gen-latest.js <release.json> <latest.json>');
  process.exit(1);
}

const release = JSON.parse(fs.readFileSync(releaseFile, 'utf8'));
const tag = String(release.tag_name || release.version || '').trim();
const version = tag.replace(/^v/i, '');
if (!/^\d+\.\d+\.\d+$/.test(version)) {
  console.error('发布标签格式无效: ' + tag);
  process.exit(1);
}

const repo = process.env.REPO || 'zk26/iKeDeploy';
const giteeRepo = process.env.GITEE_REPO || 'ikee002/iKeDeploy';

const assets = Array.isArray(release.assets) ? release.assets : [];
const installer = assets.find(item => item && /^ikedeploy.*\.exe$/i.test(item.name) && !/\.sha256$/i.test(item.name));
if (!installer) {
  console.error('未找到安装包资产');
  process.exit(1);
}

const sha256 = String(installer.digest || '').replace(/^sha256:/i, '').toLowerCase();
if (!/^[a-f0-9]{64}$/.test(sha256)) {
  console.error('安装包缺少 sha256 摘要');
  process.exit(1);
}

const tagPath = encodeURIComponent(tag) + '/';
const ghBase = 'https://github.com/' + repo + '/releases/download/' + tagPath;
const giteeBase = 'https://gitee.com/' + giteeRepo + '/releases/download/' + tagPath;
const urls = name => [ghBase + encodeURIComponent(name), giteeBase + encodeURIComponent(name)];

const sidecar = assets.find(item => item && item.name === installer.name + '.sha256');

const output = {
  version,
  tag_name: tag,
  published_at: release.published_at || new Date().toISOString(),
  notes: String(release.body || '').slice(0, 3000),
  assets: [{
    name: installer.name,
    size: installer.size,
    sha256,
    urls: urls(installer.name)
  }].concat(sidecar ? [{ name: sidecar.name, urls: urls(sidecar.name) }] : [])
};

fs.writeFileSync(outFile, JSON.stringify(output, null, 2) + '\n', 'utf8');
console.log('已写入 ' + outFile + '（v' + version + '）');
