# iKeDeploy WinPE 构建脚本（需要 Windows ADK + WinPE Add-on）
#
# 用法（管理员 PowerShell）：
#   powershell -ExecutionPolicy Bypass -File scripts/build_winpe.ps1 `
#       -ServerIP 192.168.50.10 -DriverPaths "D:\Drivers\NIC","D:\Drivers\Storage"
#
# 产物：payload/http/boot/{boot.wim, boot.sdi, BCD, bootmgr.exe}
# 注意：wimboot 不属于 ADK，请自行下载后放入 payload/http/boot/wimboot

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$ServerIP,
    [int]$ServerPort = 8080,
    [string]$Arch = "amd64",
    [string[]]$DriverPaths = @(),
    [string]$WorkDir = "C:\iKeDeploy-WinPE",
    [string]$PayloadDir = (Join-Path $PSScriptRoot "..\payload\http\boot")
)

$ErrorActionPreference = "Stop"

function Assert-LastExit([string]$Step) {
    if ($LASTEXITCODE -ne 0) { throw "$Step 失败，退出码 $LASTEXITCODE" }
}

# ---------- 1. 环境检查 ----------
$AdkRoot = Join-Path ${env:ProgramFiles(x86)} "Windows Kits\10\Assessment and Deployment Kit"
$WinPERoot = Join-Path $AdkRoot "Windows Preinstallation Environment"
$Copype = Join-Path $WinPERoot "copype.cmd"
$MakeMedia = Join-Path $WinPERoot "MakeWinPEMedia.cmd"
foreach ($tool in @($Copype, $MakeMedia)) {
    if (-not (Test-Path $tool)) {
        throw "未找到 $tool。请先安装 Windows ADK 与 WinPE Add-on。"
    }
}
if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
        ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "请以管理员身份运行（挂载 WIM 需要管理员权限）"
}
Write-Host "[1/6] ADK 环境检查通过：$WinPERoot"

# ---------- 2. copype 生成 WinPE 工作目录 ----------
if (Test-Path $WorkDir) {
    Write-Host "[2/6] 清理旧工作目录 $WorkDir"
    & dism.exe /Unmount-Wim /MountDir:"$WorkDir\mount" /Discard 2>$null
    Remove-Item $WorkDir -Recurse -Force
}
Write-Host "[2/6] copype $Arch → $WorkDir"
& cmd.exe /c "`"$Copype`" $Arch `"$WorkDir`"" | Out-Host
Assert-LastExit "copype"
$MountDir = Join-Path $WorkDir "mount"
$BootWim = Join-Path $WorkDir "media\sources\boot.wim"

# ---------- 3. 挂载 boot.wim 并注入驱动 ----------
Write-Host "[3/6] 挂载 boot.wim"
& dism.exe /Mount-Wim /WimFile:"$BootWim" /Index:1 /MountDir:"$MountDir" | Out-Host
Assert-LastExit "挂载 boot.wim"

foreach ($driverDir in $DriverPaths) {
    if (Test-Path $driverDir) {
        Write-Host "      注入驱动：$driverDir"
        & dism.exe /Image:"$MountDir" /Add-Driver /Driver:"$driverDir" /Recurse | Out-Host
        Assert-LastExit "注入驱动 $driverDir"
    } else {
        Write-Warning "驱动目录不存在，已跳过：$driverDir"
    }
}

# ---------- 4. 注入 iKeDeploy 启动脚本与服务端配置 ----------
Write-Host "[4/6] 注入启动脚本"
$TargetDir = Join-Path $MountDir "ikedeploy"
New-Item -ItemType Directory -Path $TargetDir -Force | Out-Null
Copy-Item (Join-Path $PSScriptRoot "..\winpe\*") $TargetDir -Recurse -Force
# 服务端配置在构建时生成，WinPE 运行脚本读取它连接服务端（无硬编码）
@{ server_ip = $ServerIP; server_port = $ServerPort } |
    ConvertTo-Json | Set-Content (Join-Path $TargetDir "server.json") -Encoding UTF8
# 覆盖 WinPE 默认 startnet.cmd
Copy-Item (Join-Path $TargetDir "startnet.cmd") `
    (Join-Path $MountDir "Windows\System32\startnet.cmd") -Force

# ---------- 5. 提交并卸载 ----------
Write-Host "[5/6] 提交修改并卸载 WIM"
& dism.exe /Unmount-Wim /MountDir:"$MountDir" /Commit | Out-Host
Assert-LastExit "卸载提交 boot.wim"

# ---------- 6. 提取引导文件到 payload ----------
Write-Host "[6/6] 提取引导文件到 $PayloadDir"
New-Item -ItemType Directory -Path $PayloadDir -Force | Out-Null
Copy-Item $BootWim (Join-Path $PayloadDir "boot.wim") -Force

$mediaBoot = Join-Path $WorkDir "media\Boot"
Copy-Item (Join-Path $mediaBoot "boot.sdi") (Join-Path $PayloadDir "boot.sdi") -Force
Copy-Item (Join-Path $mediaBoot "BCD") (Join-Path $PayloadDir "BCD") -Force
# bootmgr.exe 位于 media 根目录
Copy-Item (Join-Path $WorkDir "media\bootmgr.exe") (Join-Path $PayloadDir "bootmgr.exe") -Force

if (-not (Test-Path (Join-Path $PayloadDir "wimboot"))) {
    Write-Warning "缺少 wimboot！请从 iPXE 官方获取后放入 $PayloadDir\wimboot"
}

Write-Host ""
Write-Host "WinPE 构建完成。引导文件清单："
Get-ChildItem $PayloadDir | ForEach-Object { "  {0}  ({1:N0} 字节)" -f $_.Name, $_.Length }
Write-Host ""
Write-Host "后续步骤：PXE 页面开启服务（保持 DRY-RUN），学生机 PXE 启动验证引导链。"
