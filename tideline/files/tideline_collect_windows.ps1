# Tideline collector for Windows (read-only: nothing is downloaded or installed).
# Runs as SYSTEM (become runas): the Windows Update Agent refuses its COM API to network logons
# such as an SSH session. Prints one JSON object shaped like the Linux collector's output:
#   Windows Update (source "windows"): every pending update with its KB, classification, MSRC
#     severity, CVEs and support link. Defender definition updates are left out (Defender
#     installs those itself, several times a day) unless -Definitions.
#   winget (source "winget"): machine-wide applications with a newer version in a winget source.
#   reboot_required: Component Based Servicing, Windows Update or the update agent says so.
param(
    [int]$MaxText = 4000,
    [bool]$Winget = $true,
    [bool]$Drivers = $false,
    [bool]$Definitions = $false
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$Severity = @{ critical = 'critical'; important = 'high'; moderate = 'medium'; low = 'low' }
$Classes = @{
    'Security Updates' = 'security'; 'Critical Updates' = 'critical'; 'Updates' = 'update'
    'Update Rollups' = 'rollup'; 'Feature Packs' = 'feature'; 'Service Packs' = 'servicepack'
    'Definition Updates' = 'definition'; 'Drivers' = 'driver'; 'Upgrades' = 'upgrade'
    'Tools' = 'tool'
}

function Epoch($d) {
    if ($null -eq $d) { return $null }
    [int64]([DateTimeOffset]([datetime]$d).ToUniversalTime()).ToUnixTimeSeconds()
}
function Clip($s) {
    if ($null -eq $s) { return $null }
    $s = [string]$s
    if ($s.Length -gt $MaxText) { $s.Substring(0, $MaxText) } else { $s }
}
function Row($source, $name) {
    [ordered]@{
        source = $source; name = $name; arch = ''; installed_version = $null; installed_at = $null
        new_version = $null; repo = $null; summary = $null; security = $false; severity = $null
        advisory_id = $null; advisory_type = $null; advisory_title = $null; advisory_text = $null
        advisory_url = $null; advisory_issued = $null; advisories = @(); cves = @()
        package_url = $null; changes_url = $null
    }
}

$cv = Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion'
$build = '{0}.{1}' -f $cv.CurrentBuild, $cv.UBR
$out = [ordered]@{
    host = [System.Net.Dns]::GetHostEntry('').HostName
    collected_at = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    os = (Get-CimInstance Win32_OperatingSystem).Caption
    os_version = ('{0} ({1})' -f $cv.DisplayVersion, $build).Trim()
    os_id = 'windows'
    kernel = '10.0.' + $build
    reboot_required = $false
    managers = @()
    sources_ok = @()
    errors = @()
    updates = @()
}
$updates = New-Object System.Collections.ArrayList

# --- Windows Update -----------------------------------------------------------------------
try {
    $out.managers += 'windows-update'
    $session = New-Object -ComObject Microsoft.Update.Session
    $session.ClientApplicationID = 'tideline'
    $searcher = $session.CreateUpdateSearcher()
    $criteria = "IsInstalled=0 and IsHidden=0 and Type='Software'"
    if ($Drivers) { $criteria += " or IsInstalled=0 and IsHidden=0 and Type='Driver'" }
    $wsus = (Get-ItemProperty 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate' -ErrorAction SilentlyContinue).WUServer
    $repo = if ($wsus) { "WSUS $wsus" } else { 'Windows Update' }
    $found = $searcher.Search($criteria)
    foreach ($u in $found.Updates) {
        $cats = @($u.Categories | ForEach-Object { $_ })
        $class = ($cats | Where-Object { $_.Type -eq 'UpdateClassification' } | Select-Object -First 1).Name
        if (-not $class -and $u.Type -eq 2) { $class = 'Drivers' }
        if ($class -eq 'Definition Updates' -and -not $Definitions) { continue }
        $kb = @($u.KBArticleIDs | ForEach-Object { $_ }) | Select-Object -First 1
        $title = [string]$u.Title
        $r = Row 'windows' $(if ($kb) { "KB$kb" } else { $title.Substring(0, [Math]::Min(200, $title.Length)) })
        if ($title -match '\((\d+\.\d+)\)\s*$') {             # cumulative updates end with "(26100.2605)"
            $r.new_version = $Matches[1]
            $r.installed_version = $build
        } else {
            $r.new_version = if ($kb) { "KB$kb" } else { 'revision ' + $u.Identity.RevisionNumber }
        }
        $r.repo = $repo
        $products = ($cats | Where-Object { $_.Type -eq 'Product' } | ForEach-Object { $_.Name }) -join ', '
        $reboot = if ($u.InstallationBehavior.RebootBehavior -gt 0) { '; reboot: likely' } else { '' }
        $r.summary = Clip ("$title" + $(if ($products) { "; product: $products" } else { '' }) + $reboot)
        $r.advisory_type = if ($class -and $Classes.ContainsKey($class)) { $Classes[$class] } elseif ($class) { $class.ToLower() } else { 'update' }
        $sev = ([string]$u.MsrcSeverity).ToLower()
        if ($sev -and $Severity.ContainsKey($sev)) { $r.severity = $Severity[$sev] }
        $r.security = ($class -eq 'Security Updates') -or [bool]$r.severity
        $r.advisory_id = if ($kb) { "KB$kb" } else { [string]$u.Identity.UpdateID }
        $r.advisory_title = $title
        $r.advisory_text = Clip $u.Description
        $r.advisory_url = if ($kb) { "https://support.microsoft.com/help/$kb" } else { [string]$u.SupportUrl }
        $r.changes_url = $r.advisory_url
        $more = @($u.MoreInfoUrls | ForEach-Object { $_ }) | Select-Object -First 1
        if ($more) { $r.package_url = [string]$more }
        $r.advisory_issued = Epoch $u.LastDeploymentChangeTime
        $r.cves = @($u.CveIDs | ForEach-Object { [string]$_ })
        $bulletins = @($u.SecurityBulletinIDs | ForEach-Object { [string]$_ })
        if ($bulletins.Count) { $r.advisories = @($bulletins | ForEach-Object { @{ id = $_ } }) }
        [void]$updates.Add($r)
    }
    $out.sources_ok += 'windows'
} catch {
    $out.errors += "windows: $($_.Exception.Message)"
}

# --- Reboot pending ---------------------------------------------------------------------
$pending = (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending') -or
           (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired')
try { $pending = $pending -or (New-Object -ComObject Microsoft.Update.SystemInfo).RebootRequired } catch { }
$out.reboot_required = [bool]$pending

# --- Domain controller? (apply.yml patches a DC only when its VM has a generation ID) -----
$out.domain_controller = (Get-CimInstance Win32_ComputerSystem).DomainRole -ge 4

# --- winget ---------------------------------------------------------------------------------
# SYSTEM has no winget on its PATH: use the App Installer package's own copy. Machine-wide
# installs only (per-user apps of other accounts aren't visible to SYSTEM).
function Find-Winget {
    $cmd = Get-Command winget.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    Get-ChildItem "$env:ProgramFiles\WindowsApps\Microsoft.DesktopAppInstaller_*_x64__8wekyb3d8bbwe\winget.exe" -ErrorAction SilentlyContinue |
        Sort-Object { [version](($_.Directory.Name -split '_')[1]) } -Descending |
        Select-Object -First 1 -ExpandProperty FullName
}
# Outside a user's AppX context winget.exe can't find the VC++ runtime it ships with
# (exit 0xC0000135, DLL not found): put the installed VCLibs packages on PATH.
function Use-WingetRuntime {
    $libs = Get-ChildItem "$env:ProgramFiles\WindowsApps" -Directory -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -match '^Microsoft\.VCLibs\.140\.00(\.UWPDesktop)?_.*_x64__8wekyb3d8bbwe$' } |
            Select-Object -ExpandProperty FullName
    if ($libs) { $env:PATH = (@($libs) + $env:PATH) -join ';' }
}
if ($Winget) {
    try {
        $out.managers += 'winget'
        $wg = Find-Winget
        if (-not $wg) { throw 'winget (App Installer) is not installed' }
        Use-WingetRuntime
        [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
        $lines = & $wg upgrade --include-unknown --accept-source-agreements --disable-interactivity 2>&1 |
                 ForEach-Object { [string]$_ }
        $wgrc = $LASTEXITCODE
        # The table: a header line (Name Id Version Available Source) over a line of dashes.
        # Column starts come from the header; a line that doesn't fit them is skipped.
        $h = -1
        for ($i = 1; $i -lt $lines.Count; $i++) {
            if ($lines[$i] -match '^-{10,}\s*$' -and $lines[$i - 1] -match '\bId\b.*\bVersion\b.*\bAvailable\b') { $h = $i - 1; break }
        }
        if ($h -ge 0) {
            $hdr = $lines[$h] -replace '^.*?(?=Name)', ''
            $pad = $lines[$h].Length - $hdr.Length
            $cols = 'Id', 'Version', 'Available', 'Source' | ForEach-Object { $hdr.IndexOf($_) + $pad }
            foreach ($l in $lines[($h + 2)..($lines.Count - 1)]) {
                if ($l.Length -le $cols[2] -or $l -match '^\d+ (upgrades?|package)' -or $l -match '^-+$') { continue }
                if ($l -match 'following packages have an upgrade available|require explicit targeting') { break }
                $id = $l.Substring($cols[0], $cols[1] - $cols[0]).Trim()
                $ver = $l.Substring($cols[1], $cols[2] - $cols[1]).Trim()
                $avail = if ($l.Length -gt $cols[3]) { $l.Substring($cols[2], $cols[3] - $cols[2]).Trim() } else { $l.Substring($cols[2]).Trim() }
                $src = if ($l.Length -gt $cols[3]) { $l.Substring($cols[3]).Trim() } else { 'winget' }
                if (-not $id -or -not $avail -or $id -match '\u2026') { continue }   # truncated: skip, don't guess
                $r = Row 'winget' $id
                $r.installed_version = $ver
                $r.new_version = $avail
                $r.repo = $src
                $r.summary = Clip ($l.Substring(0, $cols[0]).Trim())
                $r.advisory_type = 'app'
                $r.package_url = if ($src -eq 'winget') { "https://winstall.app/apps/$id" } else { $null }
                [void]$updates.Add($r)
            }
        } elseif (-not ($lines -match 'No (installed package|available upgrade)')) {
            throw ('unexpected winget output (exit {0}): {1}' -f $wgrc, (($lines | Select-Object -Last 3) -join ' | '))
        }
        $out.sources_ok += 'winget'
    } catch {
        $out.errors += "winget: $($_.Exception.Message)"
    }
}

$out.updates = @($updates)
ConvertTo-Json -InputObject $out -Depth 6 -Compress
