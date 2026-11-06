# NMS syslog forwarder for Windows.
#
# Windows has no built-in syslog client, so this sends new event-log records
# to the NMS collector as RFC 3164 UDP packets. nms-agent-setup.bat installs
# it to %ProgramData%\NMS and drives it from a scheduled task; it is also
# fine to run by hand.
#
#   powershell -ExecutionPolicy Bypass -File nms-syslog-forward.ps1 `
#       -Server 192.168.2.190 -Port 514
#
# A bookmark file holds the timestamp of the newest record already sent, so a
# restart resumes rather than replaying the whole log.

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string] $Server,
    [int]      $Port      = 514,
    [string[]] $LogName   = @('System', 'Application'),
    [int]      $MaxEvents = 500,
    [string]   $StatePath = (Join-Path $env:ProgramData 'NMS\syslog-bookmark.txt')
)

$ErrorActionPreference = 'Stop'

# Windows event level -> syslog severity.
#   1 Critical -> 2 critical   2 Error   -> 3 error
#   3 Warning  -> 4 warning    4 Info    -> 6 info    5 Verbose -> 7 debug
$severityOf = @{ 1 = 2; 2 = 3; 3 = 4; 4 = 6; 5 = 7 }
$facility = 16   # local0

$stateDir = Split-Path -Parent $StatePath
if ($stateDir -and -not (Test-Path $stateDir)) {
    New-Item -ItemType Directory -Path $stateDir -Force | Out-Null
}

# Resume from the bookmark; first run covers the last five minutes so a fresh
# install does not flood the collector with historical records.
$after = (Get-Date).AddMinutes(-5)
if (Test-Path $StatePath) {
    $saved = (Get-Content -Path $StatePath -First 1).Trim()
    $parsed = [datetime]::MinValue
    if ([datetime]::TryParse($saved, [ref] $parsed)) { $after = $parsed }
}

$events = @()
try {
    $events = @(Get-WinEvent -MaxEvents $MaxEvents -FilterHashtable @{
        LogName   = $LogName
        StartTime = $after
    } -ErrorAction SilentlyContinue | Sort-Object TimeCreated)
}
catch {
    # No matching records is reported as a terminating error by Get-WinEvent.
    $events = @()
}

if ($events.Count -eq 0) {
    Write-Verbose 'no new events'
    exit 0
}

$hostName = $env:COMPUTERNAME
$newest = $after
$sent = 0
$udp = New-Object System.Net.Sockets.UdpClient

try {
    foreach ($e in $events) {
        $severity = $severityOf[[int] $e.Level]
        if (-not $severity) { $severity = 6 }
        $pri = ($facility * 8) + $severity

        $stamp = $e.TimeCreated.ToString('MMM dd HH:mm:ss', [Globalization.CultureInfo]::InvariantCulture)

        # Collapse newlines: one syslog record is one line, and event
        # messages are frequently multi-paragraph.
        $message = ($e.Message -replace '\s+', ' ').Trim()
        if ($message.Length -gt 900) { $message = $message.Substring(0, 900) }

        $tag = ($e.ProviderName -replace '[^A-Za-z0-9._-]', '')
        $line = '<{0}>{1} {2} {3}[{4}]: {5}' -f $pri, $stamp, $hostName, $tag, $e.Id, $message

        $bytes = [Text.Encoding]::ASCII.GetBytes($line)
        $null = $udp.Send($bytes, $bytes.Length, $Server, $Port)
        $sent++

        if ($e.TimeCreated -gt $newest) { $newest = $e.TimeCreated }
    }
}
finally {
    $udp.Close()
}

# Advance the bookmark past the newest record sent.
$newest.AddSeconds(1).ToString('o') | Set-Content -Path $StatePath -Encoding ASCII

Write-Verbose ("forwarded {0} event(s) to {1}:{2}" -f $sent, $Server, $Port)
