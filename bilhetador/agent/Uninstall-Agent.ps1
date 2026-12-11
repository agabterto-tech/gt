#Requires -RunAsAdministrator
[CmdletBinding()]
param([string]$BaseDir = "$env:ProgramData\Bilhetador", [switch]$KeepData)
Stop-ScheduledTask -TaskName 'Bilhetador Control' -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName 'Bilhetador Control' -Confirm:$false -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName 'Bilhetador Agent' -Confirm:$false -ErrorAction SilentlyContinue
# Desligue o controle das filas no painel antes; trabalhos que ficaram pausados são retomados aqui
Get-Printer | ForEach-Object { Get-PrintJob -PrinterName $_.Name -ErrorAction SilentlyContinue } |
    Where-Object { "$($_.JobStatus)" -match 'Paused' } | ForEach-Object { Resume-PrintJob -InputObject $_ -ErrorAction SilentlyContinue }
# Cópias das impressões: desliga "Manter documentos impressos" só nas filas que o agente ligou
$statePath = Join-Path $BaseDir 'state.json'
if (Test-Path $statePath) {
    $st = Get-Content $statePath -Raw | ConvertFrom-Json
    if ($st.PSObject.Properties['ArchiveKeptPrinters']) {
        foreach ($name in @($st.ArchiveKeptPrinters)) {
            Get-PrintJob -PrinterName $name -ErrorAction SilentlyContinue | Where-Object { "$($_.JobStatus)" -match 'Printed|Retained' } |
                ForEach-Object { Remove-PrintJob -InputObject $_ -ErrorAction SilentlyContinue }
            Set-Printer -Name $name -KeepPrintedJobs $false -ErrorAction SilentlyContinue
        }
    }
}
if (-not $KeepData) { Remove-Item $BaseDir -Recurse -Force -ErrorAction SilentlyContinue }
Write-Host 'Agente removido. O log PrintService/Operational permanece habilitado.'
