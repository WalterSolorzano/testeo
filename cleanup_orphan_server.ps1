$ErrorActionPreference = 'SilentlyContinue'
$killed = @()

$conns = Get-NetTCPConnection -LocalPort 8081 -State Listen -ErrorAction SilentlyContinue
$procIds = @($conns | Select-Object -ExpandProperty OwningProcess -Unique)

foreach ($procId in $procIds) {
    if (-not $procId) { continue }

    $proc = Get-CimInstance Win32_Process -Filter ("ProcessId=$procId") -ErrorAction SilentlyContinue
    if (-not $proc) { continue }

    if ($proc.CommandLine -match 'tvbot_server\.py|TVBotStudio\.exe') {
        try {
            Stop-Process -Id ([int]$procId) -Force -ErrorAction Stop
            $killed += ([int]$procId)
        } catch {
            # ignore inability to stop process
        }
    }
}

$killed = @($killed | Sort-Object -Unique)
if ($killed.Count -gt 0) {
    "killed:$($killed -join ',')"
} else {
    "killed:none"
}
