# iKeDeploy Agent 首次部署脚本（Windows 内执行，Phase 6 完善 Agent 本体）
# 服务端地址来自部署时写入的 C:\Windows\ikedeploy-agent.json（无硬编码）

$ErrorActionPreference = "Continue"
$ConfigPath = "C:\Windows\ikedeploy-agent.json"
$LogFile = "C:\Windows\ikedeploy-agent-install.log"

function Write-AgentLog([string]$Message) {
    $line = "{0} | {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Message
    Add-Content -Path $LogFile -Value $line -Encoding UTF8
}

if (-not (Test-Path $ConfigPath)) {
    Write-AgentLog "[致命] 缺少 ikedeploy-agent.json，无法定位服务端"
    exit 1
}
$Config = Get-Content $ConfigPath -Raw | ConvertFrom-Json
$BaseUrl = "http://$($Config.server_ip):$($Config.server_port)"
Write-AgentLog "Agent 部署开始，服务端：$BaseUrl"

# Phase 6 提供完整 PxeAgent.ps1 与硬件采集脚本；当前先注册计划任务骨架
$TaskName = "iKeDeployAgent"
$TaskExists = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($TaskExists) {
    Write-AgentLog "计划任务已存在，跳过注册"
    exit 0
}

$agentDir = "C:\Program Files\iKeDeploy\agent"
New-Item -ItemType Directory -Path $agentDir -Force | Out-Null

# 从服务端拉取 Agent 本体（Phase 6 后可用；当前失败不阻塞首次登录）
try {
    Invoke-WebRequest -Uri "$BaseUrl/api/v1/agent/bundle" -OutFile "$agentDir\agent.zip" `
        -UseBasicParsing -TimeoutSec 30
    Expand-Archive "$agentDir\agent.zip" $agentDir -Force
    Write-AgentLog "Agent 文件下载完成"
} catch {
    Write-AgentLog "[警告] Agent 下载失败（Phase 6 提供后自动生效）：$($_.Exception.Message)"
}

$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$agentDir\PxeAgent.ps1`"" `
    -WorkingDirectory $agentDir
$trigger = New-ScheduledTaskTrigger -AtStartup
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Settings $settings -User "SYSTEM" -RunLevel Highest -Force |
    Out-Null
Write-AgentLog "Agent 计划任务已注册（开机自启）"
