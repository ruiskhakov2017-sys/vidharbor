[CmdletBinding()]
param([switch]$CheckConfig, [string]$FixturePath)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$work = Split-Path -Parent $repo
$outputs = Join-Path (Split-Path -Parent $work) 'outputs'
$runtime = Join-Path $work 'homework006-chaos-state'
$secretDir = Join-Path $runtime 'secrets'
$fixture = if ($FixturePath) { $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($FixturePath) } else {
    Join-Path $outputs 'VidHarbor-test-flower.mp4'
}
$project = 'vidharbor-homework006-chaos'
$reportPath = Join-Path $outputs 'chaos-baseline.json'
$encoding = [Text.UTF8Encoding]::new($false)

$docker = (Get-Command docker.exe -ErrorAction SilentlyContinue).Source
if (-not $docker) {
    $docker = @(
        "$env:LOCALAPPDATA\Programs\DockerDesktop\resources\bin\docker.exe"
        "$env:ProgramFiles\Docker\Docker\resources\bin\docker.exe"
    ) | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
}
if (-not $docker) { throw 'Docker CLI not found.' }

Get-ChildItem Env: | Where-Object Name -Match '^(COMPOSE_|DOCKER_|VIDHARBOR_)' |
    ForEach-Object { Remove-Item -LiteralPath ('Env:' + $_.Name) }
$env:VIDHARBOR_SECRETS_DIR = $secretDir
$env:VIDHARBOR_DB_NAME = 'vidharbor_chaos'
$env:VIDHARBOR_PORT = '18085'
$env:VIDHARBOR_GRAFANA_PORT = '23007'
$env:VIDHARBOR_PROMETHEUS_PORT = '23907'
$env:VIDHARBOR_TEMPO_PORT = '23207'
$localOverlay = Join-Path $work 'compose.homework006.local.yaml'
$compose = @(
    '--context', 'desktop-linux', 'compose', '--ansi', 'never',
    '--project-directory', $repo, '--project-name', $project,
    '--env-file', (Join-Path $repo '.env.example'),
    '-f', (Join-Path $repo 'compose.yaml'),
    '-f', (Join-Path $repo 'compose.observability.yaml')
)
if (Test-Path -LiteralPath $localOverlay -PathType Leaf) { $compose += @('-f', $localOverlay) }
$compose += @(
    '-f', (Join-Path $repo 'compose.chaos.yaml'),
    '--profile', 'observability', '--profile', 'chaos'
)

function Invoke-LabCompose {
    & $docker @compose @args
    if ($LASTEXITCODE -ne 0) { throw "Compose command failed: $($args[0])" }
}

function Get-PassthroughProxy {
    $raw = Invoke-LabCompose run --rm --no-deps -T proxy-check
    $proxy = ($raw -join [Environment]::NewLine) | ConvertFrom-Json
    if ($proxy.name -ne 'postgres' -or $proxy.enabled -ne $true -or
        $proxy.listen -notin @('0.0.0.0:5432', '[::]:5432') -or $proxy.upstream -ne 'db:5432' -or
        -not $proxy.PSObject.Properties['toxics'] -or $proxy.toxics.Count -gt 0) {
        throw 'Expected an enabled PostgreSQL proxy with zero active toxics.'
    }
    return $proxy
}

function Test-LabGrafana {
    Add-Type -AssemblyName System.Net.Http
    $handler = [Net.Http.HttpClientHandler]::new()
    $handler.UseProxy = $false
    $handler.AllowAutoRedirect = $false
    $client = [Net.Http.HttpClient]::new($handler)
    $client.Timeout = [TimeSpan]::FromSeconds(10)
    try {
        $health = $client.GetStringAsync('http://127.0.0.1:23007/api/health').GetAwaiter().GetResult() | ConvertFrom-Json
        if ($health.database -ne 'ok') { throw 'Grafana database is unavailable.' }
        $password = [IO.File]::ReadAllText((Join-Path $secretDir 'grafana_admin_password')).Trim()
        $basic = [Convert]::ToBase64String([Text.Encoding]::ASCII.GetBytes("admin:$password"))
        $client.DefaultRequestHeaders.Authorization = [Net.Http.Headers.AuthenticationHeaderValue]::new('Basic', $basic)
        $content = $client.GetStringAsync('http://127.0.0.1:23007/api/dashboards/uid/vidharbor-overview').GetAwaiter().GetResult()
        $dashboard = ($content | ConvertFrom-Json).dashboard
        if ($dashboard.uid -ne 'vidharbor-overview' -or $dashboard.panels.Count -lt 3) {
            throw 'VidHarbor Grafana dashboard was not provisioned.'
        }
        return @{ title = $dashboard.title; uid = $dashboard.uid; panels = $dashboard.panels.Count; database = $health.database }
    } finally { $client.Dispose() }
}

$services = @(Invoke-LabCompose config --services)
$required = 'db', 'toxiproxy', 'toxiproxy-amqp', 'api', 'upload', 'relay', 'worker', 'web', 'grafana', 'prometheus', 'tempo', 'metrics'
if ($services -contains 'notifier' -or @($required | Where-Object { $_ -notin $services }).Count) {
    throw 'Unexpected services for the dedicated lab.'
}
Invoke-LabCompose config --quiet
if ($CheckConfig) { "$project configuration validated."; $services; exit 0 }

$endpoint = & $docker context inspect desktop-linux --format '{{.Endpoints.docker.Host}}'
if ($LASTEXITCODE -ne 0 -or $endpoint -ne 'npipe:////./pipe/dockerDesktopLinuxEngine') {
    throw 'desktop-linux must point to the local Docker Desktop pipe.'
}
$server = & $docker --context desktop-linux version --format '{{.Server.Os}} {{.Server.Version}}'
if ($LASTEXITCODE -ne 0 -or $server -notmatch '^linux ') {
    throw 'The local Docker Desktop engine is unavailable from this PowerShell session.'
}
if (-not (Test-Path -LiteralPath $fixture -PathType Leaf)) { throw "Missing fixture: $fixture" }

$null = New-Item -ItemType Directory -Force -Path $secretDir
$lock = [IO.File]::Open((Join-Path $runtime 'launch.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
try {
    $secretNames = @(
        'django_secret_key', 'postgres_admin', 'postgres_migrate', 'postgres_api',
        'postgres_upload', 'postgres_worker', 'postgres_relay', 'postgres_notifier',
        'postgres_cleanup', 'postgres_metrics', 'postgres_backup', 'postgres_recovery',
        'postgres_compat', 'rabbitmq_password', 'webhook_secret',
        'telemetry_metrics_token', 'grafana_admin_password'
    )
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        foreach ($name in $secretNames) {
            $path = Join-Path $secretDir $name
            if (-not (Test-Path -LiteralPath $path)) {
                $bytes = [byte[]]::new(32)
                $rng.GetBytes($bytes)
                $secret = [BitConverter]::ToString($bytes).Replace('-', '').ToLowerInvariant()
                [IO.File]::WriteAllText($path, $secret, $encoding)
            }
            if ((Get-Item -LiteralPath $path).Length -ne 64) { throw "Invalid lab secret file: $name" }
        }
    } finally { $rng.Dispose() }

    Write-Host "Starting $project via Docker Engine $server."
    Invoke-LabCompose up --no-recreate --wait --wait-timeout 150 db toxiproxy
    $proxyBefore = Get-PassthroughProxy
    $initialized = Join-Path $runtime 'db-initialized'
    $volumeCreated = & $docker --context desktop-linux volume inspect "${project}_postgres_data" --format '{{.CreatedAt}}'
    if ($LASTEXITCODE -ne 0 -or -not $volumeCreated) { throw 'Local lab DB volume missing.' }
    if (-not (Test-Path -LiteralPath $initialized) -or [IO.File]::ReadAllText($initialized) -ne $volumeCreated) {
        Invoke-LabCompose run --rm --no-deps -T --build db-policy prepare
        Invoke-LabCompose run --rm --no-deps -T --build migrate
        Invoke-LabCompose run --rm --no-deps -T db-policy apply
        [IO.File]::WriteAllText($initialized, $volumeCreated, $encoding)
    }
    Invoke-LabCompose up --build --no-recreate --wait --wait-timeout 360
    Invoke-LabCompose ps --all | Tee-Object -FilePath (Join-Path $runtime 'containers.txt')
    Write-Host 'VidHarbor:  http://127.0.0.1:18085/'
    Write-Host 'Grafana:    http://127.0.0.1:23007/login  (admin)'
    Write-Host 'Prometheus: http://127.0.0.1:23907/targets'
    Write-Host 'Tempo:      http://127.0.0.1:23207/ready'
    Write-Host ('Grafana password file: ' + (Join-Path $secretDir 'grafana_admin_password'))

    $dashboard = Test-LabGrafana
    Write-Host 'Processing one fixture and collecting baseline evidence.'
    $smoke = @(
        'run', '--rm', '--no-deps', '-T',
        '--volume', "${PSScriptRoot}:/lab-scripts:ro",
        '--volume', "${fixture}:/lab-fixture.mp4:ro",
        'api', 'python', '/lab-scripts/chaos_postgres_baseline.py', '/lab-fixture.mp4'
    )
    $result = Invoke-LabCompose @smoke
    $report = ($result | Select-Object -Last 1) | ConvertFrom-Json
    if ($report.status -ne 'PASS') { throw 'The baseline did not pass.' }
    $proxyAfter = Get-PassthroughProxy
    $jobId = $report.job.job_id
    $events = @(Invoke-LabCompose logs --since 10m --no-color upload relay worker | ForEach-Object {
        if ($_.Contains($jobId) -and $_ -match '(\{"timestamp":.*\})\s*$') {
            $record = $Matches[1] | ConvertFrom-Json
            if ($record.trace_id -eq $report.job.trace_id -and $record.correlation_id -eq $report.job.correlation_id) {
                $record | Select-Object timestamp,service,event,job_id,correlation_id,trace_id,span_id
            }
        }
    })
    $report | Add-Member -NotePropertyName project -NotePropertyValue $project
    $report | Add-Member -NotePropertyName grafana -NotePropertyValue $dashboard
    $report | Add-Member -NotePropertyName toxiproxy_before -NotePropertyValue $proxyBefore
    $report | Add-Member -NotePropertyName toxiproxy_after -NotePropertyValue $proxyAfter
    $report | Add-Member -NotePropertyName logs -NotePropertyValue $events
    $null = New-Item -ItemType Directory -Force -Path $outputs
    [IO.File]::WriteAllText($reportPath, ($report | ConvertTo-Json -Depth 16), $encoding)
    Write-Host "PASS. Baseline report: $reportPath"
} finally { $lock.Dispose() }
