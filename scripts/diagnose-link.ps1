# 诊断"一卡一卡"到底卡在哪一层：无线空口 / 校园出口 / 本机
# 用法： powershell -ExecutionPolicy Bypass -File .\scripts\diagnose-link.ps1 -Seconds 60
param(
    [ValidateRange(1,86400)][int]$Seconds = 60,
    [string]$External = '223.5.5.5',
    [ValidateRange(100,60000)][int]$IntervalMs = 1000
)

# Use the same active route and typed adapter properties as the app.
. "$PSScriptRoot\win_tune.ps1"
$net = Get-Network
$gw = $net.gateway
if (!$gw -or $gw -eq '0.0.0.0') { Write-Host '没有默认网关（未联网）'; exit 1 }
Write-Host "网关 $gw ｜ 外网 $External ｜ 采样 $Seconds 秒 ｜ $(Get-Date -Format 'HH:mm:ss')"

$pingGw = [System.Net.NetworkInformation.Ping]::new()
$pingEx = [System.Net.NetworkInformation.Ping]::new()
$gwMs = [System.Collections.Generic.List[double]]::new()
$exMs = [System.Collections.Generic.List[double]]::new()
$gwLost = 0; $exLost = 0; $n = 0; $lowRate = 0; $rateSamples = @()

$deadline = (Get-Date).AddSeconds($Seconds)
while ((Get-Date) -lt $deadline) {
    $n++
    try {
        $r = $pingGw.Send($gw, 900)
        if ($r.Status -eq 'Success') { $gwMs.Add($r.RoundtripTime) } else { $gwLost++ }
    } catch { $gwLost++ }
    try {
        $r = $pingEx.Send($External, 900)
        if ($r.Status -eq 'Success') { $exMs.Add($r.RoundtripTime) } else { $exLost++ }
    } catch { $exLost++ }

    if ($n % 5 -eq 0 -and $net.medium -eq 'Wi-Fi') {
        $adapter = Get-NetAdapter -InterfaceIndex $net.index -ErrorAction SilentlyContinue
        if ($adapter.ReceiveLinkSpeed -and $adapter.InterfaceGuid -eq $net.guid) {
            $rate = [Math]::Round($adapter.ReceiveLinkSpeed / 1e6, 1)
            $rateSamples += $rate
            if ($rate -lt 200) { $lowRate++ }
            Write-Host ("{0}  网关 {1:N0}ms  外网 {2:N0}ms  链路 {3}Mbps" -f (Get-Date -Format 'HH:mm:ss'), ($gwMs | Select-Object -Last 1), ($exMs | Select-Object -Last 1), $rate)
        }
    }
    Start-Sleep -Milliseconds $IntervalMs
}

$pingGw.Dispose()
$pingEx.Dispose()

function Stat($list) {
    if ($list.Count -eq 0) { return '无响应' }
    $s = @($list | Sort-Object)
    $p50 = $s[[Math]::Floor(($s.Count - 1) * 0.50)]
    $p95 = $s[[Math]::Min($s.Count - 1, [int]($s.Count * 0.95))]
    "中位 {0:N0}ms  P95 {1:N0}ms  最大 {2:N0}ms" -f $p50, $p95, $s[-1]
}

$gwLoss = [Math]::Round(100 * $gwLost / $n, 1)
$exLoss = [Math]::Round(100 * $exLost / $n, 1)
Write-Host ''
Write-Host ("网关: 丢包 {0}%  {1}" -f $gwLoss, (Stat $gwMs))
Write-Host ("外网: 丢包 {0}%  {1}" -f $exLoss, (Stat $exMs))
if ($rateSamples.Count) {
    $minRate = ($rateSamples | Measure-Object -Minimum).Minimum
    $avgRate = [Math]::Round(($rateSamples | Measure-Object -Average).Average)
    Write-Host ("链路: 均值 {0}Mbps  最低 {1}Mbps  低于200Mbps次数 {2}" -f $avgRate, $minRate, $lowRate)
}

Write-Host ''
if ($gwLoss -ge 2 -or ($gwMs | Measure-Object -Average).Average -ge 20) {
    Write-Host '结论: 网关探测不稳定。请核对本地链路、网关限速和信号。'
    Write-Host '处理: 换有线；靠近 AP；选 5GHz/80MHz；关掉同网段大流量下载；AP 侧扩容才是根治。'
} elseif ($exLoss -ge 2) {
    Write-Host '结论: 网关稳定、外网有丢包。请换目标复测，排除对端限制响应。'
    Write-Host '处理: 错峰；换出口（如有线/不同 SSID）；多线程下载；向网络中心反馈。'
} else {
    Write-Host '结论: 本次采样未触发丢包告警。若仍卡顿，可检查系统代理、VPN、浏览器扩展与后端服务器。'
    Write-Host '检查: 设置→网络和Internet→代理，确认没有指向慢/失效的本地代理。'
}
