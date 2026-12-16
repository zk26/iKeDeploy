# iKeDeploy WinPE 部署入口（Phase 5：磁盘校验 → 分区 → 镜像下载 → DISM → BCDBoot）
# 安全原则：任何校验失败立即安全退出，绝不执行擦盘操作

$ErrorActionPreference = "Stop"
$LogFile = "X:\ikedeploy.log"

function Write-Log([string]$Message) {
    $line = "{0} | {1}" -f (Get-Date -Format "HH:mm:ss"), $Message
    Write-Host $line
    Add-Content -Path $LogFile -Value $line -Encoding UTF8
}

function Fatal([string]$Message) {
    Write-Log "[致命] $Message —— 安全退出（未执行擦盘）"
    exit 1
}

function Invoke-Reboot([string]$Message) {
    Write-Log $Message
    Start-Sleep -Seconds 30
    wpeutil reboot
}

# ---------- 1. 服务端连接与网络等待 ----------
$ConfigPath = Join-Path $PSScriptRoot "server.json"
if (-not (Test-Path $ConfigPath)) { Fatal "缺少 server.json，请重新构建 WinPE" }
$Config = Get-Content $ConfigPath -Raw | ConvertFrom-Json
$BaseUrl = "http://$($Config.server_ip):$($Config.server_port)"
Write-Log "服务端地址：$BaseUrl"

$Ready = $false
foreach ($attempt in 1..40) {
    try {
        $health = Invoke-RestMethod -Uri "$BaseUrl/api/v1/health" -TimeoutSec 3
        if ($health.status -eq "ok") { $Ready = $true; break }
    } catch { Write-Log "等待服务端（第 $attempt/40 次）..." }
    Start-Sleep -Seconds 3
}
if (-not $Ready) { Fatal "120 秒内无法连接服务端" }
Write-Log "服务端连接成功"

# ---------- 2. 获取装机任务 ----------
$Mac = (Get-NetAdapter | Where-Object { $_.Status -eq "Up" } |
    Select-Object -First 1).MacAddress
if (-not $Mac) { Fatal "未找到可用网卡" }
Write-Log "本机 MAC：$Mac"

$Task = Invoke-RestMethod -Uri "$BaseUrl/api/v1/deploy/task?mac=$Mac" -TimeoutSec 10
if (-not $Task.authorized) {
    Invoke-Reboot "无装机任务（$($Task.reason)），60 秒后重启回本地硬盘"
    return
}
Write-Log "已授权装机批次：$($Task.job.name)  镜像：$($Task.image.name) 索引 $($Task.image.index)"
if ($Task.driver_packs.Count -gt 0) {
    Write-Log "匹配驱动包 $($Task.driver_packs.Count) 个：$($Task.driver_packs.name -join ', ')"
}
$DriverErrors = @()

# DRY-RUN 保护的批次不部署
if ($Task.pxe_dry_run) { Fatal "PXE 处于 DRY-RUN 模式，仅用于测试，不执行部署" }

# ---------- 3. 磁盘采集与授权校验（破坏性操作前最后一道闸） ----------
$Disk = Get-Disk | Where-Object { $_.IsSystem -or ($_.Number -eq 0 -and $_.IsBoot) } |
    Select-Object -First 1
if (-not $Disk) { $Disk = Get-Disk | Sort-Object Number | Select-Object -First 1 }
if (-not $Disk) { Fatal "未找到目标磁盘" }
$IsUsb = $Disk.BusType -eq "USB"

# 固件类型
$Firmware = if ($env:firmware_type -match "UEFI" -or
    (bcdedit | Select-String "path.*efi")) { "uefi" } else { "bios" }
Write-Log "固件类型：$Firmware  目标磁盘：$($Disk.FriendlyName) ($([math]::Round($Disk.Size/1GB))GB)"

$CheckBody = @{
    mac = $Mac; index = $Disk.Number
    model = $Disk.FriendlyName; serial = $Disk.SerialNumber
    size_bytes = $Disk.Size; bus_type = $Disk.BusType
} | ConvertTo-Json
$Decision = Invoke-RestMethod -Method Post -Uri "$BaseUrl/api/v1/deploy/check-disk" `
    -ContentType "application/json" -Body $CheckBody -TimeoutSec 10
if (-not $Decision.ok) { Fatal "磁盘校验未通过：$($Decision.reason)" }
Write-Log "磁盘校验通过：$($Decision.reason)"

# ---------- 4. 分区（授权后执行） ----------
$DiskpartScript = Join-Path $env:TEMP "ikedeploy-diskpart.txt"
Invoke-WebRequest -Uri "$BaseUrl/api/v1/deploy/diskpart?firmware=$Firmware&disk=$($Disk.Number)" `
    -OutFile $DiskpartScript -UseBasicParsing -TimeoutSec 10
Write-Log "开始分区（UEFI=GPT / BIOS=MBR）..."
diskpart /s $DiskpartScript
if ($LASTEXITCODE -ne 0) { Fatal "diskpart 分区失败，退出码 $LASTEXITCODE" }
Write-Log "分区完成"

# ---------- 5. 下载镜像到独立缓存卷（T:，与目标系统卷分离） ----------
$CacheDir = "T:\cache"
New-Item -ItemType Directory -Path $CacheDir -Force | Out-Null
$WimName = Split-Path $Task.image.path -Leaf
$WimLocal = Join-Path $CacheDir $WimName
Write-Log "下载镜像到缓存卷：$WimName（支持断点续传）"
& powershell -NoProfile -ExecutionPolicy Bypass -File "$PSScriptRoot\download-image.ps1" `
    -Url "$BaseUrl/boot/$WimName" -OutFile $WimLocal
if ($LASTEXITCODE -ne 0) { Fatal "镜像下载失败" }

# SHA256 校验（预期值来自服务端任务，不信任与文件同源的校验文件）
$ActualHash = (Get-FileHash $WimLocal -Algorithm SHA256).Hash.ToLower()
if ($ActualHash -ne $Task.image.sha256.ToLower()) { Fatal "镜像 SHA256 校验失败" }
Write-Log "镜像 SHA256 校验通过"

# ---------- 6. DISM 应用镜像 ----------
Write-Log "DISM 部署中（约需几分钟）..."
& dism.exe /Apply-Image /ImageFile:$WimLocal /Index:$($Task.image.index) /ApplyDir:W:\
if ($LASTEXITCODE -ne 0) { Fatal "DISM Apply-Image 失败，退出码 $LASTEXITCODE" }
Write-Log "镜像应用完成"

# ---------- 7. unattend 与 Agent 预置 ----------
# 无人值守关闭时跳过 unattend.xml：OOBE（语言/账户）由用户手动完成；
# SetupComplete.cmd 是 Windows 原生钩子，无需 unattend 也会执行，Agent 照常预装
$SetupScripts = "W:\Windows\Setup\Scripts"
New-Item -ItemType Directory -Path $SetupScripts -Force | Out-Null
Invoke-WebRequest -Uri "$BaseUrl/api/v1/deploy/firstboot/setupcomplete" `
    -OutFile "$SetupScripts\SetupComplete.cmd" -UseBasicParsing -TimeoutSec 10
Invoke-WebRequest -Uri "$BaseUrl/api/v1/deploy/firstboot/install-agent" `
    -OutFile "$SetupScripts\Install-Agent.ps1" -UseBasicParsing -TimeoutSec 10
if ($Task.unattended -eq $false) {
    Write-Log "手动模式：跳过无人值守应答文件，系统装完后 OOBE 由用户手动完成"
} else {
    Invoke-WebRequest -Uri "$BaseUrl/api/v1/deploy/unattend?mac=$Mac" `
        -OutFile "W:\Windows\panther\unattend.xml" -UseBasicParsing -TimeoutSec 10
}
# 服务端地址写入系统盘，供 Agent 首启使用
@{ server_ip = $Config.server_ip; server_port = $Config.server_port; mac = $Mac } |
    ConvertTo-Json | Set-Content "W:\Windows\ikedeploy-agent.json" -Encoding UTF8
Write-Log "Agent 预置完成（无人值守：$([bool]($Task.unattended -ne $false))）"

# ---------- 7.5 驱动注入（§9.3）：任务匹配的驱动包 → 解压 → DISM 注入目标系统 ----------
$PackIndex = 0
foreach ($pack in $Task.driver_packs) {
    $PackIndex++
    $zipPath = "T:\cache\driver-$PackIndex-$($pack.pack_id).zip"
    $extractDir = "T:\cache\driver-$PackIndex"
    Write-Log "下载驱动包：$($pack.name)（来源：$($pack.reason)）"
    & powershell -NoProfile -ExecutionPolicy Bypass -File "$PSScriptRoot\download-image.ps1" `
        -Url "$BaseUrl$($pack.url)" -OutFile $zipPath
    if ($LASTEXITCODE -ne 0) {
        Write-Log "[警告] 驱动包 $($pack.name) 下载失败，跳过（部署继续）"
        continue
    }
    Expand-Archive -Path $zipPath -DestinationPath $extractDir -Force
    Write-Log "DISM 注入驱动：$($pack.name)"
    & dism.exe /Image:W:\ /Add-Driver /Driver:$extractDir /Recurse
    if ($LASTEXITCODE -ne 0) {
        # 关键设备（网卡/存储）注入失败会导致系统装完无法使用，记录但不中断整批
        Write-Log "[警告] 驱动包 $($pack.name) 注入返回 $LASTEXITCODE，已记录"
        $DriverErrors += $pack.name
    }
}
if ($DriverErrors.Count -gt 0) {
    Write-Log "[警告] 以下驱动包注入异常：$($DriverErrors -join ', ')"
}

# ---------- 8. BCDBoot 引导配置 ----------
$BcdArgs = if ($Firmware -eq "uefi") {
    @("W:\Windows", "/s", "S:", "/f", "UEFI")
} else {
    @("W:\Windows", "/s", "S:")
}
& bcdboot.exe @BcdArgs
if ($LASTEXITCODE -ne 0) { Fatal "BCDBoot 失败，退出码 $LASTEXITCODE" }

Write-Log "部署完成，正在更新服务端状态并重启..."
$ReportStatus = if ($DriverErrors.Count -gt 0) { "succeeded_with_warnings" } else { "succeeded" }
try {
    $ReportBody = @{ job_id = $Task.job.id; status = $ReportStatus;
        error_message = if ($DriverErrors.Count -gt 0) {
            "驱动注入警告: $($DriverErrors -join ', ')" } else { "" } } | ConvertTo-Json
    Invoke-RestMethod -Method Post -Uri "$BaseUrl/api/v1/deploy/report" `
        -ContentType "application/json" -Body $ReportBody -TimeoutSec 10 | Out-Null
} catch { Write-Log "[警告] 状态上报失败（不影响部署结果）" }
Invoke-Reboot "10 秒后重启进入 Windows 首次配置（OOBE）..."
