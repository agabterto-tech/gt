<#
.SYNOPSIS
    Instala o agente do Bilhetador em um servidor de impressão.

.EXAMPLE
    .\Install-Agent.ps1 -ApiUrl https://bilhetador.empresa.local -ApiKey blt_xxx
    .\Install-Agent.ps1 -ApiUrl https://bilhetador.empresa.local -ApiKey blt_xxx -ImportHistory
    .\Install-Agent.ps1 -ApiUrl https://bilhetador.empresa.local -ApiKey blt_xxx -EnableArchive

.NOTES
    Executar como Administrador. A chave é obtida em "Servidores > Cadastrar servidor" no painel
    ou com `python -m app.cli create-server NOME` no servidor central.
#>
#Requires -RunAsAdministrator
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidatePattern('^https://')][string]$ApiUrl,
    [Parameter(Mandatory)][ValidatePattern('^blt_[A-Za-z0-9_-]{20,}$')][string]$ApiKey,
    [switch]$ImportHistory,          # envia também os eventos já existentes no log
    [string]$SnmpCommunity = 'public',   # comunidade SNMP de leitura das impressoras (toner)
    [switch]$NoSnmp,
    [switch]$EnableControl,          # instala também o agente de controle (regras, cotas e liberação)
    [switch]$EnableArchive,          # permite guardar cópias das impressões (só age depois de ligado no painel)
    [int]$IntervalMinutes = 1,
    [int]$LogSizeMB = 256,
    [string]$BaseDir = "$env:ProgramData\Bilhetador"
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Security
$LogName = 'Microsoft-Windows-PrintService/Operational'
$TaskName = 'Bilhetador Agent'

Write-Host '0/5 Validando conexão e chave com o servidor central...'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
try {
    Invoke-RestMethod -Uri ($ApiUrl.TrimEnd('/') + '/api/v1/agent/heartbeat') -Method Post `
        -Headers @{ 'X-Agent-Key' = $ApiKey } -ContentType 'application/json' -Body '{}' -TimeoutSec 20 | Out-Null
} catch {
    $code = $null
    if ($_.Exception.Response) { $code = [int]$_.Exception.Response.StatusCode }
    if ($code -eq 401) { throw 'Chave recusada pelo servidor central. Gere uma nova em Servidores > Gerar nova chave e cole-a inteira.' }
    throw "Não foi possível falar com $ApiUrl : $($_.Exception.Message)"
}

Write-Host '1/5 Habilitando o log PrintService/Operational...'
$maxBytes = [long]$LogSizeMB * 1MB
wevtutil set-log $LogName /enabled:true /retention:false "/maxsize:$maxBytes"
if ($LASTEXITCODE -ne 0) { throw "wevtutil falhou ($LASTEXITCODE)" }

Write-Host '2/5 Criando diretório e permissões restritas (SYSTEM e Administradores)...'
New-Item -ItemType Directory -Path $BaseDir, "$BaseDir\queue", "$BaseDir\logs" -Force | Out-Null
$acl = New-Object Security.AccessControl.DirectorySecurity
$acl.SetAccessRuleProtection($true, $false)
foreach ($sid in 'S-1-5-18', 'S-1-5-32-544') {   # SYSTEM, BUILTIN\Administrators
    $id = New-Object Security.Principal.SecurityIdentifier($sid)
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule(
        $id, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow')))
}
Set-Acl -Path $BaseDir -AclObject $acl

Write-Host '3/5 Gravando configuração e chave (protegida por DPAPI da máquina)...'
Copy-Item (Join-Path $PSScriptRoot 'Bilhetador-Agent.ps1') $BaseDir -Force
Copy-Item (Join-Path $PSScriptRoot 'Bilhetador-Control.ps1') $BaseDir -Force
@{ ApiUrl = $ApiUrl; BatchSize = 500; SnmpEnabled = (-not $NoSnmp); SnmpCommunity = $SnmpCommunity; InventoryMinutes = 60
   ArchiveEnabled = [bool]$EnableArchive } | ConvertTo-Json | Set-Content "$BaseDir\agent.json" -Encoding UTF8
$protected = [Security.Cryptography.ProtectedData]::Protect(
    [Text.Encoding]::UTF8.GetBytes($ApiKey), $null, [Security.Cryptography.DataProtectionScope]::LocalMachine)
[IO.File]::WriteAllBytes("$BaseDir\agent.key", $protected)

Write-Host '4/5 Definindo ponto inicial da coleta...'
$statePath = "$BaseDir\state.json"
if (-not (Test-Path $statePath)) {
    $last = 0
    if (-not $ImportHistory) {
        $latest = Get-WinEvent -LogName $LogName -MaxEvents 1 -ErrorAction SilentlyContinue
        if ($latest) { $last = $latest.RecordId }
    }
    @{ LastRecordId = [long]$last } | ConvertTo-Json | Set-Content $statePath -Encoding UTF8
}

Write-Host '5/5 Registrando tarefa agendada (SYSTEM)...'
$action = New-ScheduledTaskAction -Execute 'powershell.exe' `
    -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$BaseDir\Bilhetador-Agent.ps1`""
# Sem -RepetitionDuration = repetição indefinida (TimeSpan.MaxValue falha no Server 2016)
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes $IntervalMinutes)
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 10) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
$principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Description 'Coleta de bilhetagem de impressão (Bilhetador)' -Force | Out-Null

if ($EnableControl) {
    Write-Host '+   Registrando o agente de controle (só age nas filas ligadas no painel)...'
    $cAction = New-ScheduledTaskAction -Execute 'powershell.exe' `
        -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$BaseDir\Bilhetador-Control.ps1`""
    $cTriggers = @((New-ScheduledTaskTrigger -AtStartup), (New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1)))
    # Sem limite de tempo (roda continuamente); reinicia sozinho se cair
    $cSettings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable `
        -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
    Register-ScheduledTask -TaskName 'Bilhetador Control' -Action $cAction -Trigger $cTriggers -Settings $cSettings `
        -Principal $principal -Description 'Controle de impressão do Bilhetador (regras, cotas e liberação)' -Force | Out-Null
    Start-ScheduledTask -TaskName 'Bilhetador Control'
}

if ($EnableArchive) {
    Write-Host '+   Cópias das impressões permitidas neste servidor. Ligue em Segurança > Cópias das impressões no painel;'
    Write-Host '    o agente então ativa "Manter documentos impressos" nas filas e envia cada cópia ao servidor central.'
}

Write-Host "Instalação concluída. Logs em $BaseDir\logs\agent.log" -ForegroundColor Green
Write-Host 'Teste manual: Start-ScheduledTask -TaskName "Bilhetador Agent"'
