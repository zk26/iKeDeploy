rem iKeDeploy Agent 预置钩子（规格书 §7.7）
rem Windows 首次登录完成 OOBE 后由 FirstLogonCommands 调用
powershell -NoProfile -ExecutionPolicy Bypass -File "%SystemRoot%\Setup\Scripts\Install-Agent.ps1"
