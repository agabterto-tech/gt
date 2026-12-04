<#
.SYNOPSIS
    Agente coletor do Bilhetador para servidores de impressão Windows (Server 2016+).

.DESCRIPTION
    Lê o log Microsoft-Windows-PrintService/Operational:
      - Evento 307 (DocumentPrinted): usuário, estação, impressora, porta, bytes e páginas;
      - Evento 805 (RenderJobDiag): cópias e modo de cor (DEVMODE dmColor: 1 = PB, 2 = cor);
      - A cada hora, inventário das impressoras (driver, porta/IP, compartilhamento, cor, duplex padrão).
    Correlaciona 805 -> 307 pelo JobId, envia em lotes via HTTPS para a API central e mantém
    fila local (queue\) quando a API está indisponível. Reenvios são seguros: a API é idempotente
    pelo RecordId do evento 307.

    Executado pela tarefa agendada criada por Install-Agent.ps1 (conta SYSTEM, a cada minuto).
#>
[CmdletBinding()]
param(
    [string]$BaseDir = "$env:ProgramData\Bilhetador"
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$AgentVersion = '1.1.0'
$LogName      = 'Microsoft-Windows-PrintService/Operational'
$ConfigPath   = Join-Path $BaseDir 'agent.json'
$KeyPath      = Join-Path $BaseDir 'agent.key'
$StatePath    = Join-Path $BaseDir 'state.json'
$QueueDir     = Join-Path $BaseDir 'queue'
$LogPath      = Join-Path $BaseDir 'logs\agent.log'
$CorrelationWindow = 2000   # registros relidos para encontrar o 805 de cada 307
$MaxQueueFiles     = 5000
$InventoryEveryMin = 60     # inventário das impressoras (Get-Printer) a cada hora

Add-Type -AssemblyName System.Security
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

function Write-Log([string]$Message, [string]$Level = 'INFO') {
    $dir = Split-Path $LogPath
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    if ((Test-Path $LogPath) -and (Get-Item $LogPath).Length -gt 10MB) {
        Move-Item $LogPath "$LogPath.1" -Force
    }
    "{0:yyyy-MM-dd HH:mm:ss} [{1}] {2}" -f (Get-Date), $Level, $Message | Add-Content -Path $LogPath -Encoding UTF8
}

function Get-ApiKey {
    $protected = [IO.File]::ReadAllBytes($KeyPath)
    $bytes = [Security.Cryptography.ProtectedData]::Unprotect(
        $protected, $null, [Security.Cryptography.DataProtectionScope]::LocalMachine)
    return [Text.Encoding]::UTF8.GetString($bytes)
}

function Get-State {
    if (Test-Path $StatePath) { return Get-Content $StatePath -Raw | ConvertFrom-Json }
    return [pscustomobject]@{ LastRecordId = [long]0 }
}

function Save-State($State) {
    $tmp = "$StatePath.tmp"
    $State | ConvertTo-Json | Set-Content -Path $tmp -Encoding UTF8
    Move-Item $tmp $StatePath -Force   # escrita atômica
}

function Get-EventData($Event) {
    # Converte <UserData><Elemento><Campo>valor</Campo>...</Elemento></UserData> em hashtable
    [xml]$xml = $Event.ToXml()
    $data = @{}
    $root = $xml.Event.UserData.FirstChild
    if ($null -ne $root) {
        foreach ($node in $root.ChildNodes) { $data[$node.LocalName] = $node.InnerText }
    }
    return $data
}

function ConvertTo-IntOrNull($Value) {
    $n = 0
    if ([int]::TryParse([string]$Value, [ref]$n)) { return $n }
    return $null
}

function Read-PrintJobs([long]$LastRecordId) {
    $from = [Math]::Max(0, $LastRecordId - $CorrelationWindow)
    $xpath = "*[System[(EventID=307 or EventID=805) and EventRecordID > $from]]"
    try {
        $events = Get-WinEvent -LogName $LogName -FilterXPath $xpath -ErrorAction Stop |
            Sort-Object RecordId
    } catch {
        if ($_.FullyQualifiedErrorId -like 'NoMatchingEventsFound*') {
            return ,(New-Object System.Collections.Generic.List[object])
        }
        throw
    }

    $render = @{}   # JobId -> último 805 visto
    $jobs = New-Object System.Collections.Generic.List[object]
    foreach ($ev in $events) {
        $d = Get-EventData $ev
        if ($ev.Id -eq 805) {
            $render[[string]$d['JobId']] = $d
            continue
        }
        if ($ev.RecordId -le $LastRecordId) { continue }   # 307 já processado

        # 307: Param1=JobId Param2=Documento Param3=Usuário Param4=Estação Param5=Impressora
        #      Param6=Porta Param7=Bytes Param8=Páginas
        $jobId = [string]$d['Param1']
        $diag = $render[$jobId]
        $copies = 1
        $color = $null
        if ($null -ne $diag) {
            $c = ConvertTo-IntOrNull $diag['Copies']
            if ($c -and $c -gt 0) { $copies = $c }
            $mode = ConvertTo-IntOrNull $diag['Color']
            if ($mode -eq 2) { $color = $true } elseif ($mode -eq 1) { $color = $false }
            $render.Remove($jobId)
        }
        $client = ([string]$d['Param4']) -replace '^\\\\', ''
        $jobs.Add([ordered]@{
            record_id  = [long]$ev.RecordId
            job_id     = ConvertTo-IntOrNull $jobId
            document   = [string]$d['Param2']
            user       = [string]$d['Param3']
            client     = $client
            printer    = [string]$d['Param5']
            port       = [string]$d['Param6']
            size_bytes = ConvertTo-IntOrNull $d['Param7']
            pages      = [Math]::Max(0, [int](ConvertTo-IntOrNull $d['Param8']))
            copies     = $copies
            color      = $color
            duplex     = $null
            printed_at = $ev.TimeCreated.ToUniversalTime().ToString('o')
        })
    }
    return ,$jobs
}

function Send-Json([string]$Path, $Body, $Config, [string]$ApiKey) {
    $json = $Body | ConvertTo-Json -Depth 5 -Compress
    $params = @{
        Uri         = ($Config.ApiUrl.TrimEnd('/') + $Path)
        Method      = 'Post'
        Body        = [Text.Encoding]::UTF8.GetBytes($json)
        ContentType = 'application/json; charset=utf-8'
        Headers     = @{ 'X-Agent-Key' = $ApiKey }
        TimeoutSec  = 30
        UseBasicParsing = $true
    }
    return Invoke-RestMethod @params
}

function Get-PrinterInventory {
    # Inventário no estilo das soluções comerciais: driver, porta/IP, compartilhamento, cor e duplex padrão
    Import-Module PrintManagement -ErrorAction Stop
    $ports = @{}
    foreach ($p in Get-PrinterPort -ErrorAction SilentlyContinue) {
        $addr = $null
        if ($p.PSObject.Properties['PrinterHostAddress']) { $addr = $p.PrinterHostAddress }
        $ports[$p.Name] = $addr
    }
    $list = New-Object System.Collections.Generic.List[object]
    foreach ($pr in Get-Printer -ErrorAction Stop) {
        $color = $null
        $duplex = $null
        try {
            $cfg = Get-PrintConfiguration -PrinterName $pr.Name -ErrorAction Stop
            $color = [bool]$cfg.Color
            $duplex = [string]$cfg.DuplexingMode
        } catch { }   # impressora offline ou driver sem suporte: segue sem esses campos
        $hostAddr = $ports[$pr.PortName]
        if (-not $hostAddr -and $pr.PortName -match '^IP_(.+)$') { $hostAddr = $Matches[1] }
        $list.Add([ordered]@{
            name           = [string]$pr.Name
            driver         = [string]$pr.DriverName
            port_name      = [string]$pr.PortName
            host_address   = $hostAddr
            share_name     = [string]$pr.ShareName
            shared         = [bool]$pr.Shared
            location       = [string]$pr.Location
            comment        = [string]$pr.Comment
            color_capable  = $color
            duplex_default = $duplex
            status         = [string]$pr.PrinterStatus
        })
    }
    return ,$list
}

function Send-Inventory($State, $Config, [string]$ApiKey) {
    $last = [datetime]::MinValue
    if ($State.PSObject.Properties['LastInventory'] -and $State.LastInventory) {
        $last = [datetime]::Parse([string]$State.LastInventory, [Globalization.CultureInfo]::InvariantCulture)
    }
    if (((Get-Date).ToUniversalTime() - $last).TotalMinutes -lt $InventoryEveryMin) { return }
    $printers = Get-PrinterInventory
    $r = Send-Json '/api/v1/agent/printers' ([ordered]@{ agent_version = $AgentVersion; printers = $printers.ToArray() }) $Config $ApiKey
    Write-Log ("Inventário enviado: {0} impressoras" -f $r.printers)
    $State | Add-Member -NotePropertyName LastInventory -NotePropertyValue ((Get-Date).ToUniversalTime().ToString('o')) -Force
}

function Send-Queue($Config, [string]$ApiKey) {
    if (-not (Test-Path $QueueDir)) { return }
    foreach ($file in Get-ChildItem $QueueDir -Filter '*.json' | Sort-Object Name) {
        $batch = Get-Content $file.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
        $r = Send-Json '/api/v1/agent/jobs' $batch $Config $ApiKey
        Remove-Item $file.FullName -Force
        Write-Log ("Fila reenviada {0}: {1} aceitos, {2} duplicados" -f $file.Name, $r.accepted, $r.duplicates)
    }
}

function Save-ToQueue($Batch) {
    if (-not (Test-Path $QueueDir)) { New-Item -ItemType Directory -Path $QueueDir -Force | Out-Null }
    if ((Get-ChildItem $QueueDir -Filter '*.json').Count -ge $MaxQueueFiles) {
        throw "Fila local cheia ($MaxQueueFiles lotes). Verifique a conectividade com a API."
    }
    $name = '{0:yyyyMMddHHmmssfff}-{1}.json' -f (Get-Date), ([guid]::NewGuid().ToString('N').Substring(0, 6))
    $Batch | ConvertTo-Json -Depth 5 -Compress | Set-Content -Path (Join-Path $QueueDir $name) -Encoding UTF8
}

# ---------------- execução ----------------
$mutex = New-Object Threading.Mutex($false, 'Global\BilhetadorAgent')
if (-not $mutex.WaitOne(0)) { exit 0 }   # execução anterior ainda ativa
try {
    $config = Get-Content $ConfigPath -Raw | ConvertFrom-Json
    $apiKey = Get-ApiKey
    $batchSize = if ($config.BatchSize) { [int]$config.BatchSize } else { 500 }
    $state = Get-State

    $apiUp = $true
    try { Send-Queue $config $apiKey } catch { $apiUp = $false; Write-Log "API indisponível ao reenviar fila: $($_.Exception.Message)" 'WARN' }

    $jobs = Read-PrintJobs ([long]$state.LastRecordId)
    for ($i = 0; $i -lt $jobs.Count; $i += $batchSize) {
        $slice = $jobs.GetRange($i, [Math]::Min($batchSize, $jobs.Count - $i))
        $batch = [ordered]@{ agent_version = $AgentVersion; jobs = $slice.ToArray() }
        $sent = $false
        if ($apiUp) {
            try {
                $r = Send-Json '/api/v1/agent/jobs' $batch $config $apiKey
                Write-Log ("Lote enviado: {0} aceitos, {1} duplicados" -f $r.accepted, $r.duplicates)
                $sent = $true
            } catch {
                $apiUp = $false
                Write-Log "Falha no envio, gravando na fila local: $($_.Exception.Message)" 'WARN'
            }
        }
        if (-not $sent) { Save-ToQueue $batch }
        $state.LastRecordId = [long]$slice[$slice.Count - 1].record_id
        Save-State $state
    }

    if ($apiUp) {
        try { Send-Inventory $state $config $apiKey; Save-State $state }
        catch { Write-Log "Inventário falhou: $($_.Exception.Message)" 'WARN' }
        try { Send-Json '/api/v1/agent/heartbeat' @{ agent_version = $AgentVersion } $config $apiKey | Out-Null }
        catch { Write-Log "Heartbeat falhou: $($_.Exception.Message)" 'WARN' }
    }
} catch {
    Write-Log "Erro na coleta: $($_.Exception.Message)" 'ERROR'
    exit 1
} finally {
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
