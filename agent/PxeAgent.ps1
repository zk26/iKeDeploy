# iKeDeploy PxeAgent 主程序（规格书 §3.2 / §8）
# 循环：加载身份 → 注册/恢复令牌 → 心跳+任务轮询 → 执行 → 回执
# 运行环境：PowerShell 5.1+，SYSTEM 权限（计划任务开机自启）

$ErrorActionPreference = "Continue"
$AgentDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$StateFile = Join-Path $env:ProgramData "iKeDeploy\agent-state.json"
$LogFile = Join-Path $env:ProgramData "iKeDeploy\agent.log"
$ConfigPath = "C:\Windows\ikedeploy-agent.json"
$AgentVersion = "0.1.0"

function Write-AgentLog([string]$Message) {
    $line = "{0} | {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Message
    Write-Host $line
    Add-Content -Path $LogFile -Value $line -Encoding UTF8
}

# ---------- 身份与服务端配置 ----------
$Config = $null
if (Test-Path $ConfigPath) {
    $Config = Get-Content $ConfigPath -Raw | ConvertFrom-Json
} elseif (Test-Path (Join-Path $AgentDir "server.json")) {
    $Config = Get-Content (Join-Path $AgentDir "server.json") -Raw | ConvertFrom-Json
} else {
    Write-AgentLog "[致命] 未找到服务端配置（ikedeploy-agent.json），Agent 退出"
    exit 1
}
$BaseUrl = "http://$($Config.server_ip):$($Config.server_port)"

$SmbiosUuid = (Get-CimInstance Win32_ComputerSystemProduct).UUID
$Mac = (Get-NetAdapter | Where-Object { $_.Status -eq "Up" } |
    Select-Object -First 1).MacAddress
$Hostname = $env:COMPUTERNAME

# ---------- 注册（幂等）：有状态文件则直接复用令牌 ----------
New-Item -ItemType Directory -Path (Split-Path $StateFile) -Force | Out-Null
$State = $null
if (Test-Path $StateFile) {
    try { $State = Get-Content $StateFile -Raw | ConvertFrom-Json } catch { $State = $null }
}

function Invoke-AgentApi([string]$Method, [string]$Path, $Body) {
    $headers = @{}
    if ($State -and $State.token) { $headers["X-Agent-Token"] = $State.token }
    $json = if ($Body) { $Body | ConvertTo-Json -Depth 6 } else { $null }
    return Invoke-RestMethod -Method $Method -Uri "$BaseUrl/api/v1/agents$Path" `
        -Headers $headers -ContentType "application/json" -Body $json -TimeoutSec 15
}

$FirstRegistration = $false
if (-not $State -or -not $State.token) {
    $inventory = & powershell -NoProfile -ExecutionPolicy Bypass `
        -File (Join-Path $AgentDir "Collect-Inventory.ps1")
    try {
        $result = Invoke-AgentApi "POST" "/register" @{
            smbios_uuid = $SmbiosUuid; mac = $Mac; hostname = $Hostname
            agent_version = $AgentVersion; inventory = $inventory
        }
        @{ machine_id = $result.machine_id; token = $result.token } |
            ConvertTo-Json | Set-Content $StateFile -Encoding UTF8
        $State = Get-Content $StateFile -Raw | ConvertFrom-Json
        $FirstRegistration = $true
        Write-AgentLog "注册成功：machine_id=$($result.machine_id)"
    } catch {
        Write-AgentLog "[错误] 注册失败：$($_.Exception.Message)，120 秒后重试"
        Start-Sleep -Seconds 120
        exit 1
    }
}

# ---------- 首次注册后的安全动作：禁用部署临时账户（§7.6） ----------
if ($FirstRegistration) {
    try {
        $tempAccount = Get-LocalUser -Name "deploy" -ErrorAction SilentlyContinue
        if ($tempAccount -and $tempAccount.Enabled) {
            Disable-LocalUser -Name "deploy"
            Write-AgentLog "部署临时账户 deploy 已禁用（临时凭据轮换完成）"
        }
    } catch {
        Write-AgentLog "[警告] 临时账户处理失败：$($_.Exception.Message)"
    }
}

# ---------- 任务执行器（Phase 9 扩展驱动类任务） ----------
function Invoke-AgentTask([hashtable]$Task) {
    $taskId = $Task.id
    $kind = $Task.kind
    Write-AgentLog "开始执行任务 #$taskId ($kind)"
    try {
        switch ($kind) {
            "collect_inventory" {
                $inventory = & powershell -NoProfile -ExecutionPolicy Bypass `
                    -File (Join-Path $AgentDir "Collect-Inventory.ps1")
                Invoke-AgentApi "POST" "/$($State.machine_id)/inventory" @{ inventory = $inventory } | Out-Null
                Invoke-AgentApi "POST" "/$($State.machine_id)/tasks/$taskId/report" @{
                    status = "succeeded"; result = @{ items = $inventory.Count } } | Out-Null
            }
            "install_drivers" {
                # 驱动修复（§9.6）：payload 仅含服务端登记的 pack_id 与分发相对 URL
                $payload = if ($Task.payload) { $Task.payload | ConvertFrom-Json } else { $null }
                if (-not $payload -or @($payload.packs).Count -eq 0) {
                    throw "install_drivers 任务缺少驱动包清单"
                }
                $driverRoot = Join-Path $env:ProgramData "iKeDeploy\drivers"
                New-Item -ItemType Directory -Path $driverRoot -Force | Out-Null
                $installed = @()
                $failedPacks = @()
                foreach ($pack in $payload.packs) {
                    Write-AgentLog "下载驱动包：$($pack.name)"
                    $zipPath = Join-Path $driverRoot "$($pack.pack_id).zip"
                    $extractDir = Join-Path $driverRoot $pack.pack_id
                    & powershell -NoProfile -ExecutionPolicy Bypass `
                        -File (Join-Path $AgentDir "download-image.ps1") `
                        -Url "$BaseUrl$($pack.url)" -OutFile $zipPath
                    if ($LASTEXITCODE -ne 0) {
                        $failedPacks += @{ pack_id = $pack.pack_id; stage = "download"; code = $LASTEXITCODE }
                        continue
                    }
                    if (Test-Path $extractDir) { Remove-Item $extractDir -Recurse -Force }
                    Expand-Archive -Path $zipPath -DestinationPath $extractDir -Force
                    if (-not (Get-ChildItem $extractDir -Recurse -Filter *.inf -ErrorAction SilentlyContinue)) {
                        $failedPacks += @{ pack_id = $pack.pack_id; stage = "extract"; code = -1 }
                        continue
                    }
                    Write-AgentLog "安装驱动：$($pack.name)（pnputil）"
                    $pnpOutput = & pnputil.exe /add-driver "$extractDir\*.inf" /subdirs /install 2>&1 | Out-String
                    # 0 = 成功；3010 = 成功但需重启
                    if ($LASTEXITCODE -eq 0 -or $LASTEXITCODE -eq 3010) {
                        $installed += @{ pack_id = $pack.pack_id; name = $pack.name;
                                         code = $LASTEXITCODE }
                    } else {
                        $failedPacks += @{ pack_id = $pack.pack_id; stage = "install";
                                           code = $LASTEXITCODE; output = $pnpOutput.Substring(0, [Math]::Min(400, $pnpOutput.Length)) }
                    }
                }
                # 触发设备重新检测，再采集一次以判定异常设备是否清零
                & pnputil.exe /scan-devices 2>&1 | Out-Null
                Start-Sleep -Seconds 5
                $inventory = & powershell -NoProfile -ExecutionPolicy Bypass `
                    -File (Join-Path $AgentDir "Collect-Inventory.ps1")
                Invoke-AgentApi "POST" "/$($State.machine_id)/inventory" @{ inventory = $inventory } | Out-Null
                $remaining = @($inventory.problem_devices).Count
                $status = if ($failedPacks.Count -gt 0) { "failed" } else { "succeeded" }
                $message = if ($failedPacks.Count -gt 0) {
                    "驱动安装失败 $($failedPacks.Count) 个包" } else { "" }
                Invoke-AgentApi "POST" "/$($State.machine_id)/tasks/$taskId/report" @{
                    status = $status
                    result = @{ installed = $installed; failed_packs = $failedPacks;
                                remaining_problem_devices = $remaining }
                    error_message = $message } | Out-Null
                Write-AgentLog "驱动修复完成：安装 $($installed.Count) 个包，剩余异常设备 $remaining"
            }
            default {
                # 未知任务类型：上报失败并保留原状，不静默吞掉
                Invoke-AgentApi "POST" "/$($State.machine_id)/tasks/$taskId/report" @{
                    status = "failed"; error_message = "未知任务类型: $kind" } | Out-Null
            }
        }
        Write-AgentLog "任务 #$taskId 完成"
    } catch {
        Write-AgentLog "[错误] 任务 #$taskId 失败：$($_.Exception.Message)"
        try {
            Invoke-AgentApi "POST" "/$($State.machine_id)/tasks/$taskId/report" @{
                status = "failed"; error_message = $_.Exception.Message } | Out-Null
        } catch { Write-AgentLog "[错误] 回执失败：$($_.Exception.Message)" }
    }
}

# ---------- 主循环：心跳 + 任务轮询 ----------
Write-AgentLog "Agent 启动：v$AgentVersion 服务端 $BaseUrl"
while ($true) {
    try {
        $hb = Invoke-AgentApi "POST" "/$($State.machine_id)/heartbeat" @{
            stage = "online"; agent_version = $AgentVersion }
        if ($hb.pending_tasks -gt 0) {
            $tasks = Invoke-AgentApi "GET" "/$($State.machine_id)/tasks" $null
            foreach ($task in $tasks) {
                Invoke-AgentTask @{ id = $task.id; kind = $task.kind; payload = $task.payload }
            }
        }
    } catch {
        Write-AgentLog "[警告] 心跳/轮询失败（断网恢复中）：$($_.Exception.Message)"
    }
    Start-Sleep -Seconds 10
}
