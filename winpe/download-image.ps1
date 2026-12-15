# iKeDeploy 镜像下载工具（WinPE 内使用）：HTTP 下载 + 断点续传
param(
    [Parameter(Mandatory = $true)][string]$Url,
    [Parameter(Mandatory = $true)][string]$OutFile,
    [int]$MaxRetries = 8
)

$ErrorActionPreference = "Stop"
$Chunk = 4MB

for ($attempt = 1; $attempt -le $MaxRetries; $attempt++) {
    try {
        $existing = 0
        if (Test-Path "$OutFile.part") {
            $existing = (Get-Item "$OutFile.part").Length
        }
        $request = [System.Net.HttpWebRequest]::Create($Url)
        $request.Method = "GET"
        if ($existing -gt 0) {
            $request.AddRange($existing)
        }
        $request.Timeout = 30000
        $request.ReadWriteTimeout = 60000
        $response = $request.GetResponse()
        $total = $response.ContentLength + $existing
        $stream = $response.GetResponseStream()
        $mode = if ($existing -gt 0) { [IO.FileMode]::Append } else { [IO.FileMode]::Create }
        $file = [IO.File]::Open("$OutFile.part", $mode)
        $buffer = New-Object byte[] $Chunk
        while ($true) {
            $read = $stream.Read($buffer, 0, $Chunk)
            if ($read -le 0) { break }
            $file.Write($buffer, 0, $read)
            $done = $existing + $file.Length
            if ($total -gt 0) {
                $percent = [math]::Floor($done * 100 / $total)
                Write-Progress -Activity "下载镜像" -Status "$done / $total" -PercentComplete $percent
            }
        }
        $file.Close()
        $stream.Close()
        $response.Close()
        Move-Item "$OutFile.part" $OutFile -Force
        Write-Host "下载完成：$OutFile ($total 字节)"
        exit 0
    } catch {
        Write-Warning "下载中断（第 $attempt/$MaxRetries 次）：$($_.Exception.Message)，5 秒后续传..."
        Start-Sleep -Seconds 5
    }
}
Write-Error "镜像下载重试耗尽"
exit 1
