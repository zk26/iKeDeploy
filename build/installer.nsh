; iKeDeploy 自定义 NSIS 脚本
; ① 安装时写防火墙入站放行规则（PXE 部署链：ProxyDHCP udp/67、TFTP udp/69、HTTP tcp/8080
;    全部由 ikedeploy-server.exe 监听，程序级放行一次覆盖；不写规则学生机请求会被
;    Windows 防火墙静默拦截，表现即"永远部署不了"）
; ② 卸载结束时询问用户是否一并删除全部本地数据（机器台账、镜像缓存、驱动仓库、日志）

!macro customInstall
  ; 幂等：先删旧规则再写新规则（升级重装时路径可能变化）
  nsExec::ExecToLog 'netsh advfirewall firewall delete rule name="iKeDeploy 服务端内核"'
  nsExec::ExecToLog 'netsh advfirewall firewall add rule name="iKeDeploy 服务端内核" dir=in action=allow program="$INSTDIR\resources\server\ikedeploy-server.exe" enable=yes profile=any'
!macroend

!macro customUnInstall
  StrCpy $R1 ""
  IfFileExists "$APPDATA\iKeDeploy\*.*" 0 +2
    StrCpy $R1 "$APPDATA\iKeDeploy"

  ${IfNot} ${isUpdated}
  ${AndIf} $R1 != ""
    MessageBox MB_YESNO|MB_ICONQUESTION "是否同时删除全部本地数据？$\r$\n$\r$\n将删除：机器台账、镜像缓存、驱动仓库、日志等全部内容，删除后无法恢复。$\r$\n$\r$\n选择「否」将保留数据，重新安装后可直接继续使用。" /SD IDNO IDNO keepData
    RMDir /r "$APPDATA\iKeDeploy"
    keepData:
  ${EndIf}
  ; 清理安装时写入的防火墙规则
  nsExec::ExecToLog 'netsh advfirewall firewall delete rule name="iKeDeploy 服务端内核"'
!macroend
