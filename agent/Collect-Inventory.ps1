# iKeDeploy 硬件采集（规格书 §8.2）
# 输出：单个 JSON 对象（stdout），字段与 machines 表对应
# 注意：主板型号不是唯一驱动依据，必须同时采集硬件 ID（§8.2）

$ErrorActionPreference = "SilentlyContinue"

# 主板与系统信息
$SystemProduct = Get-CimInstance Win32_ComputerSystemProduct
$BaseBoard = Get-CimInstance Win32_BaseBoard
$ComputerSystem = Get-CimInstance Win32_ComputerSystem
$OS = Get-CimInstance Win32_OperatingSystem
$Arch = if ($env:PROCESSOR_ARCHITECTURE -match "64") { "x64" } else { "x86" }

# CPU / 内存
$Cpu = (Get-CimInstance Win32_Processor | Select-Object -First 1).Name
$MemoryGB = [math]::Round(($OS.TotalVisibleMemorySize / 1MB), 1)

# 磁盘（型号 / 序列号 / 总线类型，供磁盘指纹校验 §7.3）
$Disks = Get-Disk | ForEach-Object {
    @{ model = $_.FriendlyName; serial = $_.SerialNumber.Trim();
       size_bytes = $_.Size; bus_type = $_.BusType }
}

# 网卡（物理网卡 MAC / 描述）
$Nic = Get-NetAdapter | Where-Object { $_.Status -eq "Up" } | Select-Object -First 1

# PnP 设备与硬件 ID（驱动匹配核心数据）
$Devices = @()
$Hwids = @()
$ProblemDevices = @()
Get-PnpDevice -PresentOnly | Where-Object { $_.InstanceId -match "^PCI|^USB|^ACPI" } |
    ForEach-Object {
        $hwids = (Get-PnpDeviceProperty -InstanceId $_.InstanceId -KeyName "DEVPKEY_Device_HardwareIds" `
                -ErrorAction SilentlyContinue).Data
        if ($hwids) {
            $Devices += @{ instance_id = $_.InstanceId; name = $_.FriendlyName;
                           class = $_.Class; status = $_.Status }
            foreach ($hwid in $hwids) { $Hwids += $hwid }
            # Problem Code 非零 = 异常设备（驱动修复依据 §9.6）
            $problemCode = (Get-PnpDeviceProperty -InstanceId $_.InstanceId `
                    -KeyName "DEVPKEY_Device_ProblemCode" -ErrorAction SilentlyContinue).Data
            if ($problemCode -and $problemCode -ne 0) {
                $ProblemDevices += @{ instance_id = $_.InstanceId; name = $_.FriendlyName;
                                      problem_code = $problemCode; hwids = $hwids }
            }
        }
    }

@{
    hostname = $env:COMPUTERNAME
    smbios_uuid = $SystemProduct.UUID
    model = $ComputerSystem.Model
    board_vendor = $BaseBoard.Manufacturer
    board_product = $BaseBoard.Product
    cpu = $Cpu
    memory_gb = $MemoryGB
    os_name = $OS.Caption
    os_build = $OS.BuildNumber
    architecture = $Arch
    mac = $Nic.MacAddress
    disks = $Disks
    devices = $Devices
    hwids = $Hwids | Select-Object -Unique
    problem_devices = $ProblemDevices
    stage = "online"
} | ConvertTo-Json -Depth 4
