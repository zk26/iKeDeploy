; iKeDeploy 自定义 NSIS 脚本
; 卸载结束时询问用户是否一并删除全部本地数据（机器台账、镜像缓存、驱动仓库、日志）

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
!macroend
