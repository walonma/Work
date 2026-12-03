# 讀取公司 AD 通訊錄（唯讀）。由 Python 以 -EncodedCommand 執行，不受 ExecutionPolicy 限制。
# 參數一律由環境變數傳入：
#   TRF_MODE      probe | users
#   TRF_OUT       輸出 JSON 檔路徑（UTF-8）
#   TRF_AD_SERVER / TRF_AD_USER / TRF_AD_PASS   （選用）電腦未加入網域時，以帳密連線 AD
$ErrorActionPreference = 'Stop'

function Get-Val($props, [string]$name) {
    $v = $props[$name.ToLower()]
    if ($v -ne $null -and $v.Count -gt 0) { return [string]$v[0] }
    return ''
}

function New-Entry([string]$path) {
    if ($env:TRF_AD_SERVER -and $env:TRF_AD_USER) {
        return New-Object System.DirectoryServices.DirectoryEntry("LDAP://$($env:TRF_AD_SERVER)/$path", $env:TRF_AD_USER, $env:TRF_AD_PASS)
    }
    if ($path -eq 'RootDSE') { return New-Object System.DirectoryServices.DirectoryEntry('LDAP://RootDSE') }
    return New-Object System.DirectoryServices.DirectoryEntry("LDAP://$path")
}

$result = [ordered]@{ ok = $false; error = '' }
try {
    $rootDse = New-Entry 'RootDSE'
    $nc  = [string]$rootDse.Properties['defaultNamingContext'][0]
    $cfg = [string]$rootDse.Properties['configurationNamingContext'][0]
    if (-not $nc) { throw '無法取得 AD 網域資訊（defaultNamingContext 為空）' }
    $domain = (($nc -split ',') | ForEach-Object { $_ -replace '^DC=', '' }) -join '.'
    $base = New-Entry $nc

    $s = New-Object System.DirectoryServices.DirectorySearcher($base)
    $s.Filter = '(&(objectCategory=person)(objectClass=user)(!(userAccountControl:1.2.840.113556.1.4.803:=2)))'
    $s.PageSize = 1000
    foreach ($a in @('sAMAccountName','displayName','department','mail','employeeID','employeeNumber','title','userPrincipalName')) {
        [void]$s.PropertiesToLoad.Add($a)
    }
    $users = New-Object System.Collections.ArrayList
    $found = $s.FindAll()
    foreach ($r in $found) {
        $p = $r.Properties
        $name = Get-Val $p 'displayName'
        if (-not $name) { continue }
        [void]$users.Add([ordered]@{
            account        = Get-Val $p 'sAMAccountName'
            name           = $name
            dept           = Get-Val $p 'department'
            email          = Get-Val $p 'mail'
            employeeID     = Get-Val $p 'employeeID'
            employeeNumber = Get-Val $p 'employeeNumber'
            title          = Get-Val $p 'title'
            upn            = Get-Val $p 'userPrincipalName'
        })
    }
    $found.Dispose()
    $result.domain = $domain
    $result.users = $users.ToArray()

    if ($env:TRF_MODE -eq 'probe') {
        # 目前登入者（安裝的人）
        $me = $env:USERNAME
        $result.me = @($users | Where-Object { $_.account -eq $me }) | Select-Object -First 1
        # 地端 Exchange 伺服器（若有）
        $servers = New-Object System.Collections.ArrayList
        try {
            $cs = New-Object System.DirectoryServices.DirectorySearcher((New-Entry $cfg))
            $cs.Filter = '(objectCategory=msExchExchangeServer)'
            [void]$cs.PropertiesToLoad.Add('networkAddress')
            [void]$cs.PropertiesToLoad.Add('name')
            foreach ($r in $cs.FindAll()) {
                $fqdn = ''
                foreach ($na in $r.Properties['networkaddress']) {
                    if ([string]$na -like 'ncacn_ip_tcp:*') { $fqdn = ([string]$na).Substring(13) }
                }
                if (-not $fqdn) { $fqdn = Get-Val $r.Properties 'name' }
                if ($fqdn) { [void]$servers.Add($fqdn) }
            }
        } catch { }
        $result.exchange_servers = $servers.ToArray()
    }
    $result.ok = $true
} catch {
    $result.error = $_.Exception.Message
}

$json = ConvertTo-Json -InputObject $result -Depth 4 -Compress
[System.IO.File]::WriteAllText($env:TRF_OUT, $json, (New-Object System.Text.UTF8Encoding($false)))
