# PROJECT_STATUS

## 当前版本
v0.1.0

## 当前阶段
Phase 10 完成（统一管理与收尾：概览/任务/日志/设置四页真实数据 + 打包联调）。全部规格书阶段已完成

## 已完成
- [x] 项目结构（server 分层 / agent / winpe / scripts / tests 目录骨架）
- [x] 配置管理（server/config.py，环境变量覆盖，路径校验）
- [x] SQLite（WAL 模式，规格书 §5 全部 10 张表，线程安全封装）
- [x] FastAPI + Jinja2（健康检查 / 系统状态 API + Web 控制台 9 页面导航）
- [x] 日志模块（滚动文件 + 控制台，UTF-8）
- [x] Electron 桌面壳（启动 Python 内核、健康等待、单实例、窗口）
- [x] NSIS 标准安装/卸载程序（卸载可选删除本地数据）
- [x] 自动更新（多源测速 + SHA256 校验 + 软件内静默安装）
- [x] 发布流水线（GitHub Actions → Release → latest.json → Gitee 同步）
- [x] ProxyDHCP（不分配 IP、Option 60/93、DRY-RUN、iPXE 循环防护）
- [x] TFTP（RRQ/DATA/ACK/ERROR/OACK、blksize + tsize 协商、独立端口并发、超时重传、白名单）
- [x] 动态引导菜单（批次白名单 → WinPE 链，否则本地硬盘）
- [x] PXE 管理 API 与控制台页面（启停、DRY-RUN、架构映射、实时日志、引导文件清单）
- [x] 引导文件 HTTP 服务（server/api/boot.py：白名单下载、单区间 Range 断点续传、SHA256 清单）
- [x] WinPE 运行脚本（winpe/：startnet.cmd → setup.cmd → deploy.ps1；server.json 构建时注入，无硬编码 IP；网络失败安全退出）
- [x] WinPE 构建脚本（scripts/build_winpe.ps1：copype → DISM 挂载 → 驱动注入 → 脚本注入 → 提交 → 提取 boot.wim/boot.sdi/BCD/bootmgr.exe）
- [x] 环境检查脚本（scripts/check_environment.ps1：16 项自动化检查）
- [x] 镜像管理（server/deploy/image_manager.py：ISO 自动挂载、DISM /Get-WimInfo 索引解析、后台线程导入、SHA256 校验、安全删除）
- [x] 镜像 API 与页面（导入 / 列表 / 校验 / 删除，导入状态 3 秒轮询）
- [x] import_iso.ps1 独立导入工具
- [x] 磁盘安全策略（server/deploy/disk_policy.py：USB 恒拒、指纹校验、授权缺省拒绝、容量阈值、GPT/MBR 分区脚本含独立缓存卷）
- [x] 无人应答文件（server/deploy/unattend.py：specialize+oobeSystem、每机独立临时凭据、WillWipeDisk 恒 false、中文主机名清洗、Agent 预置钩子）
- [x] 部署任务 API（/deploy/task、/check-disk、/diskpart、/unattend、/firstboot/*）
- [x] WinPE 完整部署流程（winpe/deploy.ps1：任务→磁盘校验→分区→断点续传下载→SHA256→DISM→unattend→BCDBoot→上报重启）
- [x] Agent 预置钩子（SetupComplete.cmd / Install-Agent.ps1，FirstLogonCommands 调用）
- [x] Agent 本体（agent/PxeAgent.ps1：注册/状态文件/心跳/任务轮询/回执/临时账户禁用；Collect-Inventory.ps1 硬件与 hwid 采集）
- [x] Agent API（server/api/agents.py：一次性令牌（哈希存储+吊销）、任务原子分发防重复、幂等回执、Agent 分发 bundle）
- [x] 机器台账（server/api/machines.py + machines.html：筛选/详情/删除/重新采集下发）
- [x] 驱动中心（server/deploy/driver_manager.py：zip/7z/目录导入、INF 安装行解析提取硬件 ID（PCI\VEN/USB\VID/ACPI\/*PNP）、pack_hwids 登记、SHA256、安全删除）
- [x] 主板映射与匹配（§9.5 规则：精确 hwid 优先级 10 > 主板映射 approved；设备推荐一键固化为映射）
- [x] 驱动中心页面（驱动包列表/hwid 查看/映射管理）
- [x] driver_packs 表迁移机制（Database._migrate_columns，旧库幂等 ALTER）
- [x] 装机批次（server/deploy/job_manager.py：draft→running⇄paused→stopped/finished 状态机、创建即登记白名单、启动显式破坏性授权、恢复保留授权、全部回执后自动完结）
- [x] 批次 API 与页面（jobs.html：创建/勾选目标/启动/暂停/恢复/停止/进度徽章）
- [x] 部署任务扩展（task 携带匹配驱动包 URL + /deploy/report 回执流转 job_machines 与机器 stage）
- [x] WinPE 驱动注入（deploy.ps1：下载匹配驱动包 zip → 解压 → DISM /Image:W:\ /Add-Driver /Recurse 注入目标系统，失败不中断整批并上报警告）
- [x] 驱动包 bundle 分发（/api/v1/drivers/{id}/bundle zip 流式）
- [x] boot.wim 离线驱动注入工具（scripts/inject_drivers_bootwim.ps1：备份→挂载索引2→注入→提交）
- [x] 驱动修复编排（server/deploy/driver_repair.py：修复计划含覆盖度分析 covered/uncovered hwids、payload 只允许服务端 pack 反查 URL、同机排队任务幂等复用、批量下发只处理可修复设备）
- [x] Agent install_drivers 任务（PxeAgent.ps1 主循环透传 payload、pnputil /add-driver /install（3010 视为成功需重启）、scan-devices + 重采集、逐包成功/失败回执）
- [x] 回执阶段同步（install_drivers 回执 → machines.stage 复位 online/driver_problem）
- [x] 台账页驱动修复入口（单台修复计划确认弹窗 / 批量修复按钮 / 详情页最近任务列表）
- [x] db.insert() 方法（返回 lastrowid；修复 execute 返回 rowcount 被误当自增 ID 的缺陷）
- [x] 统一管理（server/api/admin.py：/overview 真实统计、/tasks 列表筛选+重试、/audit 审计查询、/settings 状态+DRY-RUN 运行时开关）
- [x] 任务中心 / 日志中心 / 系统设置三个专页（audit_logs 补 category 列 + 旧库迁移）
- [x] PyInstaller 打包联调（dist/server/ikedeploy-server.exe 实测：health ok、9 个页面全 200、概览/设置/任务/审计 API 正常）
- [x] 单元测试 117 项

## 正在开发
安装反馈修复轮 v0.1.0（用户实装反馈四项）：
- [x] 侧边栏黑色 → 亮色（app.css：白底 + 右分隔线，hover 用 accent-soft）
- [x] 镜像/驱动导入页"浏览…"按钮（Electron IPC ikedeploy:pick-path / open-path + 全局 browseFor helper）
- [x] 引导文件缺失 → PXE 页在线下载按钮（/api/v1/boot/catalog + /boot/download/{name}，
      iPXE v2.0.0 ipxeboot.tar.gz + wimboot v2.9.0，GitHub 直连 → ghfast.top / gh-proxy.com 代理兜底；
      ADK 产物（bootmgr/BCD/boot.wim 等）提示运行 build_winpe.ps1；bootstrap.ipxe 内置生成标为就绪）
- [x] 存储目录可修改（设置页编辑数据目录 / payload 目录 → POST /api/v1/settings/dirs 写
      data-config.json → Electron 与 server 启动时读取覆盖（IKEDEPLOY_DATA_DIR / IKEDEPLOY_PAYLOAD_DIR），
      重启生效；支持恢复默认、打开数据目录）
- 附带修复：main.js pick-path filters 应作独立 dialog 选项（原误塞 properties 数组）
- 附带修复：boot.py 重复 BOOT_FILES 定义清理；Electron 等待内核超时 30s→90s（覆盖 PyInstaller 冷启动）

## 待开发
- 无（规格书全部阶段完成）。剩余为真机验证与 logo 替换
- Phase 5：Windows 无人值守部署
- Phase 6：Agent 与设备台账
- Phase 7-9：驱动仓库 / 智能匹配 / 分发修复
- Phase 10：批量装机调度
- Phase 11：稳定性与性能
- Phase 12：产品化与交付

## 已知问题
- electron-builder 打包需先运行 scripts/build_server.ps1 生成 dist/server（CI 中已按顺序执行）
- 版本号需同步维护：server/config.py VERSION 与 package.json version
- Electron 33 开发模式下 app.isPackaged 可能为 true，已改用「resources/server 内核 exe 是否存在」判断运行模式（勿改回）
- uvicorn 启动必须传 app 对象而非模块字符串，否则 PyInstaller 打包后无法导入 server.main（勿改回）
- PowerShell 脚本必须带 UTF-8 BOM（PS 5 按 GBK 误读无 BOM 文件导致中文解析失败）
- unattend.xml 的 Windows 凭据为每机临时密码，Agent 已实现首登后禁用 deploy 账户（PxeAgent.ps1 FirstRegistration 分支）
- 真机部署链（PXE→WinPE→DISM→BCDBoot→OOBE→Agent）未实测，需要 ADK、iPXE、wimboot、官方 ISO 与学生机
- 测试统一使用 tests/conftest.py 设定的临时数据目录，勿在测试文件内再设置 IKEDEPLOY_DATA_DIR
- 图标待用户提供 logo 后替换（当前为 Electron 默认图标 + 内置字符占位 logo）
- WinPE 构建与 PXE 引导链未做真机验证（需要 ADK、iPXE 二进制与测试学生机）

## 品牌资源
- logo 源文件：assets/logo.png（用户提供，1254×1254 RGBA 无背景）
- build/icon.ico：应用/安装器图标（electron-builder 默认取 build/icon.ico）
- server/static/img/logo.png（侧边栏 40×40 显示）、favicon.png（页面标签）、assets/icon.png（开发模式窗口图标）

## 最近测试
pytest tests：120 passed（引导 catalog/下载端点校验 2 项 + 目录覆盖 API 1 项 + Phase 10 管理 1 项新增）
打包联调：PyInstaller onedir 构建 → ikedeploy-server.exe（约 20 秒冷启动后 health ok，
9 个页面全 200，概览/设置/任务/审计 API 正常）
注意：Electron 等待内核就绪的超时需覆盖 PyInstaller 冷启动时长（开发模式秒级，打包版约 20 秒）
附带修复：driver_packs 表新增 inf_count/hwid_count 列（Schema + 旧库幂等迁移）；
INF 解析纠正为模型行 %Desc% = Install, HWID 格式（hwid 自第二段起，此前漏掉每行首个）
附带修复（重要）：tests/conftest.py 统一在导入前固定 IKEDEPLOY_DATA_DIR——
此前 server/config.py 导入时冻结 DATA_DIR，若测试模块先导入 server 模块再设环境变量，
会导致 DATABASE_PATH 指向工作区 dev 数据库，测试互相污染且可能误写 data/pxe.db。
新增测试时不要再在测试文件里设置该环境变量。
端到端实测（Phase 2）：
- /api/v1/pxe/toggle 开启 → ProxyDHCP(udp/67) + TFTP(udp/69) 均真实绑定成功
- DRY-RUN 切换即时生效并写审计日志
- 未知设备 boot/script → sanboot 本地硬盘；白名单设备 → wimboot 部署链（单测覆盖）
- TFTP loopback 实测 3000 字节文件 6 块完整传输逐字节一致；blksize=1024 OACK 协商通过
