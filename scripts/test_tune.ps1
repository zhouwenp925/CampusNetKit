# Isolated tests. All setters use in-memory state or a temporary test directory.
param([string]$TestFolder)
. "$PSScriptRoot\win_tune.ps1"
$folder = Join-Path $TestFolder 'snapshots'
function Assert-Case($ok,$msg) { if (!$ok) { throw $msg } }
function Get-NetIPInterface {
    [pscustomobject]@{InterfaceIndex=8;InterfaceMetric=35;ConnectionState='Connected'}
    [pscustomobject]@{InterfaceIndex=16;InterfaceMetric=5;ConnectionState='Connected'}
    [pscustomobject]@{InterfaceIndex=17;InterfaceMetric=1;ConnectionState='Disconnected'}
}
function Get-NetRoute {
    [pscustomobject]@{InterfaceIndex=8;RouteMetric=0}
    [pscustomobject]@{InterfaceIndex=16;RouteMetric=10}
    [pscustomobject]@{InterfaceIndex=17;RouteMetric=0}
}
function Get-NetAdapter { [pscustomobject]@{HardwareInterface=$true;NdisPhysicalMedium=14} }
function Get-NetConnectionProfile { [pscustomobject]@{Name='test'} }
function Get-DnsClientServerAddress { [pscustomobject]@{ServerAddresses=@('127.0.0.1')} }
$net = Get-Network
Assert-Case ($net.index -eq 16 -and $net.metric -eq 15 -and $net.medium -eq 'Ethernet') 'route metric'
$props = @(
    [pscustomobject]@{RegistryKeyword='PreferredBand';RegistryValue=@('1');ValidRegistryValues=@('1','2','6');ValidDisplayValues=@('Auto','5G Only','3. 首选 5GHz 频带')},
    [pscustomobject]@{RegistryKeyword='RoamSensitivity';RegistryValue=@('8');ValidRegistryValues=@('2','8');ValidDisplayValues=@('1. Lowest','2. High')},
    [pscustomobject]@{RegistryKeyword='*EEE';RegistryValue=@('1');ValidRegistryValues=@('1','7');ValidDisplayValues=@('开启','关闭')},
    [pscustomobject]@{RegistryKeyword='*ReceiveBuffers';RegistryValue=@('128');NumericParameterMaxValue=512;NumericParameterMinValue=32;NumericParameterStepValue=8}
)
$wifi = @(Get-Goals 'Wi-Fi' $props)
$lan = @(Get-Goals 'Ethernet' $props)
Assert-Case ($wifi.Count -eq 2 -and $wifi[0].value -eq '6' -and $wifi[1].value -eq '2') 'Wi-Fi semantic matching'
Assert-Case ($lan.Count -eq 2 -and $lan[0].value -eq '7' -and $lan[1].value -eq '512') 'Ethernet matching'
Assert-Case (@(Get-Goals 'Hotspot/Other' $props).Count -eq 0) 'virtual link'
$ops = @(Get-ProxyPlan $false)
Assert-Case ($ops.Count -eq 15) 'proxy plan'
foreach ($o in $ops) { $null = Get-KeyPath $o '' }
function Get-ShortcutPath($name) { Join-Path $folder ($name+'.lnk') }
$links = Invoke-Task @{action='links'}
Assert-Case (@(Get-ChildItem -LiteralPath $folder -Filter '*.lnk').Count -eq 1) 'links'
$null = Invoke-Change @{action='rollback';name=$links.snapshot}
Assert-Case (@(Get-ChildItem -LiteralPath $folder -Filter '*.lnk').Count -eq 0) 'links rollback'
$script:store = @{one=10;two=20}
function Get-ProxyPlan($shallow) {
    if ($shallow) { New-Op 'user' 'ProxyEnable' 0; return }
    New-Op 'fake' 'one' 11
    New-Op 'fake' 'two' 22
}
function Read-Current($op,$guid) { $script:store[$op.key] }
function Set-Operation($op,$guid) {
    if ($script:fail -and $op.value -eq 22) { throw 'injected' }
    $script:store[$op.key] = $op.value
}
function Send-Refresh {}
$script:fail = $true
try { Invoke-Change @{action='proxy'}; throw 'missing exception' }
catch { if ($_.Exception.Message -notlike '*injected*') { throw } }
Assert-Case ($script:store.one -eq 10 -and $script:store.two -eq 20) 'automatic recovery'
$script:fail = $false
$result = Invoke-Change @{action='proxy'}
Assert-Case ($script:store.one -eq 11 -and $script:store.two -eq 22) 'fake change'
$restored = Invoke-Change @{action='rollback';name=$result.snapshot}
Assert-Case ($script:store.one -eq 10 -and $script:store.two -eq 20) 'restore'
function Get-Network {
    [pscustomobject]@{guid='mock';medium='Ethernet';profile='test';gateway='gateway';dns=@('10.0.0.1')}
}
function Get-Plan { New-Op 'nic' 'one' 11; New-Op 'tcp' 'two' 22 }
$script:store.IPv4 = 33
$script:store.ProxyEnable = 1
$script:applied = @()
function Test-LocalProxy { return $true }
function Set-Operation($op,$guid) {
    $script:applied += $op.key
    if ($script:fail -and $op.key -eq 'two') { throw 'simulated failure' }
    $script:store[$op.key] = $op.value
}
$plan = @{action='smart';preset='balanced';guid='mock';profile='test';gateway='gateway'
    expected='localhost:7890';servers=@('223.5.5.5','10.0.0.1');previousDns=@('10.0.0.1')}
$sessionFile = Join-Path $TestFolder 'smart_session.json'
$result = Invoke-Change $plan
Assert-Case ((Test-Path -LiteralPath $sessionFile) -and $result.changed.Count -eq 4) 'baseline'
Assert-Case ((Invoke-Change $plan).changed.Count -eq 0) 'do not overwrite baseline'
for ($i=0; $i -lt 11; $i++) { $null = Save-Backup 'proxy' '' $ops }
Assert-Case (@(Get-ChildItem -LiteralPath $folder -Filter '*.json').Count -eq 10) 'retention'
$restore = @{action='restore';snapshot=$result.snapshot}
$script:fail = $true
try { Invoke-Change $restore; throw 'missing exception' }
catch { if ($_.Exception.Message -notlike '*simulated failure*') { throw } }
Assert-Case (Test-Path -LiteralPath $sessionFile) 'preserve failed recovery'
$script:fail = $false
$script:applied = @()
$null = Invoke-Change $restore
Assert-Case (($script:applied -join ',') -eq 'IPv4,two,one,ProxyEnable') 'reverse order'
Assert-Case ($script:store.one -eq 10 -and $script:store.two -eq 20 -and $script:store.IPv4 -eq 33 -and $script:store.ProxyEnable -eq 1) 'baseline restored'
Assert-Case (!(Test-Path -LiteralPath $sessionFile)) 'session removed'
Assert-Case ((Invoke-Change $restore).changed.Count -eq 0) 'repeat restore'
$admin=$false
$local = Invoke-Task @{action='protect';expected='127.0.0.1:9999'}
Assert-Case ($script:store.ProxyEnable -eq 0 -and $local.items[0].ok) 'user-only fuse'
$localSession = [IO.File]::ReadAllText($sessionFile) | ConvertFrom-Json
Assert-Case ($localSession.needsAdmin -eq $false) 'no prompt for proxy restore'
$null = Invoke-Task @{action='restore';snapshot=$localSession.snapshot}
Assert-Case ($script:store.ProxyEnable -eq 1 -and !(Test-Path -LiteralPath $sessionFile)) 'proxy-only recovery'
$trace = New-Object System.Collections.ArrayList
$null = Get-Goals 'Ethernet' $props $trace
Assert-Case ($trace.Count -eq 4 -and $trace[2].result -eq '待修改' -and $trace[3].target -eq 512) 'property trace'
function Test-LocalProxy($expected) { return [bool]$expected }
$script:map = @{'a-nic'=100;'b-nic'=200;'a-IPv4'=300;'b-IPv4'=400}
function Get-Network { [pscustomobject]@{guid=$script:active;medium='Ethernet';profile='test';gateway='gateway';dns=@('10.0.0.1')} }
function Get-Plan { $script:plans++; New-Op 'nic' 'nic' 45 }
function Read-Current($op,$guid) { $script:map[$guid+'-'+$op.key] }
function Set-Operation($op,$guid) {
    if ($script:fail -and $op.value.servers) { $script:fail=$false; throw 'dns fail' }
    $script:map[$guid+'-'+$op.key] = $op.value
}
$script:plans = 0
$plan.action='maintain'
$plan.expected=$null
foreach ($id in 'a','b','a') {
    $script:active=$plan.guid=$id
    $plan.dnsOnly=($script:plans -eq 2)
    $null=Invoke-Change $plan
}
Assert-Case ($script:plans -eq 2) 'DNS-only must not touch drivers'
$previous = [IO.File]::ReadAllText($sessionFile)
$script:fail = $true
try { Invoke-Change $plan; throw 'missing exception' }
catch { if ($_.Exception.Message -notlike '*dns fail*') { throw } }
$script:fail = $false
Assert-Case ([IO.File]::ReadAllText($sessionFile) -eq $previous) 'incremental failure'
$restore.snapshot = ($previous | ConvertFrom-Json).snapshot
try { Invoke-Task @{action='restore';snapshot=$restore.snapshot}; throw 'admin boundary missing' }
catch { if ($_.Exception.Message -notlike '*管理员权限*') { throw } }
$null = Invoke-Change $restore
Assert-Case ($script:map['a-nic'] -eq 100 -and $script:map['b-nic'] -eq 200 -and $script:map['a-IPv4'] -eq 300 -and $script:map['b-IPv4'] -eq 400) 'multi-adapter baseline'
Assert-Case (!(Test-Path -LiteralPath $sessionFile)) 'incremental cleanup'
function Save-Backup { throw 'disk failure' }
try { Invoke-Change @{action='proxy'}; throw 'missing exception' }
catch { if ($_.Exception.Message -notlike '*disk failure*') { throw } }
Assert-Case ($script:store.one -eq 10) 'fail closed'
'{"ok":true}'
