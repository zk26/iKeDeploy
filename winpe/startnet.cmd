@echo off
rem iKeDeploy WinPE 启动入口
rem 服务器地址不写死：由构建时注入的 X:\ikedeploy\server.json 提供
echo [iKeDeploy] 初始化 WinPE 网络...
wpeinit

if not exist X:\ikedeploy\setup.cmd (
    echo [iKeDeploy] 错误：缺少 setup.cmd，WinPE 构建不完整
    pause
    exit /b 1
)

call X:\ikedeploy\setup.cmd
