# iKeDeploy 运行环境检查（规格书 §16 准备清单的自动化版本）
# 用法：powershell -ExecutionPolicy Bypass -File scripts/check_environment.ps1

$ErrorActionPreference = "Continue"
$results = @()

function Add-Check([string]$Name, [bool]$Ok, [string]$Detail) {
    $script:results += [pscustomobject]@{
        检查项 = $Name
        结果 = if ($Ok) { "通过" } else { "缺失" }
        说明 = $Detail
    }
}

# Python 与依赖
$python = Get-Command python -ErrorAction SilentlyContinue
Add-Check "Python" ($null -ne $python) $(if ($python) { python --version 2>&1 } else { "未安装" })

$dism = Get-Command dism.exe -ErrorAction SilentlyContinue
Add-Check "DISM" ($null -ne $dism) "Windows 自带，用于镜像与驱动操作"

# ADK / WinPE Add-on
$adk = Join-Path ${env:ProgramFiles(x86)} "Windows Kits\10\Assessment and Deployment Kit\Windows Preinstallation Environment\copype.cmd"
Add-Check "Windows ADK + WinPE Add-on" (Test-Path $adk) $(if (Test-Path $adk) { "已安装" } else { "Phase 3 构建 WinPE 必需" })

# 项目目录
$root = Join-Path $PSScriptRoot ".."
Add-Check "payload/tftp 目录" (Test-Path (Join-Path $root "payload\tftp")) "iPXE 引导文件存放处"
Add-Check "payload/http/boot 目录" (Test-Path (Join-Path $root "payload\http\boot")) "wimboot/boot.wim 存放处"

# 引导文件齐全性
$tftpFiles = @("undionly.kpxe", "ipxe.efi", "ipxe32.efi")
foreach ($file in $tftpFiles) {
    $exists = Test-Path (Join-Path $root "payload\tftp\$file")
    Add-Check "TFTP: $file" $exists $(if ($exists) { "就绪" } else { "需从 iPXE 官方获取" })
}
$bootFiles = @("wimboot", "boot.wim", "boot.sdi", "BCD", "bootmgr.exe")
foreach ($file in $bootFiles) {
    $exists = Test-Path (Join-Path $root "payload\http\boot\$file")
    Add-Check "HTTP: $file" $exists $(if ($exists) { "就绪" } else { "由 build_winpe.ps1 生成或手动放入" })
}

# 端口占用
foreach ($port in @(67, 69, 8080)) {
    $used = Get-NetUDPEndpoint -LocalPort $port -ErrorAction SilentlyContinue
    if ($port -eq 8080) {
        $used = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
    }
    Add-Check "端口 $port 可用" ($null -eq $used) $(if ($used) { "已被占用，请调整配置" } else { "空闲" })
}

$results | Format-Table -AutoSize -Wrap
$missing = ($results | Where-Object { $_.结果 -eq "缺失" }).Count
Write-Host ""
Write-Host "检查完成：$($results.Count - $missing)/$($results.Count) 项就绪"
if ($missing -gt 0) { Write-Host "请按上表补齐缺失项后再进行真机 PXE 验证。" }
