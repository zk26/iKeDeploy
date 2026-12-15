# iKeDeploy｜ikee装机中心

> 一键部署 · 智能运维 · 高效管理

面向学校机房与批量计算机维护场景的 Windows 网络装机平台。
教师机运行 iKeDeploy 控制端，学生机通过 PXE 网络启动，实现 Windows 10/11 批量无人值守装机、硬件识别与智能驱动匹配。

## 架构

| 层 | 技术 |
|---|---|
| 桌面壳 | Electron（窗口 / 托盘 / 单实例） |
| 服务端内核 | Python 3.11+ / FastAPI / SQLite(WAL) / Jinja2 |
| Web 控制台 | 原生 JS，中文界面，9 个管理页面 |
| 打包 | PyInstaller（服务端 exe）+ electron-builder NSIS（标准安装/卸载程序） |
| 自动更新 | 软件内更新：Gitee / GitHub / 镜像多源，测速选最快节点，SHA-256 校验，Gitee 保底 |

## 开发运行

```powershell
pip install -r requirements.txt
python main.py          # 服务端 http://127.0.0.1:8080
npm install
npm start               # Electron 壳（开发模式自动拉起 Python 服务端）
```

## 测试

```powershell
python -m pytest tests -q
```

## 打包安装程序

```powershell
npm run build:server    # PyInstaller 构建服务端内核 → dist/server
npm run build           # electron-builder 构建 NSIS 安装包 → dist_electron
```

## 更新发布流程

1. 推送 `v*` 标签触发 GitHub Actions：测试 → 构建服务端内核 → 构建 NSIS 安装包 → 创建 Release（附 .sha256 校验文件）。
2. Release 发布后自动生成 `updates/latest.json` 提交回仓库。
3. `sync-release-to-gitee` workflow 自动把 Release 同步到 Gitee（需配置 `GITEE_TOKEN` secret）。
4. 客户端自动更新源顺序：Gitee → GitHub API → jsDelivr → 国内镜像 A/B；下载前并发测速选最快节点；SHA-256 校验兜底。

## 阶段进度

见 [PROJECT_STATUS.md](PROJECT_STATUS.md)。已完成：
- Phase 1：项目地基 + 软件框架（安装程序 / 卸载 / 自动更新）
- Phase 2：网络服务（ProxyDHCP / TFTP / 动态引导菜单 / DRY-RUN / PXE 控制台）
- Phase 3：iPXE + WinPE（引导文件 HTTP 服务、WinPE 构建与启动脚本、环境检查）
- Phase 4：镜像管理（ISO/WIM/ESD 导入、DISM 索引识别、SHA256 校验、镜像页面）
- Phase 5：无人值守部署（磁盘安全策略、autounattend.xml、GPT/MBR 分区、DISM 部署链、BCDBoot、Agent 预置钩子）
- Phase 6：Agent 与设备台账（注册/心跳/任务分发回执、硬件与 hwid 采集、一次性令牌认证、临时账户禁用、台账页面）
- Phase 7：驱动中心（zip/7z/目录导入、INF 硬件 ID 解析、主板映射、精确 hwid 优先匹配推荐）
- Phase 8：部署编排（装机批次状态机、驱动包随任务下发、WinPE 端 DISM 注入目标系统、进度回执自动完结、批量装机页面）
- Phase 9：驱动修复（异常设备定位、修复计划覆盖度分析、任务下发幂等、Agent pnputil 安装、阶段自动复位）
- Phase 10：统一管理（概览/任务/日志/设置专页、审计查询、DRY-RUN 运行时开关、PyInstaller 打包联调）
