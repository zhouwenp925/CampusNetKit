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
Assert-Case (!(Test-Path (Join-Path $folder 'change.lock'))) 'change lock removed after release'
Assert-Case (@(Get-ChildItem -LiteralPath $folder -Filter '*.lnk').Count -eq 1) 'links'
$null = Invoke-Change @{action='rollback';name=$links.snapshot}
Assert-Case (@(Get-ChildItem -LiteralPath $folder -Filter '*.lnk').Count -eq 0) 'links rollback'
# Exercise the hidden child JSON channel without launching a UAC prompt.
& {
    $reply=[guid]::NewGuid().ToString('N')
    $outputFile=Join-Path ([IO.Path]::GetTempPath()) ("cnk-$reply.json")
    try {
        foreach ($op in 'restore','invalid') {
            $req=@{appDir=$TestFolder;action='calm';op=$op;admin=$false} | ConvertTo-Json -Compress
            $encoded=[Convert]::ToBase64String($utf.GetBytes($req))
            & "$PSScriptRoot\win_tune.ps1" $encoded $reply $sid
            $response=[IO.File]::ReadAllText($outputFile,$utf) | ConvertFrom-Json
            if ($op -eq 'restore') { Assert-Case ($response.ok -and $response.data.message) 'child response' }
            else { Assert-Case (!$response.ok -and $response.error -match '未知无线操作') 'child error' }
            [IO.File]::Delete($outputFile)
        }
    } finally { [IO.File]::Delete($outputFile) }
}
# Run real transactions against in-memory providers, with real user DPAPI.
& {
    $admin=$true
    Initialize-WifiProfiles
    $state=@{provider='NewReno';policies=@{};power=@{ac=1;dc=3};bad=$false}
    function Get-InternetProvider { $state.provider.ToUpperInvariant() }
    function Set-InternetProvider($value) {
        if ($state.bad) { throw 'set failure' }
        $state.provider=$value
    }
    $ccFile=Join-Path $TestFolder 'cc_session.json'
    $null=Invoke-Task @{action='cc';op='set';provider='CTCP'}
    $base=[IO.File]::ReadAllText($ccFile)
    $null=Invoke-Task @{action='cc';op='set';provider='CUBIC'}
    Assert-Case ($state.provider -eq 'CUBIC' -and [IO.File]::ReadAllText($ccFile) -eq $base) 'earliest provider'
    $state.bad=$true
    try { $null=Invoke-Task @{action='cc';op='restore'}; throw 'missing rejection' }
    catch { if ($_.Exception.Message -notmatch 'set failure') { throw } }
    Assert-Case (Test-Path $ccFile) 'retry after failed restore'
    $state.bad=$false
    foreach ($n in 1,2) { $null=Invoke-Task @{action='cc';op='restore'} }
    Assert-Case ($state.provider -eq 'NEWRENO' -and !(Test-Path $ccFile)) 'idempotent cc restore'
    $legacy=Join-Path $TestFolder 'cc_previous.json'
    [IO.File]::WriteAllText($legacy,'{"previous":"CUBIC"}',$utf)
    $null=Invoke-Task @{action='cc';op='set';provider='CTCP'}
    $null=Invoke-Task @{action='cc';op='restore'}
    Assert-Case ($state.provider -eq 'CUBIC' -and !(Test-Path $legacy)) 'legacy baseline migration'
    try { $null=Invoke-Task @{action='cc';op='set';provider='DCTCP'}; throw 'missing provider rejection' }
    catch { if ($_.Exception.Message -notmatch '只允许') { throw } }
    function Get-NetQosPolicy { $state.policies.Values }
    function New-NetQosPolicy($Name,[switch]$Default,$DSCPAction,$PriorityValue8021Action,$NetworkProfile) {
        if ($state.policies.ContainsKey($Name)) { throw 'duplicate' }
        $item=[pscustomobject]@{Name=$Name;DSCPAction=$DSCPAction;PriorityValue8021Action=$PriorityValue8021Action
            NetworkProfile=$NetworkProfile;InstanceID='local';CimInstanceProperties=@([pscustomobject]@{Name='identity';Value='unique'})}
        $state.policies[$Name]=$item
        $item
    }
    function Remove-NetQosPolicy($InputObject,$Confirm) {
        Assert-Case ($InputObject.Name -ceq 'CampusNetKit-WMM') 'exact name only'
        $state.policies.Remove($InputObject.Name)
    }
    $key='CampusNetKit-WMM'
    $state.policies['CampusNetKit-other']=[pscustomobject]@{Name='CampusNetKit-other'}
    $state.policies[$key]=[pscustomobject]@{Name=$key;DSCPAction=10}
    foreach ($op in 'apply','remove') {
        $r=Invoke-Task @{action='qos';op=$op}
        Assert-Case ($r.result -eq 'conflict' -and $state.policies[$key].DSCPAction -eq 10) 'preserve existing policy'
    }
    $state.policies.Remove($key)
    $r=Invoke-Task @{action='qos';op='apply'}
    Assert-Case ($r.result -eq 'created' -and $r.after.dscp -eq 46 -and !$r.before.present) 'create QoS'
    Assert-Case ((Invoke-Task @{action='qos';op='apply'}).result -eq 'unchanged') 'double apply'
    $qosFile=Join-Path $TestFolder 'qos_session.json'
    $ownership=Read-Special $qosFile 'qos'
    Assert-Case ($ownership.ops[0].key -ceq $key -and !$ownership.ops[0].value.present -and
        $ownership.ops[0].value.stamp) 'ownership recorded'
    try { $null=Invoke-Task @{action='rollback';name=$ownership.id}; throw 'ownership bypass' }
    catch { if ($_.Exception.Message -notmatch '专用恢复命令') { throw } }
    for ($i=0; $i -lt 11; $i++) { $null = Save-Backup 'proxy' '' $ops }
    Assert-Case (!(Test-Path (Join-Path $folder ($ownership.id+'.json')))) 'history rotated independently'
    $state.policies[$key].CimInstanceProperties[0].Value='replacement'
    Assert-Case ((Invoke-Task @{action='qos';op='remove'}).result -eq 'conflict') 'replacement rejected'
    $state.policies[$key].CimInstanceProperties[0].Value='unique'
    foreach ($n in 1,2) { $null=Invoke-Task @{action='qos';op='remove'} }
    Assert-Case ($state.policies.Count -eq 1 -and !$state.policies[$key] -and !(Test-Path (Join-Path $TestFolder 'qos_session.json'))) 'exact idempotent remove'

    $id=[guid]::NewGuid()
    $network=[pscustomobject]@{guid=$id.ToString();medium='Wi-Fi';profile='x';gateway='test'}
    function Get-Network { $network }
    function Get-AdapterById { [pscustomobject]@{Name='test'} }
    function Get-Properties {}
    function Get-NetAdapterPowerManagement {}
    function Get-NetTCPSetting { [pscustomobject]@{InitialRto=1000} }
    function Get-ActiveScheme { $id }
    function Get-WirelessIndex($scheme,$source) { $state.power[$source] }
    function Set-Operation($op,$guid) { $state.power[$op.kind]=$op.value }
    function Send-Refresh {}
    $sessionFile=Join-Path $TestFolder 'smart_session.json'
    foreach ($preset in 'balanced','stable') {
        $plan=@{action='maintain';guid=$network.guid;profile='x';gateway='test';preset=$preset}
        $r=Invoke-Task $plan
        Assert-Case (($r.kinds -join ',') -eq 'ac,dc' -and $state.power.ac -eq 0 -and $state.power.dc -eq 0) 'wireless power pair'
        $saved=[IO.File]::ReadAllText($sessionFile) | ConvertFrom-Json
        $first=Read-Backup $saved.snapshot $saved.protected
        Assert-Case (($first.ops.value -join ',') -eq '1,3' -and !(Get-Plan $network $preset)) 'distinct baselines and skip zeros'
        $state.power.dc=2
        $r=Invoke-Task $plan
        Assert-Case (($r.kinds -join ',') -eq 'dc') 'dc only'
        $null=Invoke-Task @{action='restore';snapshot=$saved.snapshot}
        Assert-Case ($state.power.ac -eq 1 -and $state.power.dc -eq 3) 'power restored'
    }
    $wifiState=@{current='current';modes=@{current='auto';other='auto';gone='auto';manual='manual';blocked='auto'}}
    function Get-WifiProfiles { $wifiState }
    function Set-WifiMode($guid,$name,$mode) {
        if ($name -eq 'blocked' -or $state.bad) { throw 'blocked' }
        $wifiState.modes[$name]=$mode
    }
    $calmFile=Join-Path $TestFolder 'calm_session.json'
    $network.medium='Ethernet'
    $null=Invoke-Task @{action='calm';op='apply'}
    Assert-Case (!(Test-Path $calmFile)) 'wired skip'
    $network.medium='Wi-Fi'
    $r=Invoke-Task @{action='calm';op='apply'}
    $saved=Read-Special $calmFile 'calm'
    $history=Read-Backup $saved.id
    Assert-Case ($r.changed.Count -eq 2 -and (($history.ops[0].value | Sort-Object) -join ',') -eq 'gone,other') 'verified changes only'
    Assert-Case (([IO.File]::ReadAllText($calmFile) -notmatch '"other"') -and $wifiState.modes.current -eq 'auto') 'protected profiles'
    $null=Invoke-Task @{action='calm';op='apply'}
    $wifiState.modes.Remove('gone')
    $state.bad=$true
    try { $null=Invoke-Task @{action='calm';op='restore'}; throw 'failed restore not detected' }
    catch { if ($_.Exception.Message -notmatch '保留记录') { throw } }
    $state.bad=$false
    foreach ($n in 1,2) { $null=Invoke-Task @{action='calm';op='restore'} }
    Assert-Case ($wifiState.modes.other -eq 'auto' -and $wifiState.modes.manual -eq 'manual' -and
        !$wifiState.modes.gone -and !(Test-Path $calmFile)) 'calm restore and deleted profiles'
}
& {
    # Simulate the real refresh dispatcher, with all system setters mocked.
    $admin=$true
    $state=@{restarts=0;nic=11;power=22;tcp=33}
    function Get-Network { [pscustomobject]@{guid='test';medium='Wi-Fi';profile='p';gateway='g'} }
    function Get-Plan { New-Op 'nic' 'band' 1; New-Op 'power' 'sleep' 2; New-Op 'tcp' 'rto' 3 }
    function Read-Current($op,$guid) { $state[$op.kind] }
    function Set-Operation($op,$guid) { $state[$op.kind]=$op.value }
    function Get-AdapterById { 'test' }
    function Restart-NetAdapter { $state.restarts++ }
    function Test-LocalProxy { $false }
    $d=@{action='driver';guid='test';profile='p';gateway='g';preset='stable'}
    $driverFile=Join-Path $TestFolder 'driver_session.json'
    try { Invoke-Task $d; throw 'missing consent' }
    catch { if ($_.Exception.Message -notlike '*重启网卡*') { throw } }
    Assert-Case (!(Test-Path $driverFile) -and $state.restarts -eq 0) 'require restart permission'
    $request=$d.Clone()
    $request.action='maintain'
    $auto=Invoke-Task $request
    Assert-Case ($state.restarts -eq 0 -and $state.nic -eq 11 -and $state.tcp -eq 3) 'automatic never restarts'
    $d.acceptRestart=$true
    $applied=Invoke-Task $d
    Assert-Case ($state.restarts -eq 1 -and ($applied.kinds -join ',') -eq 'nic,power') 'driver-only scope'
    $null=Invoke-Task @{action='restore';snapshot=$auto.snapshot}
    Assert-Case ($state.restarts -eq 1 -and $state.tcp -eq 33 -and $state.nic -eq 1) 'automatic restore isolated'
    for ($i=0; $i -lt 11; $i++) { $null=Save-Backup 'proxy' '' @((New-Op 'fake' 'a' 1)) }
    foreach ($i in 1,2) { $null=Invoke-Task @{action='driveroff';snapshot=$applied.snapshot;acceptRestart=$true} }
    Assert-Case ($state.restarts -eq 2 -and $state.nic -eq 11 -and $state.power -eq 22 -and
        !(Test-Path $driverFile)) 'driver recovery survives rotation and is idempotent'
}
& {
    $admin=$false
    function Get-Network { [pscustomobject]@{medium='Wi-Fi';guid='wifi';gateway='gateway'} }
    $q=@{action='aptrial';op='save';guid='wifi';gateway='gateway';
         origin=@{profile='test';ssid='test';bssid='02:03:04:05:06:07'}}
    $id=(Invoke-Task $q).snapshot
    Assert-Case ($id.EndsWith('-aptrial')) 'ap trial backup'
    try { Invoke-Task $q; throw 'overwritten' }
    catch { if ($_.Exception.Message -notlike '*待恢复*') { throw } }
    for ($i=0; $i -lt 11; $i++) { $null=Save-Backup 'proxy' '' @((New-Op 'fake' 'a' 1)) }
    $saved=Invoke-Task @{action='aptrial';op='load'}
    Assert-Case ($saved.origin.bssid -eq $q.origin.bssid -and $saved.guid -eq 'wifi') 'AP snapshot survives rotation'
    $file=Join-Path $TestFolder 'aptrial_session.json'
    Assert-Case (![IO.File]::ReadAllText($file).Contains($q.origin.bssid)) 'no plaintext AP'
    try { Invoke-Task @{action='aptrial';op='clear';snapshot='bad'}; throw 'wrong token' }
    catch { if ($_.Exception.Message -notlike '*已变化*') { throw } }
    $null=Invoke-Task @{action='aptrial';op='clear';snapshot=$id}
    Assert-Case (!(Test-Path -LiteralPath $file)) 'clear AP snapshot'
}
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
function Get-Plan { New-Op 'nic' 'forbidden' 1; New-Op 'power' 'forbidden' 2; New-Op 'ac' 'one' 11; New-Op 'tcp' 'two' 22 }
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
Assert-Case ($script:map['a-nic'] -eq 100 -and $script:map['b-nic'] -eq 200) 'no automatic adapter changes'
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
