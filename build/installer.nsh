; iKeDeploy 自定义 NSIS 脚本
; ① 安装时写防火墙入站放行规则（PXE 部署链：ProxyDHCP udp/67、TFTP udp/69、HTTP tcp/8080
;    全部由 ikedeploy-server.exe 监听，程序级放行一次覆盖；不写规则学生机请求会被
;    Windows 防火墙静默拦截，表现即"永远部署不了"）
; ② 快捷方式选项页：目录页之后让用户勾选是否创建 桌面 / 开始菜单 快捷方式
;    （electron-builder 先创建快捷方式，customInstall 在其后执行，按勾选删除不需要的）
; ③ 卸载结束时询问用户是否一并删除全部本地数据（机器台账、镜像缓存、驱动仓库、日志）

!include nsDialogs.nsh
!include FileFunc.nsh

; 快捷方式选项变量（customPageAfterChangeDir 页面填写，customInstall 消费）
; 默认 1=创建；页面未展示时（静默安装 /S、升级重装）保持默认
; 整块仅在安装器构建中编译（卸载器脚本不引用，避免"未引用变量"警告被当作错误）
!ifndef BUILD_UNINSTALLER
Var SHORTCUT_DESKTOP
Var SHORTCUT_STARTMENU
Var SHORTCUT_DESKTOP_H
Var SHORTCUT_STARTMENU_H
!endif

!macro customPageAfterChangeDir
  Page custom ShortcutOptionsCreate ShortcutOptionsLeave
!macroend

!ifndef BUILD_UNINSTALLER
Function ShortcutOptionsCreate
  ; 升级安装（--updated 参数）跳过本页：沿用既有快捷方式。
  ; 用 FileFunc 解析命令行，不依赖 StdUtils 插件
  ${GetParameters} $R9
  ${GetOptions} $R9 "/updated" $R8
  ${IfNot} ${Errors}
    StrCpy $SHORTCUT_DESKTOP "1"
    StrCpy $SHORTCUT_STARTMENU "1"
    Return
  ${EndIf}
  ; 设置页面头部标题/副标题（MUI2 头部控件：标题 1037、副标题 1038）
  ; 不用 MUI_HEADER_TEXT 宏：自定义脚本包含点早于 MUI2 宏定义
  FindWindow $R7 "#32770" "" $HWNDPARENT
  GetDlgItem $R6 $R7 1037
  SendMessage $R6 0x000C 0 "STR:快捷方式选项"
  GetDlgItem $R6 $R7 1038
  SendMessage $R6 0x000C 0 "STR:选择安装完成后需要创建的快捷方式"
  nsDialogs::Create 1018
  Pop $0
  ${NSD_CreateCheckbox} 10u 20u 100% 10u "创建桌面快捷方式"
  Pop $SHORTCUT_DESKTOP_H
  ${NSD_SetState} $SHORTCUT_DESKTOP_H ${BST_CHECKED}
  ${NSD_CreateCheckbox} 10u 40u 100% 10u "创建开始菜单快捷方式"
  Pop $SHORTCUT_STARTMENU_H
  ${NSD_SetState} $SHORTCUT_STARTMENU_H ${BST_CHECKED}
  nsDialogs::Show
FunctionEnd
!endif

!ifndef BUILD_UNINSTALLER
Function ShortcutOptionsLeave
  ${NSD_GetState} $SHORTCUT_DESKTOP_H $SHORTCUT_DESKTOP
  ${NSD_GetState} $SHORTCUT_STARTMENU_H $SHORTCUT_STARTMENU
FunctionEnd
!endif

!macro customInstall
  ; 幂等：先删旧规则再写新规则（升级重装时路径可能变化）
  nsExec::ExecToLog 'netsh advfirewall firewall delete rule name="iKeDeploy 服务端内核"'
  nsExec::ExecToLog 'netsh advfirewall firewall add rule name="iKeDeploy 服务端内核" dir=in action=allow program="$INSTDIR\resources\server\ikedeploy-server.exe" enable=yes profile=any'

  ; 快捷方式选项：未勾选的删除（electron-builder 已在 customInstall 之前创建）
  ${If} $SHORTCUT_DESKTOP == "0"
    ${If} ${FileExists} "$newDesktopLink"
      Delete "$newDesktopLink"
    ${EndIf}
  ${EndIf}
  ${If} $SHORTCUT_STARTMENU == "0"
    ${If} ${FileExists} "$newStartMenuLink"
      Delete "$newStartMenuLink"
    ${EndIf}
    ; 完成页「运行程序」入口回退到安装目录的 exe，保证仍可启动
    StrCpy $launchLink "$INSTDIR\${APP_EXECUTABLE_FILENAME}"
  ${EndIf}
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
