"""autounattend.xml 生成（规格书 §7.6）。

安全要求落实：
- 每台机器生成独立临时凭据（16 位随机密码），绝不共用长期明文密码
- 临时密码仅通过受控 LAN 的部署任务接口下发，写入 unattend 后由 Agent
  在首次启动后轮换（Phase 6 实现），此处记录于任务数据便于追踪
- UEFI→GPT / Legacy→MBR 的磁盘配置由 WinPE 端 diskpart 完成（授权后），
  unattend 的 DiskConfiguration 仅在 Setup 模式使用且 WillWipeDisk=false
"""

import ipaddress
import logging
import secrets
import string
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

from server.deploy.disk_policy import sanitize_hostname

log = logging.getLogger("ikedeploy.deploy.unattend")

TIMEZONE = "China Standard Time"
INPUT_LOCALE = "zh-CN"
SYSTEM_LOCALE = "zh-CN"
UI_LANGUAGE = "zh-CN"


def generate_password(length: int = 16) -> str:
    """临时本地管理员密码：字母+数字，避免 XML/命令行转义问题。"""
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def _mask_to_prefix(netmask: str) -> int:
    """子网掩码 → CIDR 前缀长度（如 255.255.255.0 → 24）。"""
    return ipaddress.ip_network(f"0.0.0.0/{netmask}", strict=False).prefixlen


def build_static_ip_command(static_ip: str, static_netmask: str,
                            static_gateway: str, static_dns: str) -> str:
    """生成固定 IP 下发命令（PowerShell，按第一块在线网卡设置，避免依赖接口名语言）。"""
    prefix = _mask_to_prefix(static_netmask)
    command = (
        "powershell -NoProfile -Command "
        "\"$n = Get-NetAdapter | Where-Object Status -eq 'Up' | Sort-Object ifIndex "
        f"| Select-Object -First 1; New-NetIPAddress -InterfaceIndex $n.ifIndex "
        f"-IPAddress {static_ip} -PrefixLength {prefix} -AddressFamily IPv4"
        + (f" -DefaultGateway {static_gateway}" if static_gateway else "")
        + "\""
    )
    if static_dns:
        command += (
            " & powershell -NoProfile -Command "
            "\"$n = Get-NetAdapter | Where-Object Status -eq 'Up' | Sort-Object ifIndex "
            f"| Select-Object -First 1; Set-DnsClientServerAddress -InterfaceIndex $n.ifIndex "
            f"-ServerAddresses {static_dns}"
            "\""
        )
    return command


def generate_unattend(hostname: str, mac: str, image_index: int,
                      admin_password: str, firmware: str = "uefi",
                      product_key: str = "",
                      static_ip_config: dict | None = None) -> str:
    """生成完整 autounattend.xml。

    apply 流程为 DISM 模式（默认）：unattend 仅需 specialize + oobeSystem；
    windowsPE 段保留.Setup 模式所需的 ImageInstall 配置（WillWipeDisk 恒为 false）。
    static_ip_config：机器台账固定 IP 配置 {ip, netmask, gateway, dns}，None=DHCP。
    """
    computer_name = sanitize_hostname(hostname, mac)
    if len(admin_password) < 8:
        raise ValueError("临时密码长度不得小于 8 位")

    # Setup 模式的磁盘配置（DISM 模式下 WinPE 已先行分区，此段不会触发擦盘）
    disk_id = 0
    if str(firmware).lower() in ("uefi", "efi"):
        disk_config = f"""
        <Disk wcm:action="add">
          <DiskID>{disk_id}</DiskID>
          <WillWipeDisk>false</WillWipeDisk>
          <CreatePartitions>
            <CreatePartition wcm:action="add">
              <Order>1</Order><Type>EFI</Type><Size>300</Size>
            </CreatePartition>
            <CreatePartition wcm:action="add">
              <Order>2</Order><Type>MSR</Type><Size>16</Size>
            </CreatePartition>
            <CreatePartition wcm:action="add">
              <Order>3</Order><Type>Primary</Type><Extend>true</Extend>
            </CreatePartition>
          </CreatePartitions>
          <ModifyPartitions>
            <ModifyPartition wcm:action="add">
              <Order>1</Order><PartitionID>3</PartitionID>
              <Format>NTFS</Format><Label>Windows</Label><Letter>C</Letter>
            </ModifyPartition>
          </ModifyPartitions>
        </Disk>"""
    else:
        disk_config = f"""
        <Disk wcm:action="add">
          <DiskID>{disk_id}</DiskID>
          <WillWipeDisk>false</WillWipeDisk>
          <CreatePartitions>
            <CreatePartition wcm:action="add">
              <Order>1</Order><Type>Primary</Type><Size>100</Size>
            </CreatePartition>
            <CreatePartition wcm:action="add">
              <Order>2</Order><Type>Primary</Type><Extend>true</Extend>
            </CreatePartition>
          </CreatePartitions>
          <ModifyPartitions>
            <ModifyPartition wcm:action="add">
              <Order>1</Order><PartitionID>1</PartitionID><Active>true</Active>
              <Format>NTFS</Format><Label>System Reserved</Label>
            </ModifyPartition>
            <ModifyPartition wcm:action="add">
              <Order>2</Order><PartitionID>2</PartitionID>
              <Format>NTFS</Format><Label>Windows</Label><Letter>C</Letter>
            </ModifyPartition>
          </ModifyPartitions>
        </Disk>"""

    image_install = ""
    if image_index:
        image_install = f"""
        <ImageInstall>
          <OSImage>
            <InstallTo>
              <DiskID>{disk_id}</DiskID><PartitionID>{3 if firmware.lower() in ("uefi", "efi") else 2}</PartitionID>
            </InstallTo>
            <InstallFrom>
              <MetaData wcm:action="add">
                <Key>/IMAGE/INDEX</Key><Value>{image_index}</Value>
              </MetaData>
            </InstallFrom>
          </OSImage>
        </ImageInstall>"""

    key_block = f"""
            <ProductKey>
              <Key>{escape(product_key)}</Key>
            </ProductKey>""" if product_key else ""

    # 固定 IP：台账配置后于首登时下发（Agent 部署之后执行）
    static_ip_block = ""
    if static_ip_config and static_ip_config.get("ip") and static_ip_config.get("netmask"):
        ip_command = build_static_ip_command(
            static_ip_config["ip"], static_ip_config["netmask"],
            static_ip_config.get("gateway", ""), static_ip_config.get("dns", ""))
        static_ip_block = f"""
        <SynchronousCommand wcm:action="add">
          <Order>2</Order>
          <CommandLine>{escape(ip_command)}</CommandLine>
          <Description>iKeDeploy 固定 IP 下发（台账配置）</Description>
        </SynchronousCommand>"""

    return f"""<?xml version="1.0" encoding="utf-8"?>
<unattend xmlns="urn:schemas-microsoft-com:unattend"
          xmlns:wcm="http://schemas.microsoft.com/WMIConfig/2002/State">
  <settings pass="windowsPE">
    <component name="Microsoft-Windows-International-Core-WinPE"
               processorArchitecture="amd64" publicKeyToken="31bf3856ad364e35"
               language="neutral" versionScope="nonSxS">
      <SetupUILanguage>{UI_LANGUAGE}</SetupUILanguage>
      <InputLocale>{INPUT_LOCALE}</InputLocale>
      <SystemLocale>{SYSTEM_LOCALE}</SystemLocale>
      <UILanguage>{UI_LANGUAGE}</UILanguage>
      <UserLocale>{INPUT_LOCALE}</UserLocale>
    </component>
    <component name="Microsoft-Windows-Setup"
               processorArchitecture="amd64" publicKeyToken="31bf3856ad364e35"
               language="neutral" versionScope="nonSxS">
      <UserData>
        <AcceptEula>true</AcceptEula>{key_block}
      </UserData>
      <DiskConfiguration>
        <Disk wcm:action="add">
          <DiskID>{disk_id}</DiskID>
          <WillWipeDisk>false</WillWipeDisk>
        </Disk>
      </DiskConfiguration>{image_install}
    </component>
  </settings>
  <settings pass="specialize">
    <component name="Microsoft-Windows-Shell-Setup"
               processorArchitecture="amd64" publicKeyToken="31bf3856ad364e35"
               language="neutral" versionScope="nonSxS">
      <ComputerName>{escape(computer_name)}</ComputerName>
      <TimeZone>{TIMEZONE}</TimeZone>
    </component>
  </settings>
  <settings pass="oobeSystem">
    <component name="Microsoft-Windows-International-Core"
               processorArchitecture="amd64" publicKeyToken="31bf3856ad364e35"
               language="neutral" versionScope="nonSxS">
      <InputLocale>{INPUT_LOCALE}</InputLocale>
      <SystemLocale>{SYSTEM_LOCALE}</SystemLocale>
      <UILanguage>{UI_LANGUAGE}</UILanguage>
      <UserLocale>{INPUT_LOCALE}</UserLocale>
    </component>
    <component name="Microsoft-Windows-Shell-Setup"
               processorArchitecture="amd64" publicKeyToken="31bf3856ad364e35"
               language="neutral" versionScope="nonSxS">
      <OOBE>
        <HideEULAPage>true</HideEULAPage>
        <HideOEMRegistrationScreen>true</HideOEMRegistrationScreen>
        <HideOnlineAccountScreens>true</HideOnlineAccountScreens>
        <HideWirelessSetupInOOBE>false</HideWirelessSetupInOOBE>
        <ProtectYourPC>3</ProtectYourPC>
      </OOBE>
      <UserAccounts>
        <LocalAccounts>
          <LocalAccount wcm:action="add">
            <Name>deploy</Name>
            <Group>Administrators</Group>
            <DisplayName>iKeDeploy 临时管理员</DisplayName>
            <Description>部署临时账户，首次登录后由 Agent 轮换密码（Phase 6）</Description>
            <Password>
              <Value>{escape(admin_password)}</Value>
              <PlainText>true</PlainText>
            </Password>
          </LocalAccount>
        </LocalAccounts>
      </UserAccounts>
      <AutoLogon>
        <Enabled>true</Enabled>
        <LogonCount>1</LogonCount>
        <Username>deploy</Username>
        <Password>
          <Value>{escape(admin_password)}</Value>
        </Password>
      </AutoLogon>
      <FirstLogonCommands>
        <SynchronousCommand wcm:action="add">
          <Order>1</Order>
          <CommandLine>powershell -NoProfile -ExecutionPolicy Bypass -File C:\\Windows\\Setup\\Scripts\\Install-Agent.ps1</CommandLine>
          <Description>iKeDeploy Agent 首次部署（§7.7 预置钩子）</Description>
        </SynchronousCommand>{static_ip_block}
      </FirstLogonCommands>
    </component>
  </settings>
</unattend>
"""


def validate_unattend(xml_content: str) -> bool:
    """结构校验：可解析、必要 pass 齐全。"""
    root = ET.fromstring(xml_content)
    passes = {s.get("pass") for s in root.findall("{urn:schemas-microsoft-com:unattend}settings")}
    required = {"specialize", "oobeSystem"}
    if not required <= passes:
        raise ValueError(f"unattend 缺少必要 pass: {required - passes}")
    return True
