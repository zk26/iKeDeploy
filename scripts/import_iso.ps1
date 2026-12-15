# iKeDeploy ISO 导入独立工具（规格书 §7.1）
# 不依赖服务端：挂载 ISO → 定位 install.wim/esd → DISM 索引 → SHA256 → 输出 JSON
#
# 用法（管理员）：
#   powershell -ExecutionPolicy Bypass -File scripts/import_iso.ps1 -IsoPath "D:\iso\Win11.iso"
#   powershell -ExecutionPolicy Bypass -File scripts/import_iso.ps1 -WimPath "D:\images\install.wim"

[CmdletBinding()]
param(
    [string]$IsoPath,
    [string]$WimPath,
    [switch]$KeepMounted
)

$ErrorActionPreference = "Stop"

if (-not $IsoPath -and -not $WimPath) {
    throw "请指定 -IsoPath 或 -WimPath"
}

$mounted = $false
try {
    if ($IsoPath) {
        if (-not (Test-Path $IsoPath)) { throw "ISO 不存在：$IsoPath" }
        Write-Host "挂载 ISO：$IsoPath"
        $image = Mount-DiskImage -ImagePath $IsoPath -PassThru
        $mounted = $true
        $root = ($image | Get-Volume).DriveLetter + ":"
        $wim = Get-ChildItem "$root\sources" -Include install.wim, install.esd `
            -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $wim) { throw "ISO 中未找到 sources/install.wim 或 install.esd" }
        $WimPath = $wim.FullName
    }
    if (-not (Test-Path $WimPath)) { throw "镜像文件不存在：$WimPath" }

    Write-Host "读取镜像索引（DISM）：$WimPath"
    $dismOutput = & dism.exe /Get-WimInfo /WimFile:"$WimPath" /English | Out-String
    if ($LASTEXITCODE -ne 0) { throw "DISM 执行失败" }

    Write-Host "计算 SHA256（大文件可能需要几分钟）..."
    $hash = (Get-FileHash $WimPath -Algorithm SHA256).Hash.ToLower()
    $size = (Get-Item $WimPath).Length

    $result = [pscustomobject]@{
        wim_path = $WimPath
        sha256 = $hash
        size = $size
        dism_output = $dismOutput
    }
    # JSON 输出供其他工具消费；DISM 原文保留便于解析索引
    $result | ConvertTo-Json -Depth 3
} finally {
    if ($mounted -and -not $KeepMounted) {
        Dismount-DiskImage -ImagePath $IsoPath -ErrorAction SilentlyContinue
        Write-Host "ISO 已卸载"
    }
}
