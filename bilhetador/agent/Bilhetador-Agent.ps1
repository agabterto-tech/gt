<#
.SYNOPSIS
    Agente coletor do Bilhetador para servidores de impressão Windows (Server 2016+).

.DESCRIPTION
    Lê o log Microsoft-Windows-PrintService/Operational:
      - Evento 307 (DocumentPrinted): usuário, estação, impressora, porta, bytes e páginas;
      - Evento 805 (RenderJobDiag): cópias e modo de cor (DEVMODE dmColor: 1 = PB, 2 = cor);
      - A cada hora, inventário das impressoras (driver, porta/IP, compartilhamento, cor, duplex padrão)
        e níveis de toner/insumos por SNMP (olePrn.OleSNMP, comunidade configurável em agent.json).
    Correlaciona 805 -> 307 pelo JobId, envia em lotes via HTTPS para a API central e mantém
    fila local (queue\) quando a API está indisponível. Reenvios são seguros: a API é idempotente
    pelo RecordId do evento 307.

    Cópias das impressões (opcional, instalado com -EnableArchive e ligado no painel): o agente liga
    "Manter documentos impressos" nas filas, envia o arquivo de spool de cada trabalho ao servidor
    central e em seguida remove o trabalho guardado da fila. O rodízio (padrão 30 dias) é feito no
    servidor central. Trabalhos guardados há mais de 24 h são removidos mesmo sem envio, para não
    encher o disco do servidor de impressão.

    Executado pela tarefa agendada criada por Install-Agent.ps1 (conta SYSTEM, a cada minuto).
#>
[CmdletBinding()]
param(
    [string]$BaseDir = "$env:ProgramData\Bilhetador"
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$AgentVersion = '1.3.1'
$LogName      = 'Microsoft-Windows-PrintService/Operational'
$ConfigPath   = Join-Path $BaseDir 'agent.json'
$KeyPath      = Join-Path $BaseDir 'agent.key'
$StatePath    = Join-Path $BaseDir 'state.json'
$QueueDir     = Join-Path $BaseDir 'queue'
$LogPath      = Join-Path $BaseDir 'logs\agent.log'
$CorrelationWindow = 2000   # registros relidos para encontrar o 805 de cada 307
$MaxQueueFiles     = 5000
$InventoryEveryMin = 60     # inventário das impressoras (Get-Printer + SNMP) a cada hora
$SnmpBudgetSec     = 240    # tempo máximo por rodada consultando impressoras via SNMP
$ArchiveDir        = Join-Path $BaseDir 'archive'
$ArchivePendingPath = Join-Path $BaseDir 'archive-pending.json'
$ArchiveBudgetSec  = 40     # tempo máximo por rodada enviando cópias (a tarefa roda a cada minuto)
$ArchiveMaxTries   = 30     # tentativas (1 por minuto) para achar o arquivo ou o trabalho no servidor central
$ArchiveMaxPending = 20000
$ArchiveLocalHours = 24     # trabalho guardado na fila há mais que isso é removido mesmo sem envio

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

function Get-SnmpTable($Snmp, [string]$Oid) {
    # GetTree devolve uma matriz [2,n] (OID, valor); indexamos pelo último número do OID
    $map = @{}
    try { $tree = $Snmp.GetTree($Oid) } catch { return $map }
    if ($null -eq $tree) { return $map }
    for ($i = 0; $i -le $tree.GetUpperBound(1); $i++) {
        $map[([string]$tree[0, $i]).Split('.')[-1]] = $tree[1, $i]
    }
    return $map
}

function Get-PrinterSupplies([string]$Ip, [string]$Community) {
    # Printer-MIB (RFC 3805): prtMarkerSupplies. Retorna $null quando a impressora não responde a SNMP.
    $kinds = @{ 3 = 'toner'; 21 = 'toner'; 9 = 'cilindro'; 15 = 'fusor'; 4 = 'residuo'; 5 = 'tinta'; 6 = 'tinta' }
    $snmp = New-Object -ComObject olePrn.OleSNMP
    try {
        $snmp.Open($Ip, $Community, 1, 2000)
        $desc = Get-SnmpTable $snmp '.1.3.6.1.2.1.43.11.1.1.6.1'
        if ($desc.Count -eq 0) { return $null }
        $type  = Get-SnmpTable $snmp '.1.3.6.1.2.1.43.11.1.1.5.1'
        $max   = Get-SnmpTable $snmp '.1.3.6.1.2.1.43.11.1.1.8.1'
        $level = Get-SnmpTable $snmp '.1.3.6.1.2.1.43.11.1.1.9.1'
        $out = New-Object System.Collections.Generic.List[object]
        foreach ($idx in $desc.Keys) {
            $name = (([string]$desc[$idx]) -replace '[^\x20-\x7E\u00C0-\u00FF]', '').Trim()
            if (-not $name) { continue }
            $m = ConvertTo-IntOrNull $max[$idx]
            $l = ConvertTo-IntOrNull $level[$idx]
            $pct = $null
            if ($m -gt 0 -and $null -ne $l -and $l -ge 0) { $pct = [int][Math]::Min(100, [Math]::Round(100.0 * $l / $m)) }
            $color = $null
            switch -Regex ($name.ToLower()) {
                'black|preto|negro|\bbk\b' { $color = 'preto'; break }
                'cyan|ciano'                 { $color = 'ciano'; break }
                'magenta'                    { $color = 'magenta'; break }
                'yellow|amarelo'             { $color = 'amarelo'; break }
            }
            $kind = $kinds[[int](ConvertTo-IntOrNull $type[$idx])]
            if (-not $kind) { $kind = 'outro' }
            $out.Add([ordered]@{ name = $name.Substring(0, [Math]::Min(255, $name.Length)); kind = $kind; color = $color; level_pct = $pct })
        }
        return ,$out
    } catch {
        return $null
    } finally {
        try { $snmp.Close() } catch { }
        [void][Runtime.InteropServices.Marshal]::ReleaseComObject($snmp)
    }
}

function Get-PrinterInventory($Config) {
    # Inventário no estilo das soluções comerciais: driver, porta/IP, compartilhamento, cor, duplex padrão e insumos
    Import-Module PrintManagement -ErrorAction Stop
    $snmpOn = $true
    if ($Config.PSObject.Properties['SnmpEnabled']) { $snmpOn = [bool]$Config.SnmpEnabled }
    $community = 'public'
    if ($Config.PSObject.Properties['SnmpCommunity'] -and $Config.SnmpCommunity) { $community = [string]$Config.SnmpCommunity }
    $clock = [Diagnostics.Stopwatch]::StartNew()
    $snmpCache = @{}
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
        $entry = [ordered]@{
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
        }
        if ($snmpOn -and $hostAddr -and $clock.Elapsed.TotalSeconds -lt $SnmpBudgetSec) {
            if (-not $snmpCache.ContainsKey($hostAddr)) { $snmpCache[$hostAddr] = Get-PrinterSupplies $hostAddr $community }
            if ($null -ne $snmpCache[$hostAddr]) { $entry['supplies'] = $snmpCache[$hostAddr].ToArray() }
        }
        $list.Add($entry)
    }
    return ,$list
}

function Send-Inventory($State, $Config, [string]$ApiKey) {
    $last = [datetime]::MinValue
    if ($State.PSObject.Properties['LastInventory'] -and $State.LastInventory) {
        $last = [datetime]::Parse([string]$State.LastInventory, [Globalization.CultureInfo]::InvariantCulture)
    }
    $every = $InventoryEveryMin
    if ($Config.PSObject.Properties['InventoryMinutes'] -and $Config.InventoryMinutes) { $every = [int]$Config.InventoryMinutes }
    if (((Get-Date).ToUniversalTime() - $last).TotalMinutes -lt $every) { return }
    $printers = Get-PrinterInventory $Config
    $r = Send-Json '/api/v1/agent/printers' ([ordered]@{ agent_version = $AgentVersion; printers = $printers.ToArray() }) $Config $ApiKey
    Write-Log ("Inventário enviado: {0} impressoras ({1} com níveis de insumo via SNMP)" -f $r.printers, @($printers | Where-Object { $_.Contains('supplies') }).Count)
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

# ---------------- cópias das impressões ----------------
function Test-ArchiveAllowed($Config) {
    # Dupla confirmação: instalado com -EnableArchive (agent.json) e ligado no painel
    return [bool]($Config.PSObject.Properties['ArchiveEnabled'] -and $Config.ArchiveEnabled)
}

function ConvertTo-PendingList($Parsed) {
    # No Windows PowerShell 5.1 o ConvertFrom-Json devolve o array inteiro como UM objeto (e "[]" vira um
    # array vazio dentro da lista). Os dois foreach achatam os dois casos e descartam itens incompletos.
    $list = New-Object System.Collections.Generic.List[object]
    foreach ($outer in @($Parsed)) {
        foreach ($item in @($outer)) {
            if ($null -ne $item -and $item -isnot [array] -and $item.PSObject.Properties['record_id'] -and
                $item.PSObject.Properties['printed_at'] -and $item.PSObject.Properties['printer']) {
                if (-not $item.PSObject.Properties['tries']) { $item | Add-Member -NotePropertyName tries -NotePropertyValue 0 }
                if (-not $item.PSObject.Properties['job_id']) { $item | Add-Member -NotePropertyName job_id -NotePropertyValue $null }
                if (-not $item.PSObject.Properties['size_bytes']) { $item | Add-Member -NotePropertyName size_bytes -NotePropertyValue $null }
                $list.Add($item)
            }
        }
    }
    return ,$list
}

function Get-ArchivePending {
    if (Test-Path $ArchivePendingPath) {
        $raw = Get-Content $ArchivePendingPath -Raw -Encoding UTF8
        if ($raw -and $raw.Trim()) {
            try { return ,(ConvertTo-PendingList ($raw | ConvertFrom-Json)) }
            catch { Write-Log "Cópias: lista de pendentes ilegível, recomeçando: $($_.Exception.Message)" 'WARN' }
        }
    }
    return ,(New-Object System.Collections.Generic.List[object])
}

function Save-ArchivePending($List) {
    $tmp = "$ArchivePendingPath.tmp"
    ConvertTo-Json -InputObject @($List.ToArray()) -Depth 3 -Compress | Set-Content -Path $tmp -Encoding UTF8
    Move-Item $tmp $ArchivePendingPath -Force
}

function Get-ManagedPrinters($State) {
    if ($State.PSObject.Properties['ArchiveKeptPrinters'] -and $State.ArchiveKeptPrinters) { return @($State.ArchiveKeptPrinters) }
    return @()
}

function Remove-KeptJobs([string[]]$Printers, [int]$OlderThanHours) {
    # Remove só trabalhos já impressos (guardados), nunca os que estão na fila esperando impressão
    $limit = (Get-Date).AddHours(-$OlderThanHours)
    $n = 0
    foreach ($name in $Printers) {
        foreach ($pj in @(Get-PrintJob -PrinterName $name -ErrorAction SilentlyContinue)) {
            if ("$($pj.JobStatus)" -match 'Printed|Retained' -and $pj.SubmittedTime -lt $limit) {
                Remove-PrintJob -InputObject $pj -ErrorAction SilentlyContinue
                $n++
            }
        }
    }
    if ($n) { Write-Log "Cópias: $n trabalho(s) guardado(s) removido(s) da fila sem envio" 'WARN' }
}

function Test-ArchivePrinter($Printer) {
    # Só filas compartilhadas do próprio servidor: fora impressoras redirecionadas de sessões RDP,
    # conexões com outros servidores, Fax e impressoras virtuais locais (PDF, XPS, OneNote).
    if (-not $Printer.Shared) { return $false }
    if ("$($Printer.Type)" -eq 'Connection') { return $false }
    if ($Printer.Name -match 'redirecionad|redirected|^Fax\b|^Microsoft (Print to PDF|XPS Document Writer)|OneNote') { return $false }
    return $true
}

function Sync-KeepPrintedJobs([bool]$On, $State) {
    # Liga "Manter documentos impressos" nas filas; ao desligar, só mexe nas que o próprio agente ligou
    Import-Module PrintManagement -ErrorAction Stop
    $managed = New-Object System.Collections.Generic.List[string]
    foreach ($n in Get-ManagedPrinters $State) { $managed.Add([string]$n) }
    if ($On) {
        $all = @(Get-Printer -ErrorAction Stop)
        $eligible = @($all | Where-Object { Test-ArchivePrinter $_ } | ForEach-Object { $_.Name })
        # Desfaz o que a 1.3.0 ligou em filas que não devem guardar trabalhos (redirecionadas, Fax, PDF...)
        foreach ($name in @($managed.ToArray())) {
            if ($eligible -notcontains $name) {
                if ($all | Where-Object { $_.Name -eq $name }) {
                    Remove-KeptJobs @($name) 0
                    try { Set-Printer -Name $name -KeepPrintedJobs $false -ErrorAction Stop; Write-Log "Cópias: desligado em $name (fila não compartilhada)" }
                    catch { Write-Log "Cópias: não foi possível desligar em ${name}: $($_.Exception.Message)" 'WARN' }
                }
                [void]$managed.Remove($name)
            }
        }
        foreach ($pr in $all | Where-Object { $eligible -contains $_.Name }) {
            if (-not $pr.KeepPrintedJobs) {
                try {
                    Set-Printer -Name $pr.Name -KeepPrintedJobs $true -ErrorAction Stop
                    if (-not $managed.Contains($pr.Name)) { $managed.Add($pr.Name) }
                    Write-Log "Cópias: 'Manter documentos impressos' ligado em $($pr.Name)"
                } catch { Write-Log "Cópias: não foi possível ligar em $($pr.Name): $($_.Exception.Message)" 'WARN' }
            }
        }
    } elseif ($managed.Count) {
        Remove-KeptJobs $managed.ToArray() 0
        foreach ($name in $managed) {
            try { Set-Printer -Name $name -KeepPrintedJobs $false -ErrorAction Stop; Write-Log "Cópias: desligado em $name" }
            catch { Write-Log "Cópias: não foi possível desligar em ${name}: $($_.Exception.Message)" 'WARN' }
        }
        $managed.Clear()
    }
    $State | Add-Member -NotePropertyName ArchiveKeptPrinters -NotePropertyValue @($managed.ToArray()) -Force
}

function Get-SpoolDir {
    $dir = $null
    try { $dir = (Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\Print\Printers' -ErrorAction Stop).DefaultSpoolDirectory } catch { }
    if (-not $dir) { $dir = Join-Path $env:windir 'System32\spool\PRINTERS' }
    return $dir
}

function Find-SpoolFile([string]$SpoolDir, $Item) {
    # 1) Trabalho guardado na fila com o mesmo número e horário: arquivo NNNNN.SPL do próprio trabalho
    $printedAt = [datetime]::Parse([string]$Item.printed_at, [Globalization.CultureInfo]::InvariantCulture,
        [Globalization.DateTimeStyles]::RoundtripKind).ToUniversalTime()
    if ($null -ne $Item.job_id) {
        $pj = Get-PrintJob -PrinterName $Item.printer -ID ([uint32]$Item.job_id) -ErrorAction SilentlyContinue
        if ($pj -and [Math]::Abs(($pj.SubmittedTime.ToUniversalTime() - $printedAt).TotalMinutes) -le 60) {
            $byId = Join-Path $SpoolDir ('{0:D5}.SPL' -f [int]$Item.job_id)
            if (Test-Path -LiteralPath $byId) { return $byId }
        }
    }
    # 2) Sem número confiável: arquivo do mesmo horário com o tamanho informado no evento 307, se for único
    if ($Item.size_bytes) {
        $cands = @(Get-ChildItem -LiteralPath $SpoolDir -Filter '*.SPL' -ErrorAction SilentlyContinue | Where-Object {
            $_.Length -eq [long]$Item.size_bytes -and [Math]::Abs(($_.LastWriteTimeUtc - $printedAt).TotalMinutes) -le 10 })
        if ($cands.Count -eq 1) { return $cands[0].FullName }
    }
    return $null
}

function Send-ArchiveFile($Config, [string]$ApiKey, [long]$RecordId, [string]$File) {
    $uri = $Config.ApiUrl.TrimEnd('/') + "/api/v1/agent/archive?record_id=$RecordId"
    try {
        $r = Invoke-WebRequest -Uri $uri -Method Post -InFile $File -ContentType 'application/octet-stream' `
            -Headers @{ 'X-Agent-Key' = $ApiKey } -TimeoutSec 300 -UseBasicParsing
        return [int]$r.StatusCode
    } catch {
        if ($_.Exception.PSObject.Properties['Response'] -and $_.Exception.Response) { return [int]$_.Exception.Response.StatusCode }
        throw
    }
}

function Add-ArchivePending($Jobs, $State, $Config) {
    # Anota os trabalhos lidos nesta rodada, mesmo com a API fora: a cópia segue depois do lote
    if (-not (Test-ArchiveAllowed $Config) -or $Jobs.Count -eq 0) { return }
    if (-not ($State.PSObject.Properties['ArchiveOn'] -and $State.ArchiveOn)) { return }
    $pending = Get-ArchivePending
    foreach ($j in $Jobs) {
        if ($pending.Count -ge $ArchiveMaxPending) { Write-Log 'Cópias: lista de pendentes cheia; trabalhos novos ficam sem cópia' 'WARN'; break }
        $pending.Add([pscustomobject]@{ record_id = $j.record_id; job_id = $j.job_id; printer = $j.printer
            size_bytes = $j.size_bytes; printed_at = $j.printed_at; tries = 0 })
    }
    Save-ArchivePending $pending
}

function Invoke-Archive($State, $Config, [string]$ApiKey) {
    if (-not (Test-ArchiveAllowed $Config)) { return }
    $remote = Invoke-RestMethod -Uri ($Config.ApiUrl.TrimEnd('/') + '/api/v1/agent/archive') -Method Get `
        -Headers @{ 'X-Agent-Key' = $ApiKey } -TimeoutSec 30 -UseBasicParsing
    Sync-KeepPrintedJobs ([bool]$remote.enabled) $State
    $State | Add-Member -NotePropertyName ArchiveOn -NotePropertyValue ([bool]$remote.enabled) -Force
    if (-not $remote.enabled) {
        if (Test-Path $ArchivePendingPath) { Remove-Item $ArchivePendingPath -Force }
        return
    }
    $pending = Get-ArchivePending
    $managed = Get-ManagedPrinters $State
    if (-not $remote.accepting) {
        Write-Log "Cópias: servidor central não está aceitando ($($remote.reason)); trabalhos ficam guardados até $ArchiveLocalHours h" 'WARN'
        Save-ArchivePending $pending
        Remove-KeptJobs $managed $ArchiveLocalHours
        return
    }
    if (-not (Test-Path $ArchiveDir)) { New-Item -ItemType Directory -Path $ArchiveDir -Force | Out-Null }
    $spoolDir = Get-SpoolDir
    $maxBytes = [long]$remote.max_file_mb * 1MB
    $left = New-Object System.Collections.Generic.List[object]
    $clock = [Diagnostics.Stopwatch]::StartNew()
    $sent = 0; $stop = $false
    foreach ($item in $pending) {
        if ($stop -or $clock.Elapsed.TotalSeconds -ge $ArchiveBudgetSec) { $left.Add($item); continue }
        $path = Find-SpoolFile $spoolDir $item
        if (-not $path) {
            $item.tries = [int]$item.tries + 1
            if ($item.tries -lt $ArchiveMaxTries) { $left.Add($item) }
            else { Write-Log "Cópias: arquivo de spool do trabalho $($item.job_id) ($($item.printer)) não encontrado; sem cópia" 'WARN' }
            continue
        }
        $tmp = Join-Path $ArchiveDir ([guid]::NewGuid().ToString('N') + '.spl')
        try {
            # Cópia com compartilhamento: o spooler pode manter o arquivo aberto
            $src = [IO.File]::Open($path, 'Open', 'Read', 'ReadWrite, Delete')
            try {
                if ($src.Length -gt $maxBytes) { $code = 413 }
                else {
                    $dst = [IO.File]::Create($tmp)
                    try { $src.CopyTo($dst) } finally { $dst.Dispose() }
                    $code = $null
                }
            } finally { $src.Dispose() }
            if ($null -eq $code) { $code = Send-ArchiveFile $Config $ApiKey ([long]$item.record_id) $tmp }
            switch ($code) {
                { $_ -in 200, 201 } { $sent++; Remove-PrintJob -PrinterName $item.printer -ID ([uint32]$item.job_id) -ErrorAction SilentlyContinue }
                413 { Write-Log "Cópias: trabalho $($item.job_id) acima de $($remote.max_file_mb) MB; sem cópia" 'WARN'
                      Remove-PrintJob -PrinterName $item.printer -ID ([uint32]$item.job_id) -ErrorAction SilentlyContinue }
                409 { $stop = $true }                       # desligado no painel durante a rodada
                507 { $stop = $true; $left.Add($item) }     # pouco espaço no servidor central
                default {
                    $item.tries = [int]$item.tries + 1
                    if ($item.tries -lt $ArchiveMaxTries) { $left.Add($item) }
                    else { Write-Log "Cópias: trabalho $($item.job_id) recusado ($code); sem cópia" 'WARN' }
                }
            }
        } catch {
            $item.tries = [int]$item.tries + 1
            if ($item.tries -lt $ArchiveMaxTries) { $left.Add($item) }
            Write-Log "Cópias: falha ao enviar o trabalho $($item.job_id): $($_.Exception.Message)" 'WARN'
        } finally {
            if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue }
        }
    }
    Save-ArchivePending $left
    if ($sent) { Write-Log "Cópias enviadas: $sent (pendentes: $($left.Count))" }
    Remove-KeptJobs $managed $ArchiveLocalHours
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
    try { Add-ArchivePending $jobs $state $config }
    catch { Write-Log "Cópias: falha ao anotar pendentes: $($_.Exception.Message)" 'WARN' }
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
        try { Invoke-Archive $state $config $apiKey; Save-State $state }
        catch { Write-Log "Cópias das impressões falharam: $($_.Exception.Message)" 'WARN' }
    }
} catch {
    Write-Log "Erro na coleta: $($_.Exception.Message)" 'ERROR'
    exit 1
} finally {
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
