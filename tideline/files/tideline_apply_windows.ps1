# Tideline apply for Windows: winget application upgrades (Windows Update itself goes through
# ansible.windows.win_updates in apply.yml). Runs as SYSTEM. -Actions is the JSON list of claimed
# rows ({id, name (the winget Id), to_version}); prints {"results": [{id, status, detail}]}.
# Each package: winget upgrade --exact, then winget list confirms the version now installed.
# There is no automatic rollback: a failed installer normally leaves the old version in place.
param(
    [Parameter(Mandatory)] [string]$Actions,
    [bool]$DryRun = $false
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

function Find-Winget {
    $cmd = Get-Command winget.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    Get-ChildItem "$env:ProgramFiles\WindowsApps\Microsoft.DesktopAppInstaller_*_x64__8wekyb3d8bbwe\winget.exe" -ErrorAction SilentlyContinue |
        Sort-Object { [version](($_.Directory.Name -split '_')[1]) } -Descending |
        Select-Object -First 1 -ExpandProperty FullName
}
$libs = Get-ChildItem "$env:ProgramFiles\WindowsApps" -Directory -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match '^Microsoft\.VCLibs\.140\.00(\.UWPDesktop)?_.*_x64__8wekyb3d8bbwe$' } |
        Select-Object -ExpandProperty FullName
if ($libs) { $env:PATH = (@($libs) + $env:PATH) -join ';' }
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

# Windows PowerShell 5.1 returns a JSON array as ONE object (its properties then enumerate every
# element: two rows become one with name "A B" and id [1, 2]); the pipeline unrolls it.
$acts = @(ConvertFrom-Json $Actions | ForEach-Object { $_ })
$results = New-Object System.Collections.ArrayList
$wg = Find-Winget

function Installed($id) {
    $l = & $wg list --id $id --exact --accept-source-agreements --disable-interactivity 2>&1 | ForEach-Object { [string]$_ }
    $h = -1
    for ($i = 1; $i -lt $l.Count; $i++) { if ($l[$i] -match '^-{10,}\s*$') { $h = $i - 1; break } }
    if ($h -lt 0) { return $null }
    $start = $l[$h].IndexOf('Version'); $end = $l[$h].IndexOf('Available')
    $row = $l | Select-Object -Skip ($h + 2) | Where-Object { $_.Contains($id) } | Select-Object -First 1
    if (-not $row -or $start -lt 0 -or $row.Length -le $start) { return $null }
    if ($end -gt $start -and $row.Length -gt $end) { $row.Substring($start, $end - $start).Trim() } else { ($row.Substring($start).Trim() -split '\s+')[0] }
}

foreach ($a in $acts) {
    $id = [string]$a.name
    if (-not $wg) { [void]$results.Add(@{ id = $a.id; status = 'failed'; detail = 'winget (App Installer) is not installed' }); continue }
    if ($DryRun) { [void]$results.Add(@{ id = $a.id; status = 'skipped'; detail = "dry run: would upgrade $id to $($a.to_version)" }); continue }
    try {
        $before = Installed $id
        $o = & $wg upgrade --id $id --exact --silent --accept-package-agreements --accept-source-agreements --disable-interactivity 2>&1 |
             ForEach-Object { [string]$_ }
        $rc = $LASTEXITCODE
        $after = Installed $id
        $tail = (($o | Where-Object { $_ -match '\S' -and $_ -notmatch '^[\s\-\\|/]+$|[\u2580-\u259F]' } | Select-Object -Last 2) -join ' | ')
        if ($after -and $after -ne $before -and $rc -eq 0) {
            [void]$results.Add(@{ id = $a.id; status = 'applied'; detail = "$id $before -> $after" })
        } elseif ($after -and $a.to_version -and $after.TrimStart('v') -eq ([string]$a.to_version).TrimStart('v')) {
            [void]$results.Add(@{ id = $a.id; status = 'applied'; detail = "$id now $after (winget exit $rc)" })
        } else {
            [void]$results.Add(@{ id = $a.id; status = 'failed'; detail = "$id still $after after winget upgrade (exit $rc): $tail" })
        }
    } catch {
        [void]$results.Add(@{ id = $a.id; status = 'failed'; detail = "${id}: $($_.Exception.Message)" })
    }
}
ConvertTo-Json -InputObject @{ results = @($results) } -Depth 4 -Compress
