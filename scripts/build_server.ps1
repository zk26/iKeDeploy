# 构建 iKeDeploy 服务端内核（PyInstaller onedir）
# 产物：dist/server/ikedeploy-server/ → 复制到 dist/server/ 供 electron-builder extraResources 使用

$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

python -m pip install pyinstaller --quiet --disable-pip-version-check
python -m pip install -r requirements.txt --quiet --disable-pip-version-check

python -m PyInstaller --noconfirm --clean `
    --name ikedeploy-server `
    --onedir --console `
    --hidden-import uvicorn `
    --collect-submodules server `
    --add-data "server/templates;server/templates" `
    --add-data "server/static;server/static" `
    --collect-all fastapi `
    --collect-all uvicorn `
    --collect-all jinja2 `
    --collect-all pydantic `
    main.py

if ($LASTEXITCODE -ne 0) { throw "PyInstaller 构建失败" }

# PyInstaller 输出目录为 dist/ikedeploy-server，统一挪到 dist/server
$source = "dist/ikedeploy-server"
$target = "dist/server"
if (Test-Path $target) { Remove-Item $target -Recurse -Force }
Move-Item $source $target

Write-Host "服务端内核构建完成：dist/server"
