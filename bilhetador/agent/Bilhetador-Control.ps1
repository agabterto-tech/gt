<#
.SYNOPSIS
    Agente de controle do Bilhetador: aplica regras, cotas e liberação nas filas com controle ligado.

.DESCRIPTION
    Roda continuamente (tarefa agendada "Bilhetador Control", conta SYSTEM, na inicialização).
    Só mexe nas filas que o painel marcou com controle diferente de "Desligado":
      - monitor : só informa os trabalhos ao servidor (simulação, nada é pausado);
      - enforce : pausa o trabalho ao chegar, pergunta ao servidor e libera ou exclui;
      - release : pausa e mantém retido até o usuário liberar no portal.
    Se o servidor central ficar sem responder por mais de FailOpenSeconds, libera tudo que
    pausou (falha aberta): a operação do hospital nunca fica parada por causa do Bilhetador.

    Pré-requisito recomendado nas filas controladas: Propriedades > Avançado >
    "Fazer spool dos documentos ... Iniciar a impressão após o spool da última página".
#>
[CmdletBinding()]
param(
    [string]$BaseDir = "$env:ProgramData\Bilhetador",
    [switch]$Once        # uma rodada só (diagnóstico)
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$AgentVersion = '2.0.0'
$ConfigPath = Join-Path $BaseDir 'agent.json'
$KeyPath    = Join-Path $BaseDir 'agent.key'
$LogPath    = Join-Path $BaseDir 'logs\control.log'

Add-Type -AssemblyName System.Security
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
Import-Module PrintManagement

function Write-Log([string]$Message, [string]$Level = 'INFO') {
    $dir = Split-Path $LogPath
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    if ((Test-Path $LogPath) -and (Get-Item $LogPath).Length -gt 10MB) { Move-Item $LogPath "$LogPath.1" -Force }
    "{0:yyyy-MM-dd HH:mm:ss} [{1}] {2}" -f (Get-Date), $Level, $Message | Add-Content -Path $LogPath -Encoding UTF8
}

function Get-ApiKey {
    $bytes = [Security.Cryptography.ProtectedData]::Unprotect(
        [IO.File]::ReadAllBytes($KeyPath), $null, [Security.Cryptography.DataProtectionScope]::LocalMachine)
    return [Text.Encoding]::UTF8.GetString($bytes)
}

function Invoke-Api([string]$Method, [string]$Path, $Body = $null) {
    $params = @{
        Uri = ($script:Config.ApiUrl.TrimEnd('/') + $Path); Method = $Method; TimeoutSec = 15
        Headers = @{ 'X-Agent-Key' = $script:ApiKey }; UseBasicParsing = $true
    }
    if ($null -ne $Body) {
        $params.Body = [Text.Encoding]::UTF8.GetBytes(($Body | ConvertTo-Json -Depth 5 -Compress))
        $params.ContentType = 'application/json; charset=utf-8'
    }
    return Invoke-RestMethod @params
}

function Get-JobKey($Job) {
    return '{0}|{1}|{2:yyyyMMddHHmmss}' -f $Job.PrinterName.ToLower(), $Job.Id, $Job.SubmittedTime.ToUniversalTime()
}

function Get-QueueColor([string]$Printer) {
    # Cor padrão da fila (o cmdlet não expõe a cor de cada trabalho); cache de 10 minutos
    $c = $script:ColorCache[$Printer]
    if ($c -and $c.At -gt (Get-Date).AddMinutes(-10)) { return $c.Value }
    $value = $null
    try { $value = [bool](Get-PrintConfiguration -PrinterName $Printer).Color } catch { }
    $script:ColorCache[$Printer] = @{ Value = $value; At = Get-Date }
    return $value
}

function Set-JobAction([string]$Printer, [int]$Id, [string]$Action) {
    try {
        switch ($Action) {
            'release' { Resume-PrintJob -PrinterName $Printer -ID $Id | Out-Null }
            'delete'  { Remove-PrintJob -PrinterName $Printer -ID $Id | Out-Null }
            default   { return }
        }
        Write-Log "Trabalho $Id em ${Printer}: $Action"
    } catch {
        # O trabalho pode já ter saído da fila (impresso ou cancelado pelo usuário)
        Write-Log "Não foi possível aplicar $Action no trabalho $Id em ${Printer}: $($_.Exception.Message)" 'WARN'
    }
}

# ---------------- estado ----------------
$script:Config = Get-Content $ConfigPath -Raw | ConvertFrom-Json
$script:ApiKey = Get-ApiKey
$script:ColorCache = @{}
$known = @{}                 # chave -> @{ Printer; Id; Paused; Sent; Final }
$queues = @{}                # nome da fila -> modo
$poll = 1; $failOpen = 120
$lastConfig = [datetime]::MinValue
$lastOk = Get-Date

$mutex = New-Object Threading.Mutex($false, 'Global\BilhetadorControl')
if (-not $mutex.WaitOne(0)) { exit 0 }
Write-Log "Agente de controle $AgentVersion iniciado"
try {
    while ($true) {
        try {
            # 1. Configuração (filas controladas) a cada minuto
            if ((Get-Date) -gt $lastConfig.AddSeconds(60)) {
                try {
                    $cfg = Invoke-Api 'Get' '/api/v1/agent/control'
                    $queues = @{}
                    foreach ($q in @($cfg.queues)) { $queues[$q.name] = $q.mode }
                    $poll = [Math]::Max(1, [int]$cfg.poll_seconds)
                    $failOpen = [Math]::Max(30, [int]$cfg.fail_open_seconds)
                    $lastConfig = Get-Date
                } catch { Write-Log "Falha ao ler as filas controladas: $($_.Exception.Message)" 'WARN' }
            }
            if ($queues.Count -eq 0) {
                if ($Once) { break }
                Start-Sleep -Seconds 30; continue
            }

            # 2. Lê as filas; pausa o que chegou (exceto no modo monitor)
            $new = New-Object Collections.Generic.List[object]
            $newKeys = New-Object Collections.Generic.List[string]
            $present = New-Object Collections.Generic.List[object]
            $inQueue = @{}
            foreach ($name in @($queues.Keys)) {
                $mode = $queues[$name]
                try { $jobs = @(Get-PrintJob -PrinterName $name -ErrorAction Stop) }
                catch { Write-Log "Fila ${name}: $($_.Exception.Message)" 'WARN'; continue }
                foreach ($j in $jobs) {
                    $key = Get-JobKey $j
                    $inQueue[$key] = $true
                    if (-not $known.ContainsKey($key)) {
                        $paused = $false
                        if ($mode -ne 'monitor' -and "$($j.JobStatus)" -notmatch 'Print') {
                            try { Suspend-PrintJob -PrinterName $name -ID $j.Id | Out-Null; $paused = $true }
                            catch { Write-Log "Não pausou $($j.Id) em ${name}: $($_.Exception.Message)" 'WARN' }
                        }
                        $known[$key] = @{ Printer = $name; Id = [int]$j.Id; Paused = $paused; Sent = $false; Final = $false }
                    }
                    $k = $known[$key]
                    $ref = [ordered]@{ printer = $name; job_id = [int]$j.Id; submitted_at = $j.SubmittedTime.ToUniversalTime().ToString('o') }
                    if (-not $k.Sent -and "$($j.JobStatus)" -notmatch 'Spooling') {
                        $newKeys.Add($key)
                        $new.Add([ordered]@{
                            printer = $name; job_id = [int]$j.Id; submitted_at = $ref.submitted_at
                            user = "$($j.UserName)"; document = "$($j.DocumentName)"; client = "$($j.ComputerName)".TrimStart('\')
                            pages = [int]$j.TotalPages; copies = 1; color = (Get-QueueColor $name)
                        })
                    }
                    if ($k.Sent -and -not $k.Final -and $mode -ne 'monitor') { $present.Add($ref) }
                }
            }
            # esquece o que já saiu da fila
            foreach ($key in @($known.Keys)) { if (-not $inQueue.ContainsKey($key)) { $known.Remove($key) } }

            # 3. Pergunta ao servidor e aplica as decisões
            if ($new.Count -gt 0 -or $present.Count -gt 0) {
                try {
                    $r = Invoke-Api 'Post' '/api/v1/agent/control/sync' ([ordered]@{
                        agent_version = $AgentVersion; new = $new.ToArray(); present = $present.ToArray() })
                    $lastOk = Get-Date
                    foreach ($key in $newKeys) { if ($known.ContainsKey($key)) { $known[$key].Sent = $true } }
                    foreach ($d in @($r.decisions)) {
                        if ($queues[$d.printer] -eq 'monitor') { continue }
                        if ($d.action -eq 'hold') { continue }
                        $match = @($known.Values | Where-Object { $_.Printer -eq $d.printer -and $_.Id -eq [int]$d.job_id -and -not $_.Final })
                        if ($match.Count -eq 0) { continue }
                        if ($d.message) { Write-Log "Decisão para $($d.job_id) em $($d.printer): $($d.action) ($($d.message))" }
                        Set-JobAction $d.printer ([int]$d.job_id) $d.action
                        foreach ($k in $match) { $k.Paused = $false; $k.Final = $true }
                    }
                } catch {
                    Write-Log "Servidor central sem resposta: $($_.Exception.Message)" 'WARN'
                    if ((Get-Date) -gt $lastOk.AddSeconds($failOpen)) {
                        # falha aberta: não deixa a impressão parada por indisponibilidade do servidor
                        foreach ($k in $known.Values) {
                            if ($k.Paused -and -not $k.Final) {
                                Set-JobAction $k.Printer $k.Id 'release'; $k.Paused = $false; $k.Final = $true
                            }
                        }
                    }
                }
            }
        } catch {
            Write-Log "Erro no ciclo de controle: $($_.Exception.Message)" 'ERROR'
        }
        if ($Once) { break }
        Start-Sleep -Seconds $poll
    }
} finally {
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
