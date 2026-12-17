<div align="center">

<img src="docs/logo.png" width="120" alt="iKeDeploy logo"/>

# iKeDeploy｜ikee装机中心

**一键部署 · 智能运维 · 高效管理**

面向学校机房与批量计算机维护场景的 Windows 网络装机平台。
教师机运行 iKeDeploy 控制端，学生机通过 PXE 网络启动，
实现 Windows 10/11 批量无人值守装机、硬件识别与智能驱动匹配。

![Version](https://img.shields.io/badge/version-1.0.4-2563eb)
![License](https://img.shields.io/badge/license-GPL--2.0-green)
![Platform](https://img.shields.io/badge/platform-Windows-lightgrey)
![Python](https://img.shields.io/badge/Python-3.11+-3776ab)
![Electron](https://img.shields.io/badge/Electron-33-47848f)

[项目主页](https://ikee002.top) · [GitHub](https://github.com/zk26/iKeDeploy) · [Gitee 镜像](https://gitee.com/ikee002/iKeDeploy) · [问题反馈](https://github.com/zk26/iKeDeploy/issues)

---

</div>

## ✨ 核心能力

- **一键开启 PXE 服务** —— ProxyDHCP + TFTP + HTTP 引导分发，学生机开机即自动登记进设备管理
- **镜像管理** —— ISO/WIM/ESD 导入、DISM 索引识别、SHA256 校验
- **快速装机** —— 勾选设备 → 选镜像 → 确定选项（无人值守开关 / 主机名前缀 / 管理员密码）→ 批量部署
- **驱动中心** —— INF 硬件 ID 解析、主板映射、精确匹配，装机自动注入 / 装完后批量打驱动
- **无人值守** —— 磁盘安全策略、每机独立凭据、固定 IP 下发、Agent 预置与回执
- **全程可观测** —— PXE 实时日志、任务中心、审计日志、按钮级进度反馈

## 🏗️ 架构

| 层 | 技术 |
|---|---|
| 桌面壳 | Electron（窗口 / 托盘 / 单实例） |
| 服务端内核 | Python 3.11+ / FastAPI / SQLite(WAL) / Jinja2 |
| Web 控制台 | 原生 JS，中文界面 |
| 打包 | PyInstaller（服务端 exe）+ electron-builder NSIS（许可协议 / 位置选择 / 快捷方式勾选向导） |
| 自动更新 | Gitee / GitHub / 镜像多源测速，SHA-256 校验，Gitee 保底 |

## 🚀 快速开始

### 开发运行

```powershell
pip install -r requirements.txt
python main.py          # 服务端 http://127.0.0.1:8080
npm install
npm start               # Electron 壳（开发模式自动拉起 Python 服务端）
```

### 测试

```powershell
python -m pytest tests -q
```

### 打包安装程序

```powershell
npm run build:server    # PyInstaller 构建服务端内核 → dist/server
npm run build           # electron-builder 构建 NSIS 安装包 → dist_electron
```

## 🔄 更新发布流程

1. 推送 `v*` 标签触发 GitHub Actions：测试 → 构建服务端内核 → 构建 NSIS 安装包 → 创建 Release（附 .sha256 校验文件）。
2. Release 发布后自动生成 `updates/latest.json` 提交回仓库。
3. `sync-release-to-gitee` workflow 自动把 Release 同步到 Gitee（需配置 `GITEE_TOKEN` secret）。
4. 客户端自动更新源顺序：Gitee → GitHub API → jsDelivr → 国内镜像 A/B；下载前并发测速选最快节点；SHA-256 校验兜底。

## 📌 阶段进度

见 [PROJECT_STATUS.md](PROJECT_STATUS.md)。Phase 1–10 已全部完成：

项目地基 → 网络服务（ProxyDHCP/TFTP）→ iPXE + WinPE → 镜像管理 → 无人值守部署
→ Agent 与设备台账 → 驱动中心 → 部署编排 → 驱动修复 → 统一管理

## 📄 许可证

本项目基于 [GPL-2.0](LICENSE) 开源发布，再分发请保留原作者署名。
版权所有 © 小可（zk26） · iKeDeploy 开发团队

---

<div align="center">

### 关于作者

**小可（GitHub: [zk26](https://github.com/zk26)）**

<br/>

### 赞赏支持

<img src="docs/sponsor_qr.png" width="260" alt="赞赏码"/>

*“请作者喝奶茶！”*

如果 iKeDeploy 帮你省下了装机的时间，欢迎扫码请作者喝杯奶茶。
**赞赏完全自愿，软件全部功能免费开放，与赞赏与否无关。**

</div>
