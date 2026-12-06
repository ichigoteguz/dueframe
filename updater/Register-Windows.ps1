[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string] $Project,
    [Parameter(Mandatory)] [string] $ProjectDirectory,
    [Parameter(Mandatory)] [string] $Image,
    [Parameter(Mandatory)] [string] $Backups,
    [Parameter(Mandatory)] [string] $Certificate,
    [Parameter(Mandatory)] [int] $Port,
    [string] $Version = 'Local build',
    [string] $Lan = '',
    [string] $Docker = (Get-Command docker.exe -ErrorAction Stop).Source
)

$ErrorActionPreference = 'Stop'
if ($Project -notmatch '^dueframe-(managed|manual)$') { throw 'Use the existing Dueframe project name.' }
if ($Image -notmatch '^ghcr\.io/ichigoteguz/dueframe@sha256:[0-9a-f]{64}$') { throw 'Use the digest from the official Dueframe package.' }
$compose = Join-Path $ProjectDirectory 'compose.managed.yaml'
$python = Join-Path $PSScriptRoot 'python\pythonw.exe'
$hostScript = Join-Path $PSScriptRoot 'host.py'
foreach ($path in @($docker, $compose, $python, $hostScript, $Certificate)) {
    if (!(Test-Path -LiteralPath $path -PathType Leaf)) { throw "Required file is missing: $path" }
}
$config = Join-Path $PSScriptRoot 'config.json'
$override = Join-Path $PSScriptRoot 'compose.dueframe-update.json'
$configData = [ordered]@{
    project = $Project
    project_dir = [IO.Path]::GetFullPath($ProjectDirectory)
    compose_files = @([IO.Path]::GetFullPath($compose))
    docker = $docker
    docker_options = @('--context', 'desktop-linux')
    services = @('web', 'backup')
    environment = @{
        DUEFRAME_MANAGED_IMAGE = $Image
        DUEFRAME_MANAGED_PORT = [string]$Port
        DUEFRAME_MANAGED_BACKUPS = $Backups.Replace('\', '/')
        DUEFRAME_MANAGED_LAN = $Lan
    }
    installed = $Version
    certificate = $Certificate
    health_url = "https://127.0.0.1:$Port/health/"
}
$identity = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$task = "Dueframe update service ($Project)"
$arguments = '"{0}" --config "{1}"' -f $hostScript, $config
if (Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue) {
    if (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'private\journal.json')) {
        throw 'Finish the current Dueframe update before changing its host settings.'
    }
    Stop-ScheduledTask -TaskName $task
}
$pendingConfig = "$config.tmp"
[IO.File]::WriteAllText($pendingConfig, ($configData | ConvertTo-Json -Depth 6), [Text.UTF8Encoding]::new($false))
if (Test-Path -LiteralPath $config) { [IO.File]::Replace($pendingConfig, $config, $null) }
else { [IO.File]::Move($pendingConfig, $config) }
$setup = Start-Process -FilePath $python -ArgumentList "$arguments --init" -Wait -PassThru -WindowStyle Hidden
if ($setup.ExitCode -ne 0) { throw 'Dueframe could not initialize the update service.' }
$env:DUEFRAME_MANAGED_IMAGE = $Image
$env:DUEFRAME_MANAGED_PORT = [string]$Port
$env:DUEFRAME_MANAGED_BACKUPS = $Backups.Replace('\', '/')
$env:DUEFRAME_MANAGED_LAN = $Lan
& $docker --context desktop-linux compose -p $Project --project-directory $ProjectDirectory -f $compose -f $override up -d --wait web backup caddy
if ($LASTEXITCODE -ne 0) { throw 'Dueframe could not connect the host updater to Docker.' }
$action = New-ScheduledTaskAction -Execute $python -Argument $arguments -WorkingDirectory $PSScriptRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $identity
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 5 `
    -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $task -Action $action -Trigger $trigger -Settings $settings -User $identity `
    -RunLevel Limited -Force | Out-Null
Start-ScheduledTask -TaskName $task
