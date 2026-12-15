# boot.wim 离线驱动注入工具（规格书 §9.3）
# 用途：给 WinPE 的 boot.wim 注入网卡/存储驱动（PE 自身识别硬件必需）
# 用法（管理员）：
#   powershell -ExecutionPolicy Bypass -File scripts/inject_drivers_bootwim.ps1 `
#       -DriverPaths "D:\Drivers\NIC-Intel","D:\Drivers\NVMe"
# 结果：payload/http/boot/boot.wim 被更新（注入前自动备份 boot.wim.bak）

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string[]]$DriverPaths,
    [string]$BootWim = (Join-Path $PSScriptRoot "..\payload\http\boot\boot.wim"),
    [string]$WorkDir = "C:\iKeDeploy-BootWim"
)

$ErrorActionPreference = "Stop"

function Assert-LastExit([string]$Step) {
    if ($LASTEXITCODE -ne 0) { throw "$Step 失败，退出码 $LASTEXITCODE" }
}

if (-not (Test-Path $BootWim)) {
    throw "未找到 boot.wim：$BootWim，请先运行 build_winpe.ps1"
}
if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
        ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "挂载 WIM 需要管理员权限"
}

# 备份
$Backup = "$BootWim.bak"
if (-not (Test-Path $Backup)) {
    Copy-Item $BootWim $Backup
    Write-Host "已备份原 boot.wim → $Backup"
}

$MountDir = Join-Path $WorkDir "mount"
if (Test-Path $MountDir) {
    & dism.exe /Unmount-Wim /MountDir:"$MountDir" /Discard 2>$null
    Remove-Item $WorkDir -Recurse -Force
}
New-Item -ItemType Directory -Path $MountDir -Force | Out-Null

Write-Host "[1/3] 挂载 boot.wim（索引 2 = 完整 WinPE，驱动注入标准位置）"
& dism.exe /Mount-Wim /WimFile:"$BootWim" /Index:2 /MountDir:"$MountDir" | Out-Host
Assert-LastExit "挂载"

Write-Host "[2/3] 注入驱动"
foreach ($driverDir in $DriverPaths) {
    if (Test-Path $driverDir) {
        Write-Host "      → $driverDir"
        & dism.exe /Image:"$MountDir" /Add-Driver /Driver:"$driverDir" /Recurse | Out-Host
        Assert-LastExit "注入 $driverDir"
    } else {
        Write-Warning "驱动目录不存在，跳过：$driverDir"
    }
}

Write-Host "[3/3] 提交并卸载"
& dism.exe /Unmount-Wim /MountDir:"$MountDir" /Commit | Out-Host
Assert-LastExit "提交"
Remove-Item $WorkDir -Recurse -Force -ErrorAction SilentlyContinue

Write-Host ""
Write-Host "boot.wim 驱动注入完成。回滚方法："
Write-Host "  Copy-Item '$Backup' '$BootWim' -Force"
