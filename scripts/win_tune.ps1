param([string]$Request, [string]$ReplyId, [string]$OwnerSid)
$ErrorActionPreference = 'Stop'
$WarningPreference = $ProgressPreference = 'SilentlyContinue'
$utf = New-Object System.Text.UTF8Encoding($false)
[Console]::OutputEncoding = $OutputEncoding = $utf
$root = Split-Path $PSScriptRoot -Parent
$folder = Join-Path $root 'data\snapshots'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$sid = $identity.User.Value
$admin = (New-Object Security.Principal.WindowsPrincipal($identity)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
$internet = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings'
$machine = 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Environment'
$winhttp = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Internet Settings\Connections'
$envNames = @('HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','NO_PROXY','FTP_PROXY')

function Get-InterfacePath($guid) {
    'HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces\' + ([guid]$guid).ToString('B')
}

function Get-Network {
    $links = @{}
    foreach ($link in Get-NetIPInterface -AddressFamily IPv4) {
        if ($link.ConnectionState -eq 'Connected') { $links[[int]$link.InterfaceIndex] = $link }
    }
    $routes = @(Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue |
        Where-Object { $links.ContainsKey([int]$_.InterfaceIndex) -and $_.State -ne 'Dead' } |
        Sort-Object @{Expression={ [int]$_.RouteMetric + [int]$links[[int]$_.InterfaceIndex].InterfaceMetric }}, InterfaceIndex)
    if (!$routes.Count) { throw '无活动 IPv4 默认路由' }
    $r = $routes[0]
    $i = [int]$r.InterfaceIndex
    $adapter = Get-NetAdapter -InterfaceIndex $i -IncludeHidden -ErrorAction SilentlyContinue
    $profile = Get-NetConnectionProfile -InterfaceIndex $i -ErrorAction SilentlyContinue | Select-Object -First 1
    $medium = 'Hotspot/Other'
    if ($adapter.HardwareInterface) {
        $phy = [int]$adapter.NdisPhysicalMedium
        if ($phy -in 1,9 -or $adapter.InterfaceType -eq 71) { $medium = 'Wi-Fi' }
        elseif ($phy -eq 14 -or $adapter.InterfaceType -eq 6) { $medium = 'Ethernet' }
    }
    $dns = Get-DnsClientServerAddress -InterfaceIndex $i -AddressFamily IPv4
    $guid = [string]$adapter.InterfaceGuid
    $dhcp = @()
    if ($guid) {
        $reg = Get-ItemProperty -LiteralPath (Get-InterfacePath $guid) -ErrorAction SilentlyContinue
        if ($reg.EnableDHCP) { $dhcp = @($reg.DhcpNameServer -split '[, ]+' | Where-Object {$_}) }
    }
    # A tunnel's next hop is not the physical access point. Keep the active
    # route for traffic and expose a separate, read-only physical route.
    $physical = $null
    if ($medium -eq 'Hotspot/Other') {
        foreach ($candidate in $routes) {
            $idx = [int]$candidate.InterfaceIndex
            if ($idx -eq $i) { continue }
            $nic = Get-NetAdapter -InterfaceIndex $idx -IncludeHidden -ErrorAction SilentlyContinue
            if (!$nic.HardwareInterface -or !$nic.InterfaceGuid) { continue }
            $type = if ($nic.InterfaceType -eq 71 -or [int]$nic.NdisPhysicalMedium -in 1,9) { 'Wi-Fi' }
                    elseif ($nic.InterfaceType -eq 6 -or [int]$nic.NdisPhysicalMedium -eq 14) { 'Ethernet' }
                    else { continue }
            $physical = @{index=$idx;guid=[string]$nic.InterfaceGuid;medium=$type
                alias=$candidate.InterfaceAlias;gateway=$candidate.NextHop}
            break
        }
    }
    [pscustomobject]@{physical=$physical;index=$i; alias=$r.InterfaceAlias; guid=$guid; gateway=$r.NextHop
        metric=([int]$r.RouteMetric + [int]$links[$i].InterfaceMetric); mtu=$links[$i].NlMtu
        medium=$medium; profile=[string]$profile.Name; dns=@($dns.ServerAddresses); dhcp=$dhcp
        hotspot=([string]$profile.Name -match 'hotspot|热点|iphone|个人熱點|androidap' -or $r.NextHop -eq '172.20.10.1')}
}

function Get-AdapterById($guid) {
    $adapters = @(Get-NetAdapter -IncludeHidden | Where-Object { $_.InterfaceGuid -eq $guid })
    if (!$guid -or $adapters.Count -ne 1) { throw '网卡已变化或无法唯一识别' }
    $adapters[0]
}

function Get-Properties($adapter) {
    Get-NetAdapterAdvancedProperty -Name ([WildcardPattern]::Escape($adapter.Name)) -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -eq $adapter.Name }
}

function New-Op($kind, $key, $value) {
    [pscustomobject]@{kind=$kind; key=$key; value=$value}
}

function Get-Goals($medium, $properties, $trace=$null) {
    foreach ($p in $properties) {
        $label = ($p.RegistryKeyword + ' ' + $p.DisplayName) -replace '[\s_*-]', ''
        $entry = @{key=$p.RegistryKeyword;label=$p.DisplayName;current=$p.DisplayValue;result='未匹配安全策略'}
        if ($null -ne $trace) { [void]$trace.Add($entry) }
        $pattern = $null
        $off = '^(已)?(关闭|停用|禁用|關閉|off|disabled?|no|無|无)$'
        if ($medium -eq 'Wi-Fi') {
            if ($label -match 'miracast|wfd|hotspot') { continue }
            if ($label -match 'prefer(red)?.?band|bandprefer|首选频|偏好頻|頻帶喜好|优先频段') {
                $pattern = '(^|[^\d])5\s*g(?!.*(only|仅))'
            } elseif ($label -match 'roam(ing)?(aggress|sens|tendency|indicate|decision)|漫游(主动|灵敏|积极)|漫遊(主動|積極)') {
                $pattern = '^(lowest|最低|最小|low|低)$'
            } elseif ($label -match 'mimopower|mimo省|smps') {
                $pattern = 'no\s*smps|无\s*smps|^disabled?$|^已?禁用$'
            } elseif ($label -match 'powersav|lowpowerenable|省电|省電|节能模式|uapsd') {
                $pattern = $off
            }
        } elseif ($medium -eq 'Ethernet') {
            if ($label -match '^eee|energyefficient|greenethernet|节能以|節能乙|绿色以|advancedeee') {
                $pattern = $off
            } elseif ($label -match '(receive|transmit|rx|tx)buffers|接收缓冲|传输缓冲|发送缓冲|接收緩衝|傳輸緩衝') {
                $entry.result = '驱动未提供安全范围'
                $limit = [int]$p.NumericParameterMaxValue
                $min = [int]$p.NumericParameterMinValue
                $step = [Math]::Max(1,[int]$p.NumericParameterStepValue)
                $goal = [Math]::Min(1024,$limit)
                $goal -= ($goal-$min) % $step
                if (!$limit) {
                    $goal = @($p.ValidRegistryValues | Where-Object {$_ -match '^\d+$' -and [int]$_ -le 1024} |
                        ForEach-Object {[int]$_} | Sort-Object -Descending)[0]
                }
                if ($goal -gt 0 -and $p.RegistryValue[0] -match '^\d+$' -and [int]$p.RegistryValue[0] -ge $goal) { $entry.result = '已达标' }
                if ($goal -gt 0 -and $goal -ge $min -and $p.RegistryValue[0] -match '^\d+$' -and [int]$p.RegistryValue[0] -lt $goal) {
                    $entry.result = '待修改'
                    $entry.target = $goal
                    New-Op 'nic' $p.RegistryKeyword ([string]$goal)
                }
            }
        }
        if (!$pattern) { continue }
        $entry.result = '未提供安全选项'
        for ($j=0; $j -lt $p.ValidDisplayValues.Count; $j++) {
            $text = ($p.ValidDisplayValues[$j] -replace '^\s*\d+[\.\):、]\s*','').Trim()
            if ($label -match 'band|频|頻' -and $text -match 'only|仅|僅|2\.4|不首选|no prefer|6\s*g') { continue }
            if ($text -match $pattern -and $null -ne $p.ValidRegistryValues[$j]) {
                $v = [string]$p.ValidRegistryValues[$j]
                $entry.target = $text
                $entry.result = '已达标'
                if ($p.RegistryValue.Count -ne 1) { $entry.result = '当前值不唯一' }
                if ($p.RegistryValue.Count -eq 1 -and $v -ne $p.RegistryValue[0]) {
                    $entry.result = '待修改'
                    New-Op 'nic' $p.RegistryKeyword $v
                }
                break
            }
        }
    }
}

$wifiSub = [guid]'19cbb8fa-5279-450e-9fac-8a3d5fedd0c1'
$wifiMode = [guid]'12bbebe6-58d6-4636-95bb-3217ef867c1a'

function Initialize-Power {
    if (!('Cnk.Power' -as [type])) {
        Add-Type -Namespace Cnk -Name Power -MemberDefinition '
            [DllImport("powrprof.dll")] public static extern uint PowerGetActiveScheme(IntPtr root,out IntPtr scheme);
            [DllImport("powrprof.dll")] public static extern uint PowerReadACValueIndex(IntPtr root, ref Guid scheme, ref Guid sub, ref Guid setting, out uint index);
            [DllImport("powrprof.dll")] public static extern uint PowerReadDCValueIndex(IntPtr root, ref Guid scheme, ref Guid sub, ref Guid setting, out uint index);
            [DllImport("kernel32.dll")] public static extern IntPtr LocalFree(IntPtr p);'
    }
}

function Get-ActiveScheme {
    Initialize-Power
    $ptr = [IntPtr]::Zero
    if ([Cnk.Power]::PowerGetActiveScheme([IntPtr]::Zero,[ref]$ptr)) { throw '无法读取当前电源方案' }
    try { [Runtime.InteropServices.Marshal]::PtrToStructure($ptr,[type][guid]) }
    finally { [void][Cnk.Power]::LocalFree($ptr) }
}

function Get-WirelessIndex([guid]$scheme,$source) {
    Initialize-Power
    $index = [uint32]0
    if ($source -eq 'ac') {
        $rc = [Cnk.Power]::PowerReadACValueIndex([IntPtr]::Zero,[ref]$scheme,[ref]$wifiSub,[ref]$wifiMode,[ref]$index)
    } else {
        $rc = [Cnk.Power]::PowerReadDCValueIndex([IntPtr]::Zero,[ref]$scheme,[ref]$wifiSub,[ref]$wifiMode,[ref]$index)
    }
    if ($rc -or $index -gt 3) { throw "无法读取无线电源模式 $source" }
    [int]$index
}

function Get-Plan($net, $preset, $trace=$null, $automatic=$false) {
    if ($preset -notin 'balanced','stable','game') { throw '未知预设' }
    if ($automatic -and $net.medium -eq 'Hotspot/Other') { return }
    if (!$automatic -and $net.medium -ne 'Hotspot/Other') {
        $adapter = Get-AdapterById $net.guid
        $props = @(Get-Properties $adapter)
        foreach ($op in Get-Goals $net.medium $props $trace) {
            if ($preset -eq 'balanced' -and $net.medium -eq 'Wi-Fi') {
                $prop = $props | Where-Object RegistryKeyword -eq $op.key
                if (($op.key + $prop.DisplayName) -match 'roam|漫游|漫遊|band|频带|頻帶') {
                    if ($null -ne $trace) { foreach ($item in $trace) { if ($item.key -eq $op.key) { $item.result = '均衡模式保留原值' } } }
                    continue
                }
            }
            $op
        }
        if ($net.medium -eq 'Wi-Fi') {
            $pm = Get-NetAdapterPowerManagement -Name ([WildcardPattern]::Escape($adapter.Name)) -ErrorAction SilentlyContinue
            if ($pm.SelectiveSuspend -eq 'Enabled') { New-Op 'power' 'SelectiveSuspend' 'Disabled' }
        }
    }
    if ($net.medium -eq 'Wi-Fi') {
        try {
            $scheme = Get-ActiveScheme
            foreach ($source in 'ac','dc') {
                try {
                    if ((Get-WirelessIndex $scheme $source) -gt 0) { New-Op $source ($scheme.ToString()) 0 }
                } catch { Write-Verbose "不支持 $source 无线电源策略" }
            }
        } catch { Write-Verbose '不支持无线电源策略' }
    }
    $rto = (Get-NetTCPSetting -SettingName Internet).InitialRto
    if ($rto -and $rto -ne 1000) { New-Op 'tcp' 'InitialRto' 1000 }
    if ($preset -eq 'game' -and $net.guid) {
        foreach ($key in 'TCPNoDelay','TcpAckFrequency') {
            New-Op 'game' $key @{type='DWord'; data=1}
        }
    }
}

function Get-ProxyPlan($shallow) {
    New-Op 'user' 'ProxyEnable' @{type='DWord';data=0}
    if ($shallow) { return }
    foreach ($name in 'ProxyServer','ProxyOverride','AutoConfigURL') { New-Op 'user' $name $null }
    foreach ($name in $envNames) {
        New-Op 'userEnv' $name $null
        New-Op 'machineEnv' $name $null
    }
    New-Op 'http' 'WinHttpSettings' $null
}

function Get-KeyPath($op, $guid) {
    switch ($op.kind) {
        'user' { if ($op.key -in 'ProxyEnable','ProxyServer','ProxyOverride','AutoConfigURL') { return $internet } }
        'userEnv' { if ($op.key -in $envNames) { return 'HKCU:\Environment' } }
        'machineEnv' { if ($op.key -in $envNames) { return $machine } }
        'http' { if ($op.key -eq 'WinHttpSettings') { return $winhttp } }
        'game' { if ($op.key -in 'TCPNoDelay','TcpAckFrequency') { return Get-InterfacePath $guid } }
    }
    throw '未知注册表设置'
}

function Read-Current($op, $guid) {
    $name = $op.key
    switch ($op.kind) {
        'shortcut' {
            $path = Get-ShortcutPath $name
            if (!(Test-Path -LiteralPath $path)) { return $null }
            $link = (New-Object -ComObject WScript.Shell).CreateShortcut($path)
            if ($link.TargetPath -ne (Join-Path $root $name)) { throw '桌面链接已被替换' }
            return [Convert]::ToBase64String([IO.File]::ReadAllBytes($path))
        }
        'nic' {
            $prop = @(Get-Properties (Get-AdapterById $guid) | Where-Object RegistryKeyword -eq $name)
            if ($prop.Count -ne 1 -or !$prop[0].RegistryValue.Count) { throw "无法备份驱动参数 $name" }
            return ,@($prop[0].RegistryValue)
        }
        {$_ -in 'ac','dc'} { return Get-WirelessIndex ([guid]$name) $op.kind }
        'power' {
            $a = Get-AdapterById $guid
            $state = (Get-NetAdapterPowerManagement -Name ([WildcardPattern]::Escape($a.Name))).SelectiveSuspend
            if ($state -notin 'Enabled','Disabled') { throw '不支持选择性暂停' }
            return [string]$state
        }
        'tcp' {
            $rto = (Get-NetTCPSetting -SettingName Internet).InitialRto
            if (!$rto) { throw '无法备份 TCP' }
            return [int]$rto
        }
        'dns' {
            $idx = (Get-AdapterById $guid).ifIndex
            $dns = Get-DnsClientServerAddress -InterfaceIndex $idx -AddressFamily IPv4
            $static = (Get-ItemProperty -LiteralPath (Get-InterfacePath $guid)).NameServer
            if ($static -and !$dns.ServerAddresses.Count) { throw '无法备份静态 DNS' }
            return @{auto=![bool]$static; servers=@($dns.ServerAddresses)}
        }
        default {
            $reg = Get-Item -LiteralPath (Get-KeyPath $op $guid)
            if ($name -notin $reg.GetValueNames()) { return $null }
            $type = [string]$reg.GetValueKind($name)
            $val = $reg.GetValue($name,$null,'DoNotExpandEnvironmentNames')
            if ($type -eq 'Binary') { $val = [Convert]::ToBase64String($val) }
            return @{type=$type;data=$val}
        }
    }
}

function Set-Operation($op, $guid) {
    $v = $op.value
    $name = $op.key
    switch ($op.kind) {
        'shortcut' {
            $path = Get-ShortcutPath $name
            if ($null -eq $v) {
                if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path }
            } elseif ($v -eq 'new') {
                if (Test-Path -LiteralPath $path) { throw '快捷方式已存在' }
                $link = (New-Object -ComObject WScript.Shell).CreateShortcut($path)
                $link.TargetPath = Join-Path $root $name
                $link.WorkingDirectory = $root
                $link.Save()
            } else {
                [IO.File]::WriteAllBytes($path,[Convert]::FromBase64String($v))
            }
        }
        'nic' {
            $p = Get-Properties (Get-AdapterById $guid) | Where-Object RegistryKeyword -eq $name
            Set-NetAdapterAdvancedProperty -InputObject $p -RegistryValue ([string[]]@($v)) -NoRestart
        }
        {$_ -in 'ac','dc'} {
            $scheme = [guid]$name
            $cfg = "$env:SystemRoot\System32\powercfg.exe"
            $option = if ($op.kind -eq 'ac') { '/setacvalueindex' } else { '/setdcvalueindex' }
            & $cfg $option $scheme $wifiSub $wifiMode ([int]$v) | Out-Null
            if ($LASTEXITCODE -or (Get-WirelessIndex $scheme $op.kind) -ne [int]$v) { throw '无线电源设置失败' }
            if ((Get-ActiveScheme) -eq $scheme) {
                & $cfg /setactive $scheme | Out-Null
                if ($LASTEXITCODE) { throw '电源方案刷新失败' }
            }
        }
        'power' {
            $a = Get-AdapterById $guid
            Set-NetAdapterPowerManagement -Name ([WildcardPattern]::Escape($a.Name)) -SelectiveSuspend $v -NoRestart
        }
        'tcp' {
            & "$env:SystemRoot\System32\netsh.exe" int tcp set global "initialrto=$([int]$v)" | Out-Null
            if ($LASTEXITCODE -or (Get-NetTCPSetting -SettingName Internet).InitialRto -ne [int]$v) { throw 'TCP 设置失败' }
        }
        'dns' {
            $idx = (Get-AdapterById $guid).ifIndex
            $dns = Get-DnsClientServerAddress -InterfaceIndex $idx -AddressFamily IPv4
            if ($v.auto) { Set-DnsClientServerAddress -InputObject $dns -ResetServerAddresses }
            else {
                $servers = @($v.servers | ForEach-Object {
                    $ip = [ipaddress]$_
                    if ($ip.AddressFamily -ne 'InterNetwork') { throw '需要 IPv4 DNS' }
                    $ip.IPAddressToString
                })
                if (!$servers.Count) { throw '空 DNS 列表' }
                Set-DnsClientServerAddress -InputObject $dns -ServerAddresses $servers
            }
        }
        default {
            $path = Get-KeyPath $op $guid
            if ($op.kind -eq 'http' -and $null -eq $v) {
                & "$env:SystemRoot\System32\netsh.exe" winhttp reset proxy | Out-Null
                if ($LASTEXITCODE) { throw 'WinHTTP 重置失败' }
            }
            $reg = Get-Item -LiteralPath $path
            if ($null -eq $v) {
                if ($name -in $reg.GetValueNames()) { Remove-ItemProperty -LiteralPath $path -Name $name }
            } else {
                $data = $v.data
                if ($v.type -eq 'Binary') { $data = [Convert]::FromBase64String($data) }
                New-ItemProperty -LiteralPath $path -Name $name -Value $data -PropertyType $v.type -Force | Out-Null
            }
        }
    }
}

function Get-OpGuid($op,$fallback) {
    if ($op.adapter) { return $op.adapter }
    return $fallback
}

function Send-Refresh($ops,$guid) {
    $restart = @($ops | Where-Object kind -in 'nic','power' | ForEach-Object { Get-OpGuid $_ $guid } | Select-Object -Unique)
    foreach ($id in $restart) {
        Restart-NetAdapter -InputObject (Get-AdapterById $id) -Confirm:$false
    }
    if ('user' -in $ops.kind) {
        if (!('Cnk.CampusNative' -as [type])) {
            Add-Type -Name CampusNative -Namespace Cnk -MemberDefinition '
                [DllImport("wininet.dll")] public static extern bool InternetSetOption(IntPtr h,int o,IntPtr b,int l);
                [DllImport("user32.dll",CharSet=CharSet.Unicode)] public static extern IntPtr SendMessageTimeout(IntPtr h,uint m,IntPtr w,string s,uint f,uint t,out IntPtr r);'
        }
        foreach ($n in 39,37) {
            if (![Cnk.CampusNative]::InternetSetOption([IntPtr]::Zero,$n,[IntPtr]::Zero,0)) { throw 'WinINet 刷新失败' }
        }
        $res = [IntPtr]::Zero
        [void][Cnk.CampusNative]::SendMessageTimeout([IntPtr]65535,26,[IntPtr]::Zero,'Environment',2,1000,[ref]$res)
    }
    if ('http' -in $ops.kind -or 'dns' -in $ops.kind) { Clear-DnsClientCache }
}

function Save-Backup($action,$guid,$ops) {
    Add-Type -AssemblyName System.Security
    $name = (Get-Date -Format 'yyyyMMdd-HHmmss-fffffff') + '-' + $action
    $payload = @{guid=$guid;ops=@($ops);machine=$env:COMPUTERNAME;id=$name} | ConvertTo-Json -Compress -Depth 10
    $cipher = [Security.Cryptography.ProtectedData]::Protect($utf.GetBytes($payload),$null,'CurrentUser')
    $doc = @{version=1; time=(Get-Date -Format o); action=$action; keys=@($ops.key)
        protected=[Convert]::ToBase64String($cipher)} | ConvertTo-Json -Depth 4
    $path = Join-Path $folder ($name + '.json')
    [IO.File]::WriteAllText($path+'.tmp',$doc,$utf)
    [IO.File]::Move($path+'.tmp',$path)
    $null = Read-Backup $name
    Get-ChildItem -LiteralPath $folder -File -Filter '*.json' |
        Where-Object BaseName -Match '^\d{8}-\d{6}-\d{7}-(tune|proxy|fuse|dns|links|smart|game|driver|rollback|cc|qos|calm|aptrial)$' |
        Sort-Object Name -Descending | Select-Object -Skip 10 | ForEach-Object {Remove-Item -LiteralPath $_.FullName}
    $name
}

function Read-Backup($name,$embedded=$null) {
    if ($name -notmatch '^\d{8}-\d{6}-\d{7}-(tune|proxy|fuse|dns|links|smart|game|driver|rollback|cc|qos|calm|aptrial)$') { throw '快照名无效' }
    Add-Type -AssemblyName System.Security
    if (!$embedded) {
        $doc = [IO.File]::ReadAllText((Join-Path $folder ($name+'.json')),$utf) | ConvertFrom-Json
        $embedded = $doc.protected
    }
    $bytes = [Security.Cryptography.ProtectedData]::Unprotect([Convert]::FromBase64String($embedded),$null,'CurrentUser')
    $backup = $utf.GetString($bytes) | ConvertFrom-Json
    if (!$backup.ops.Count -or $backup.machine -ne $env:COMPUTERNAME) { throw '非本机快照' }
    if ($backup.id -and $backup.id -ne $name) { throw '快照标识不匹配' }
    $backup
}

function Save-Session($path,$name) {
    # Keep a separate encrypted copy so normal history rotation cannot evict it.
    $doc = [IO.File]::ReadAllText((Join-Path $folder ($name+'.json')),$utf) | ConvertFrom-Json
    $json = @{version=1;snapshot=$name;protected=$doc.protected} | ConvertTo-Json -Compress
    $temp = $path + '.' + [guid]::NewGuid().ToString('N')
    try {
        [IO.File]::WriteAllText($temp,$json,$utf)
        $check = [IO.File]::ReadAllText($temp,$utf) | ConvertFrom-Json
        $null = Read-Backup $check.snapshot $check.protected
        [IO.File]::Move($temp,$path)
    } finally { if (Test-Path -LiteralPath $temp) { Remove-Item -LiteralPath $temp } }
}

function Write-AtomicSession($path,$text) {
    $temp = $path + '.' + [guid]::NewGuid().ToString('N')
    try {
        [IO.File]::WriteAllText($temp,$text,$utf)
        if ([IO.File]::Exists($path)) {
            [IO.File]::Replace($temp,$path,($temp+'.bak'))
            [IO.File]::Delete($temp+'.bak')
        } else { [IO.File]::Move($temp,$path) }
    } finally { [IO.File]::Delete($temp) }
}

function Merge-Baseline($path,$previous,$name,$guid,$undo) {
    # Keep the first value of each setting, including the adapter it belongs to.
    $all = @()
    $id = $name
    if ($previous) {
        $saved = $previous | ConvertFrom-Json
        $id = $saved.snapshot
        $first = Read-Backup $id $saved.protected
        foreach ($op in $first.ops) {
            if (!$op.adapter) { $op | Add-Member -NotePropertyName adapter -NotePropertyValue $first.guid -Force }
            $all += $op
        }
    }
    foreach ($op in $undo) {
        $scoped = $op.kind -in 'nic','power','dns'
        $known = @($all | Where-Object {
            $_.kind -eq $op.kind -and $_.key -eq $op.key -and (!$scoped -or $_.adapter -eq $guid)
        })
        if (!$known.Count) { $all += $op }
    }
    $payload = @{id=$id;machine=$env:COMPUTERNAME;guid=$guid;ops=$all} | ConvertTo-Json -Depth 12 -Compress
    $cipher = [Security.Cryptography.ProtectedData]::Protect($utf.GetBytes($payload),$null,'CurrentUser')
    $encoded = [Convert]::ToBase64String($cipher)
    $null = Read-Backup $id $encoded
    $needsAdmin = @($all | Where-Object kind -ne 'user').Count -gt 0
    $json = @{version=2;snapshot=$id;protected=$encoded;needsAdmin=$needsAdmin} | ConvertTo-Json -Compress
    Write-AtomicSession $path $json
}

function Test-LocalProxy($expected) {
    if (!$expected -or $expected -notmatch '^(http://)?(127\.0\.0\.1|localhost|\[::1\]):\d{1,5}$') { return $false }
    $p = Get-ItemProperty -LiteralPath $internet
    return ($p.ProxyEnable -and $p.ProxyServer -ceq $expected -and !$p.AutoConfigURL)
}

function Invoke-Change($q) {
    $action = $q.action
    $guid = ''
    $incremental = $action -in 'maintain','protect'
    $opening = $action -in 'smart','game','driver'
    $closing = $action -in 'restore','gameoff','driveroff'
    $kind = if ($action -in 'driver','driveroff') { 'driver' } elseif ($action -in 'game','gameoff') { 'game' } else { 'smart' }
    $session = Join-Path (Split-Path $folder -Parent) ($kind + '_session.json')
    $exists = Test-Path -LiteralPath $session
    if (($opening -and $exists) -or ($closing -and !$exists)) {
        return @{changed=@();active=$exists}
    }
    if ($action -in 'tune','dns','smart','game','maintain','driver') {
        $net = Get-Network
        $guid = $net.guid
        if (!$guid -or $guid -ne $q.guid -or $net.profile -ne $q.profile -or $net.gateway -ne $q.gateway) { throw '活动网卡已变化，请重新执行' }
    }
    switch ($action) {
        {$_ -in 'smart','maintain'} {
            if ($q.preset -notin 'stable','balanced') { throw '智能方案无效' }
            $ops = @(
                if (Test-LocalProxy $q.expected) { Get-ProxyPlan $true }
                if (!$q.dnsOnly) {
                    Get-Plan $net $q.preset $null $true | Where-Object kind -in 'ac','dc','tcp'
                }
                if ($q.servers.Count -and $net.medium -ne 'Hotspot/Other') {
                    if (($net.dns -join ',') -ne ($q.previousDns -join ',')) { throw '网络解析设置已变化，请重新检测' }
                    New-Op 'dns' 'IPv4' @{auto=$false;servers=$q.servers}
                }
            )
        }
        'game' {
            $ops = @(foreach ($key in 'TCPNoDelay','TcpAckFrequency') {
                New-Op 'game' $key @{type='DWord';data=1}
            })
        }
        'driver' {
            if ($net.medium -notin 'Wi-Fi','Ethernet') { throw '请先连接实体网卡' }
            $ops = @(Get-Plan $net 'stable' | Where-Object kind -in 'nic','power')
        }
        {$_ -in 'restore','gameoff','driveroff'} {
            $saved = [IO.File]::ReadAllText($session,$utf) | ConvertFrom-Json
            if ($saved.snapshot -ne $q.snapshot -or !$saved.snapshot.EndsWith('-'+$kind)) { throw '恢复记录已变化，请刷新' }
            $backup = Read-Backup $saved.snapshot $saved.protected
            $guid = $backup.guid
            $ops = @($backup.ops)
            if (!$admin -and $q.userOnly -and @($ops | Where-Object {
                $_.kind -ne 'user' -or $_.key -ne 'ProxyEnable'
            }).Count) { throw '此恢复记录需管理员权限' }
            [array]::Reverse($ops)
        }
        'links' {
            $ops = @(foreach ($file in $files) {
                if (!(Test-Path -LiteralPath (Get-ShortcutPath $file))) { New-Op 'shortcut' $file 'new' }
            })
        }
        'rollback' {
            if ($q.name -match '-(cc|qos|calm|driver|aptrial)$') { throw '请使用对应的专用恢复命令' }
            $backup = Read-Backup $q.name
            $guid = $backup.guid
            $ops = @($backup.ops)
        }
        'tune' { $ops = @(Get-Plan $net $q.preset) }
        'dns' {
            $ops = @(New-Op 'dns' 'IPv4' @{auto=$q.auto;servers=$q.servers})
        }
        'proxy' { $ops = @(Get-ProxyPlan $false) }
        {$_ -in 'fuse','protect'} {
            if (!(Test-LocalProxy $q.expected)) { throw '代理已变化' }
            $ops = @(Get-ProxyPlan $true)
        }
        default { throw '未知操作' }
    }
    if (!$ops.Count) { return @{changed=@(); message='无可用或待修改项'} }
    if (@($ops | Where-Object kind -in 'nic','power').Count) {
        if ($action -in 'smart','maintain','protect','fuse') { throw '自动模式禁止更改驱动' }
        if ($action -in 'driver','driveroff','tune' -and $q.acceptRestart -ne $true) {
            throw '修改驱动可能短暂断网，请先确认允许重启网卡'
        }
    }
    $undo = @(foreach ($op in $ops) {
        $target = Get-OpGuid $op $guid
        $undoOp = New-Op $op.kind $op.key (Read-Current $op $target)
        $undoOp | Add-Member -NotePropertyName adapter -NotePropertyValue $target
        $undoOp
    })
    $tag = if ($closing) { 'rollback' } elseif ($incremental) { 'smart' } else { $action }
    $name = Save-Backup $tag $guid $undo
    if ($opening) { Save-Session $session $name }
    if ($incremental) {
        $prior = if ($exists) { [IO.File]::ReadAllText($session,$utf) } else { $null }
        Merge-Baseline $session $prior $name $guid $undo
    }
    $timings = @()
    $attempted = 0
    try {
        foreach ($op in $ops) {
            if ($action -in 'fuse','smart','protect','maintain' -and $op.kind -eq 'user' -and !(Test-LocalProxy $q.expected)) { throw '代理已变化' }
            $attempted++
            $watch = [Diagnostics.Stopwatch]::StartNew()
            Set-Operation $op (Get-OpGuid $op $guid)
            $timings += @{kind=$op.kind;key=$op.key;elapsed_ms=$watch.ElapsedMilliseconds;ok=$true}
        }
        Send-Refresh $ops $guid
        if ($closing) { [IO.File]::Delete($session) }
    } catch {
        $err = $_.Exception.Message
        $failures = @()
        for ($k=$attempted-1; $k -ge 0; $k--) {
            try { Set-Operation $undo[$k] (Get-OpGuid $undo[$k] $guid) } catch { $failures += $undo[$k].key }
        }
        if ($attempted) { try { Send-Refresh $ops $guid } catch { $failures += 'refresh' } }
        if ($opening -and !$failures.Count) { [IO.File]::Delete($session) }
        if ($incremental -and !$failures.Count) {
            if ($prior) { Write-AtomicSession $session $prior } else { [IO.File]::Delete($session) }
        }
        throw "操作失败 $err，已尝试恢复，恢复失败项 [$failures]，快照 $name"
    }
    @{snapshot=$name; changed=@($ops.key); kinds=@($ops.kind);items=$timings}
}

function Get-Activity {
    $rate = @()
    try {
        $a = @(Get-NetAdapterStatistics)
        $timer = [Diagnostics.Stopwatch]::StartNew()
        Start-Sleep -Milliseconds 800
        $b = @(Get-NetAdapterStatistics)
        $seconds = $timer.Elapsed.TotalSeconds
        $rate = @(foreach ($item in $b) {
            $old = $a | Where-Object Name -eq $item.Name
            if ($old -and $item.ReceivedBytes -ge $old.ReceivedBytes -and $item.SentBytes -ge $old.SentBytes) {
                @{adapter=$item.Name; downKiBs=[Math]::Round(($item.ReceivedBytes-$old.ReceivedBytes)/1024/$seconds,1)
                  upKiBs=[Math]::Round(($item.SentBytes-$old.SentBytes)/1024/$seconds,1)}
            }
        })
    } catch { $rate = @() }
    $groups = @(Get-NetTCPConnection -State Established -ErrorAction SilentlyContinue |
        Group-Object OwningProcess | Sort-Object Count -Descending | Select-Object -First 10 |
        ForEach-Object {
            $proc = Get-Process -Id ([int]$_.Name) -ErrorAction SilentlyContinue
            @{pid=$_.Name; process=$proc.ProcessName; connections=$_.Count}
        })
    $svc = Get-CimInstance Win32_Service -Filter "Name='DoSvc'" -ErrorAction SilentlyContinue
    try {
        $jobs = @(Get-DeliveryOptimizationStatus -ErrorAction Stop |
            Select-Object Status,FileSize,TotalBytesDownloaded,BytesFromPeers,BytesToPeers)
    } catch { $jobs = '不可读取传递优化统计' }
    @{adapters=$rate; tcp=$groups; note='连接数不代表流量。使用 activity --live 查看资源监视器的网络页。'; DoSvc=$svc.State; servicePid=$svc.ProcessId; downloads=$jobs}
}

$files = @('Start-CampusNetKit.vbs')
function Get-ShortcutPath($name) {
    if ($name -eq 'Start-CampusNetKit.vbs' -or $name -in $files) {
        return Join-Path ([Environment]::GetFolderPath('DesktopDirectory')) 'CampusNetKit 一键网络加速.lnk'
    }
    if ($name -notin 'Start-CampusNetKit.bat','Start-KeepAlive.vbs','Stop-KeepAlive.bat') { throw '未知快捷方式' }
    Join-Path ([Environment]::GetFolderPath('DesktopDirectory')) ("CampusNetKit - " + $name + '.lnk')
}

# Special operations share the change lock and DPAPI format. Never replay their
# history without the live ownership record, even when a snapshot survives.
function Read-Special($path,$kind) {
    if (!(Test-Path -LiteralPath $path)) { return }
    $doc = [IO.File]::ReadAllText($path,$utf) | ConvertFrom-Json
    if (!$doc.protected -or !$doc.snapshot.EndsWith('-'+$kind)) { throw '恢复记录无效，未修改系统' }
    $backup = Read-Backup $doc.snapshot $doc.protected
    if ($backup.id -ne $doc.snapshot -or $backup.ops.Count -ne 1 -or $backup.ops[0].kind -ne $kind) {
        throw '基线类型不符，未修改系统'
    }
    $backup
}

function Update-Special($path,$backup) {
    $json = $backup | ConvertTo-Json -Depth 10 -Compress
    $raw = [Security.Cryptography.ProtectedData]::Protect($utf.GetBytes($json),$null,'CurrentUser')
    $encoded = [Convert]::ToBase64String($raw)
    $null = Read-Backup $backup.id $encoded
    Write-AtomicSession $path (@{version=1;snapshot=$backup.id;protected=$encoded} | ConvertTo-Json -Compress)
}

function Get-CampusQos {
    Get-NetQosPolicy -ErrorAction Stop | Where-Object { $_.Name -eq 'CampusNetKit-WMM' }
}

function Get-PolicyStamp($item) {
    # Include stable CIM fields (identity, template, selectors and actions).
    $values = [ordered]@{}
    foreach ($prop in ($item.CimInstanceProperties | Sort-Object Name)) {
        $values[$prop.Name] = $prop.Value
    }
    if (!$item.InstanceID -or !$values.Count) { throw '无法核验策略身份，已停止' }
    $hash = [Security.Cryptography.SHA256]::Create()
    try {
        $bytes = $utf.GetBytes(($values | ConvertTo-Json -Depth 6 -Compress))
        [Convert]::ToBase64String($hash.ComputeHash($bytes))
    } finally { $hash.Dispose() }
}

function Get-QosSummary($item) {
    if (!$item) { return @{present=$false} }
    @{present=$true;name=$item.Name;dscp=[int]$item.DSCPAction;priority=[int]$item.PriorityValue8021Action;profile=[string]$item.NetworkProfile}
}

function Invoke-Qos($q) {
    $name = 'CampusNetKit-WMM'
    $path = Join-Path (Split-Path $folder -Parent) 'qos_session.json'
    $policies = @(Get-CampusQos)
    if ($q.op -eq 'status') {
        return @{policies=@(foreach ($p in $policies) { Get-QosSummary $p }); congestion=[string](Get-NetTCPSetting -SettingName Internet).CongestionProvider}
    }
    if (!$admin -or $q.op -notin 'apply','remove') { throw '需要管理员权限和有效的 QoS 操作' }
    if ($policies.Count -gt 1) { throw '存在多个同名策略，已停止' }
    $item = $policies[0]
    $before = Get-QosSummary $item
    $record = Read-Special $path 'qos'
    $result = 'unchanged'
    if ($item) {
        if (!$record) {
            if ($q.op -eq 'apply') {
                $null = Save-Backup 'qos' '' @((New-Op 'qos' $name $before))
            }
            return @{before=$before;after=$before;result='conflict';message='同名策略没有本工具的创建记录，已保留原策略。'}
        }
        $saved = $record.ops[0]
        if ($saved.key -cne $name -or $saved.value.present -ne $false -or
            !$saved.value.stamp -or $saved.value.stamp -cne (Get-PolicyStamp $item)) {
            return @{before=$before;after=$before;result='conflict';message='策略已变化或归属不明，未覆盖或删除。'}
        }
    }
    if ($q.op -eq 'remove') {
        if ($item) {
            $null = Save-Backup 'qos' '' @((New-Op 'qos' $name $before))
            $check = @(Get-CampusQos)
            if ($check.Count -ne 1 -or (Get-PolicyStamp $check[0]) -cne $saved.value.stamp) { throw '策略已变更，请重新检查' }
            Remove-NetQosPolicy -InputObject $check[0] -Confirm:$false -ErrorAction Stop
            if (@(Get-CampusQos).Count) { throw '未能确认策略已删除，保留恢复记录' }
            $result = 'removed'
        }
        if ($record) { [IO.File]::Delete($path) }
        $message = if ($item) { '已移除本工具创建的 QoS 策略并核验结果。' } else { '没有需要移除的本工具策略。' }
        return @{before=$before;after=@{present=$false};result=$result;message=$message}
    }
    if ($item) { return @{before=$before;after=$before;result=$result;message='本工具的 QoS 策略已存在，无需重复创建。'} }
    if ($record) { throw '原策略已不存在，请先执行 qos --remove 核销记录' }
    $id = Save-Backup 'qos' '' @((New-Op 'qos' $name $before))
    Save-Session $path $id
    $record = Read-Special $path 'qos'
    $created = $stamp = $null
    try {
        $created = New-NetQosPolicy -Name $name -Default -DSCPAction 46 -PriorityValue8021Action 6 -NetworkProfile All -ErrorAction Stop
        $current = @(Get-CampusQos)
        if (!$created -or $current.Count -ne 1 -or $current[0].InstanceID -cne $created.InstanceID) {
            throw '新策略身份回读不一致'
        }
        $stamp = Get-PolicyStamp $created
        if ($stamp -cne (Get-PolicyStamp $current[0]) -or $current[0].DSCPAction -ne 46 -or
            $current[0].PriorityValue8021Action -ne 6 -or [string]$current[0].NetworkProfile -ne 'All') {
            throw '新策略回读不一致'
        }
        $record.ops[0].value | Add-Member -NotePropertyName stamp -NotePropertyValue $stamp
        Update-Special $path $record
    } catch {
        $problem = $_.Exception.Message
        $remaining = @(Get-CampusQos)
        if ($created -and $stamp -and $remaining.Count -eq 1 -and (Get-PolicyStamp $remaining[0]) -ceq $stamp) {
            Remove-NetQosPolicy -InputObject $remaining[0] -Confirm:$false -ErrorAction Stop
        }
        if (!@(Get-CampusQos).Count) { [IO.File]::Delete($path) }
        throw "创建或核验失败，请用 qos 检查策略。$problem"
    }
    @{before=$before;after=(Get-QosSummary $current[0]);result='created';message='已创建并核验本机 QoS 标记策略。可用 qos --remove 撤销。'}
}

function Get-InternetProvider {
    ([string](Get-NetTCPSetting -SettingName Internet -ErrorAction Stop).CongestionProvider).ToUpperInvariant()
}

function Set-InternetProvider($value) {
    try {
        Set-NetTCPSetting -SettingName Internet -CongestionProvider $value -ErrorAction Stop
    } catch {
        & "$env:SystemRoot\System32\netsh.exe" int tcp set supplemental template=internet "congestionprovider=$($value.ToLowerInvariant())" | Out-Null
        if ($LASTEXITCODE) { throw "系统不支持设置 $value" }
    }
    if ((Get-InternetProvider) -ne $value) { throw '拥塞控制回读失败，保留基线供重试' }
}

function Invoke-CC($q) {
    $old = Get-InternetProvider
    if ($q.op -eq 'status') {
        return @{internet=$old;templates=@(Get-NetTCPSetting | Where-Object SettingName -ne 'Automatic' |
            ForEach-Object { @{name=$_.SettingName;provider=[string]$_.CongestionProvider} })}
    }
    if (!$admin -or $q.op -notin 'set','restore') { throw '需要管理员权限和有效的 TCP 操作' }
    $dir = Split-Path $folder -Parent
    $path = Join-Path $dir 'cc_session.json'
    $legacy = Join-Path $dir 'cc_previous.json'
    $record = Read-Special $path 'cc'
    $previous = $old
    if ($record) {
        if ($record.ops[0].key -cne 'Internet') { throw 'TCP 基线不匹配' }
        $previous = $record.ops[0].value
    }
    elseif (Test-Path -LiteralPath $legacy) {
        $previous = ([string]([IO.File]::ReadAllText($legacy,$utf) | ConvertFrom-Json).previous).ToUpperInvariant()
    } elseif ($q.op -eq 'restore') {
        return @{before=$old;after=$old;result='unchanged';message='没有待恢复的 TCP 基线。'}
    }
    $target = if ($q.op -eq 'restore') { $previous } else { ([string]$q.provider).ToUpperInvariant() }
    if ($q.op -eq 'set' -and $target -notin 'CTCP','CUBIC') { throw '只允许 CTCP 或 CUBIC' }
    $allowed = 'CTCP','CUBIC','NEWRENO','DCTCP','DEFAULT','NONE'
    if ($previous -notin $allowed -or $old -notin $allowed) { throw '无法确认原算法可恢复，未修改设置' }
    $result = 'unchanged'
    if ($old -ne $target) {
        $id = Save-Backup 'cc' '' @((New-Op 'cc' 'Internet' $old))
        if (!$record) {
            if ($previous -ne $old) { $id = Save-Backup 'cc' '' @((New-Op 'cc' 'Internet' $previous)) }
            Save-Session $path $id
        }
        try {
            Set-InternetProvider $target
        } catch {
            $reason = $_.Exception.Message
            if ((Get-InternetProvider) -ne $old) {
                try { Set-InternetProvider $old }
                catch { throw '算法切换和自动回退均未确认，请保留基线并重试 cc --restore' }
            }
            if (!$record -and $q.op -eq 'set') { [IO.File]::Delete($path) }
            throw $reason
        }
        $result = 'changed'
    }
    if ($q.op -eq 'restore') {
        if (Test-Path -LiteralPath $legacy) { [IO.File]::Delete($legacy) }
        [IO.File]::Delete($path)
    }
    @{before=$old;after=$target;result=$result;message="Internet 拥塞控制 $old → $target。"}
}

function Initialize-WifiProfiles {
    if ('Cnk.Profiles' -as [type]) { return }
    Add-Type -ReferencedAssemblies 'System.dll','System.Xml.dll' -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.ComponentModel;
using System.Xml;
namespace Cnk {
    public static class Profiles {
        [DllImport("wlanapi.dll")] static extern int WlanOpenHandle(int v, IntPtr reserved, out int negotiated, out IntPtr h);
        [DllImport("wlanapi.dll")] static extern int WlanCloseHandle(IntPtr h, IntPtr reserved);
        [DllImport("wlanapi.dll")] static extern void WlanFreeMemory(IntPtr ptr);
        [DllImport("wlanapi.dll")] static extern int WlanGetProfileList(IntPtr h, ref Guid id, IntPtr reserved, out IntPtr list);
        [DllImport("wlanapi.dll", CharSet=CharSet.Unicode, ExactSpelling=true)]
        static extern int WlanGetProfile(IntPtr h, ref Guid id, string name, IntPtr reserved, out IntPtr xml, ref int flags, out int access);
        [DllImport("wlanapi.dll")] static extern int WlanQueryInterface(IntPtr h, ref Guid id, int op, IntPtr reserved, out int size, out IntPtr data, IntPtr type);
        static void Check(int e) { if (e != 0) throw new Win32Exception(e); }

        public static Dictionary<string,string> Read(Guid id, out string current) {
            IntPtr h, list, raw;
            int version, size;
            IntPtr z = IntPtr.Zero;
            current = "";
            var modes = new Dictionary<string,string>(StringComparer.Ordinal);
            Check(WlanOpenHandle(2,z,out version,out h));
            try {
                int rc = WlanQueryInterface(h, ref id, 7, z, out size, out raw, z);
                if (rc == 0) {
                    try {
                        if (size >= 520 && Marshal.ReadInt32(raw) == 1)
                            current = Marshal.PtrToStringUni(IntPtr.Add(raw,8));
                    } finally { WlanFreeMemory(raw); }
                }
                Check(WlanGetProfileList(h,ref id,z,out list));
                try {
                    int count = Marshal.ReadInt32(list);
                    for (int i=0;i<count;i++) {
                        // WLAN_PROFILE_INFO: WCHAR[256], DWORD flags. Skip Group Policy.
                        IntPtr item = IntPtr.Add(list,8+516*i);
                        if ((Marshal.ReadInt32(item,512)&1)!=0) continue;
                        string name = Marshal.PtrToStringUni(item);
                        int flags=0, access;
                        Check(WlanGetProfile(h,ref id,name,z,out raw,ref flags,out access));
                        try {
                            var doc = new XmlDocument();
                            doc.XmlResolver = null;
                            doc.LoadXml(Marshal.PtrToStringUni(raw));
                            XmlNode node = doc.SelectSingleNode("/*/*[local-name()='connectionMode']");
                            if (node!=null) modes.Add(name,node.InnerText);
                        } finally { WlanFreeMemory(raw); }
                    }
                } finally { WlanFreeMemory(list); }
            } finally { WlanCloseHandle(h,z); }
            return modes;
        }
    }
}
'@
}

function Get-WifiProfiles([guid]$guid) {
    Initialize-WifiProfiles
    $current = ''
    $modes = [Cnk.Profiles]::Read($guid,[ref]$current)
    @{current=$current;modes=$modes}
}

function Set-WifiMode($guid,$name,$mode) {
    $alias = (Get-AdapterById $guid).Name
    if (!$name -or !$alias -or $name -match '[*?"\r\n]' -or $alias -match '[*?"\r\n]' -or $mode -notin 'auto','manual') {
        throw '无线配置名称不适用于精确修改'
    }
    & "$env:SystemRoot\System32\netsh.exe" wlan set profileparameter "name=$name" "interface=$alias" "connectionmode=$mode" | Out-Null
    if ($LASTEXITCODE) { throw '系统拒绝更改无线连接模式' }
}

function Invoke-Calm($q) {
    $path = Join-Path (Split-Path $folder -Parent) 'calm_session.json'
    $record = Read-Special $path 'calm'
    if ($q.op -eq 'restore') {
        if (!$record) { return @{changed=@();message='没有待恢复的 Wi-Fi 自动连接记录。'} }
        $guid = $record.guid
        $wifi = Get-WifiProfiles $guid
        $names = @($record.ops[0].value | Where-Object { $wifi.modes[$_] -eq 'manual' })
        $mode = 'auto'
        $prior = 'manual'
    } elseif ($q.op -eq 'apply') {
        $net = Get-Network
        if ($net.medium -ne 'Wi-Fi' -or !$net.guid) { return @{changed=@();message='防自动跳网仅 Wi-Fi 可用。当前默认接口不是无线网卡。'} }
        if ($record) { return @{changed=@();message='已有防跳网记录，请先恢复其它 Wi-Fi 自动连接。'} }
        $guid = $net.guid
        $wifi = Get-WifiProfiles $guid
        if (!$wifi.current) { throw '无法确认当前 Wi-Fi，请检查位置访问权限和连接状态' }
        $names = @($wifi.modes.Keys | Where-Object { $_ -cne $wifi.current -and $wifi.modes[$_] -eq 'auto' })
        $mode = 'manual'
        $prior = 'auto'
    } else { throw '未知无线操作' }
    $done = @()
    $failed = 0
    if ($names.Count) {
        $id = Save-Backup 'calm' $guid @((New-Op 'calm' $prior $names))
        if (!$record) {
            $record = Read-Backup $id
        }
        foreach ($name in $names) {
            $live = Get-WifiProfiles $guid
            if ($live.modes[$name] -ne $prior) { continue }
            if ($mode -eq 'manual' -and ($live.current -cne $wifi.current -or (Get-Network).guid -ne $guid)) {
                $failed++
                break
            }
            if ($mode -eq 'manual') {
                # On interruption retain only verified changes and the one in flight.
                $record.ops[0].value = @($done) + @($name)
                Update-Special $path $record
            }
            try { Set-WifiMode $guid $name $mode } catch { $failed++ }
            # Trust readback, including when the setter failed after committing.
            $after = Get-WifiProfiles $guid
            if ($after.modes[$name] -eq $mode) { $done += $name }
            elseif ($after.modes[$name] -eq $prior) { $failed++ }
        }
    }
    if ($mode -eq 'manual') {
        if ($done.Count) {
            $record.ops[0].value = $done
            Update-Special $path $record
        } elseif ($record) { [IO.File]::Delete($path) }
        if ($done.Count -ne $names.Count -and $names.Count) {
            # Replace the provisional snapshot with only verified changes.
            if ($done.Count) {
                $actual = Save-Backup 'calm' $guid @((New-Op 'calm' 'auto' $done))
                $record.id = $actual
                Update-Special $path $record
            }
            [IO.File]::Delete((Join-Path $folder ($id+'.json')))
        }
        $message = "已将 $($done.Count) 个其它 Wi-Fi 改为手动连接。"
    } else {
        $remaining = @()
        if ($names.Count) {
            $final = Get-WifiProfiles $guid
            $remaining = @($names | Where-Object { $final.modes[$_] -eq 'manual' })
        }
        if ($remaining.Count) {
            $record.ops[0].value = $remaining
            Update-Special $path $record
            throw '部分 Wi-Fi 未能恢复，已保留记录，请重试'
        }
        [IO.File]::Delete($path)
        $message = "已恢复 $($done.Count) 个 Wi-Fi 自动连接，已删除或已恢复的配置已跳过。"
    }
    if ($failed -and $mode -eq 'manual') { $message += '部分设置未成功，请检查连接状态和权限。' }
    @{changed=$done;message=$message}
}

# Only the original association is persisted. No profile XML or credentials.
function Invoke-ApTrial($q) {
    $path = Join-Path (Split-Path $folder -Parent) 'aptrial_session.json'
    $prior = Read-Special $path 'aptrial'
    if ($q.op -eq 'save') {
        if ($prior) { throw '已有待恢复的无线接入点快照' }
        $v = $q.origin
        if (!$v.profile -or !$v.ssid -or $v.bssid -notmatch '^([0-9a-f]{2}:){5}[0-9a-f]{2}$') {
            throw '接入点信息不完整'
        }
        $net = Get-Network
        if ($net.medium -ne 'Wi-Fi' -or $net.guid -ne $q.guid -or $net.gateway -ne $q.gateway) {
            throw '当前无线网络已变化'
        }
        $value = @{profile=[string]$v.profile;ssid=[string]$v.ssid;bssid=[string]$v.bssid}
        $id = Save-Backup 'aptrial' $q.guid @((New-Op 'aptrial' 'association' $value))
        Save-Session $path $id
        return @{snapshot=$id}
    }
    if (!$prior) { return @{snapshot=$null} }
    if ($q.op -eq 'load') {
        return @{snapshot=$prior.id;guid=$prior.guid;origin=$prior.ops[0].value}
    }
    if ($q.op -eq 'clear' -and $q.snapshot -eq $prior.id) {
        [IO.File]::Delete($path)
        return @{cleared=$true}
    }
    throw '接入点快照已变化'
}

function Invoke-Task($q) {
    switch ($q.action) {
        'network' { return Get-Network }
        'preview' {
            $net = Get-Network
            if ($q.guid -ne $net.guid) { throw '路由变化' }
            $trace = New-Object System.Collections.ArrayList
            $changes = @(Get-Plan $net $q.preset $trace ([bool]$q.automatic))
            return @{network=$net; changes=$changes; properties=@($trace);rto=(Get-NetTCPSetting -SettingName Internet).InitialRto}
        }
        'activity' { return Get-Activity }
        'qos' { if ($q.op -eq 'status') { return Invoke-Qos $q } }
        'cc' { if ($q.op -eq 'status') { return Invoke-CC $q } }
    }
    if (!$admin -and $q.action -notin 'fuse','links','protect','calm','aptrial') {
        if ($q.action -ne 'restore') { throw '需要管理员权限' }
        $q | Add-Member -NotePropertyName userOnly -NotePropertyValue $true -Force
    }
    [void][IO.Directory]::CreateDirectory($folder)
    $lock = [IO.FileStream]::new((Join-Path $folder 'change.lock'),[IO.FileMode]::OpenOrCreate,
        [IO.FileAccess]::ReadWrite,[IO.FileShare]::None,4096,[IO.FileOptions]::DeleteOnClose)
    try {
        switch ($q.action) {
            'cc' { return Invoke-CC $q }
            'qos' { return Invoke-Qos $q }
            'calm' { return Invoke-Calm $q }
            'aptrial' { return Invoke-ApTrial $q }
            default { return Invoke-Change $q }
        }
    } finally { $lock.Dispose() }
}

if (!$Request) { return }
try {
    $q = $utf.GetString([Convert]::FromBase64String($Request)) | ConvertFrom-Json
    if ($q.appDir) {
        $root = [IO.Path]::GetFullPath($q.appDir)
        $folder = Join-Path $root 'data\snapshots'
        if ($q.entry -and $q.entry -ne 'Start-CampusNetKit.vbs') {
            if ([IO.Path]::GetFileName($q.entry) -ne $q.entry -or $q.entry -notlike '*.exe') { throw '入口名称无效' }
            $files = @($q.entry)
        }
    }
    if ($ReplyId -and $OwnerSid -ne $sid) { throw '请使用原 Windows 账户提权' }
    if ($q.admin -and !$admin -and !$ReplyId) {
        $id = [guid]::NewGuid().ToString('N')
        $out = Join-Path ([IO.Path]::GetTempPath()) ("cnk-$id.json")
        try {
            $params = @('-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',('"'+$PSCommandPath+'"'),$Request,$id,$sid)
            $child = Start-Process -FilePath "$PSHOME\powershell.exe" -ArgumentList $params -WindowStyle Hidden -Verb RunAs -PassThru -Wait
            if ($child.ExitCode -ne 0 -or !(Test-Path -LiteralPath $out)) { throw '提权未完成，请使用同一 Windows 账户' }
            [Console]::WriteLine([IO.File]::ReadAllText($out,$utf))
        } finally {
            if (Test-Path -LiteralPath $out) { Remove-Item -LiteralPath $out }
        }
        return
    }
    $answer = @{ok=$true;data=(Invoke-Task $q)}
} catch {
    $answer = @{ok=$false;error=($_.Exception.Message + ' (PS line ' + $_.InvocationInfo.ScriptLineNumber + ')')}
}
$json = $answer | ConvertTo-Json -Compress -Depth 12
if ($ReplyId) {
    $id = ([guid]$ReplyId).ToString('N')
    $out = Join-Path ([IO.Path]::GetTempPath()) ("cnk-$id.json")
    $stream = [IO.File]::Open($out,'CreateNew','Write','None')
    try { $bytes=$utf.GetBytes($json); $stream.Write($bytes,0,$bytes.Length) } finally { $stream.Dispose() }
} else { [Console]::WriteLine($json) }
