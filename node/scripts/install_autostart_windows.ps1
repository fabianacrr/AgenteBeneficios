$ErrorActionPreference = "Stop"

$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$pm2Command = Get-Command "pm2.cmd" -ErrorAction SilentlyContinue
if ($null -eq $pm2Command) {
    $pm2Command = Get-Command "pm2" -ErrorAction SilentlyContinue
}
if ($null -eq $pm2Command) {
    throw "PM2 não encontrado. Instale com: npm install --global pm2"
}

$pm2Path = $pm2Command.Source
New-Item -ItemType Directory -Force -Path (Join-Path $projectRoot "logs") | Out-Null

Push-Location $projectRoot
try {
    & $pm2Path start "ecosystem.config.cjs" --only "agente-beneficios"
    if ($LASTEXITCODE -ne 0) {
        throw "Falha ao iniciar o AgenteBeneficios no PM2."
    }
    & $pm2Path save
    if ($LASTEXITCODE -ne 0) {
        throw "Falha ao salvar a lista de processos do PM2."
    }
}
finally {
    Pop-Location
}

$taskName = "AgenteBeneficios-PM2"
$currentUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$cmdPath = Join-Path $env:SystemRoot "System32\cmd.exe"
$cmdArguments = "/d /c `"`"$pm2Path`" resurrect`""
$action = New-ScheduledTaskAction `
    -Execute $cmdPath `
    -Argument $cmdArguments `
    -WorkingDirectory $projectRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $currentUser
$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit (New-TimeSpan -Seconds 0)

Register-ScheduledTask `
    -TaskName $taskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Description "Restaura o AgenteBeneficios no PM2 ao entrar no Windows." `
    -Force | Out-Null

Write-Host ""
Write-Host "AgenteBeneficios iniciado e salvo no PM2."
Write-Host "Tarefa '$taskName' criada para o usuário $currentUser."
Write-Host "No Windows, o bot será restaurado após o login desse usuário."
