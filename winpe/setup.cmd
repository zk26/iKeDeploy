@echo off
rem 进入 PowerShell 部署流程
powershell.exe -NoProfile -ExecutionPolicy Bypass -File X:\ikedeploy\deploy.ps1
if errorlevel 1 (
    echo [iKeDeploy] 部署脚本异常退出，错误码 %errorlevel%
    echo 日志位置：X:\ikedeploy.log
    pause
)
