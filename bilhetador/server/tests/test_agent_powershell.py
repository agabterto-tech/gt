"""Testes das funções do agente PowerShell (rodam só onde houver pwsh; no CI sem pwsh são pulados).

Carregam apenas as funções do Bilhetador-Agent.ps1, sem executar a coleta, com Set-StrictMode ligado
como no agente. Os formatos simulam o que o Windows PowerShell 5.1 devolve no ConvertFrom-Json.
"""
import shutil
import subprocess
from pathlib import Path

import pytest

AGENT = Path(__file__).resolve().parents[2] / "agent" / "Bilhetador-Agent.ps1"
PWSH = shutil.which("pwsh") or (shutil.which("/tmp/pwsh/pwsh") if Path("/tmp/pwsh/pwsh").exists() else None)

pytestmark = pytest.mark.skipif(PWSH is None, reason="pwsh não instalado")

LOADER = f"""
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$ast = [System.Management.Automation.Language.Parser]::ParseFile('{AGENT}', [ref]$null, [ref]$null)
foreach ($f in $ast.FindAll({{ $args[0] -is [System.Management.Automation.Language.FunctionDefinitionAst] }}, $false)) {{
    Invoke-Expression $f.Extent.Text }}
function Write-Log {{ param($m, $l) }}
"""


def run(script: str) -> str:
    out = subprocess.run([PWSH, "-NoProfile", "-NonInteractive", "-Command", LOADER + script],
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr + out.stdout
    return out.stdout.strip()


def test_pending_list_handles_powershell_51_shapes():
    out = run("""
$a = [pscustomobject]@{ record_id = 1; job_id = 7; printer = 'P1'; size_bytes = 10; printed_at = '2026-12-10T22:00:00Z'; tries = 0 }
$b = [pscustomobject]@{ record_id = 2; printer = 'P2'; printed_at = '2026-12-10T22:01:00Z' }
"vazio-5.1=" + (ConvertTo-PendingList (,@())).Count            # "[]" no 5.1: array vazio como um item
"um-5.1=" + (ConvertTo-PendingList (,@($a))).Count             # array inteiro como um item
"dois=" + (ConvertTo-PendingList @($a, $b)).Count              # PowerShell 7: itens enumerados
"incompleto=" + (ConvertTo-PendingList @([pscustomobject]@{ foo = 1 })).Count
$l = ConvertTo-PendingList @($b)
"defaults=" + $l[0].tries + "," + ($null -eq $l[0].job_id) + "," + $l[0].printed_at
""")
    assert out.splitlines() == ["vazio-5.1=0", "um-5.1=1", "dois=2", "incompleto=0", "defaults=0,True,2026-12-10T22:01:00Z"]


def test_pending_file_roundtrip(tmp_path):
    out = run(f"""
$ArchivePendingPath = '{tmp_path / "pending.json"}'
$empty = New-Object System.Collections.Generic.List[object]
Save-ArchivePending $empty
"apos-vazio=" + (Get-ArchivePending).Count
$l = New-Object System.Collections.Generic.List[object]
$l.Add([pscustomobject]@{{ record_id = 5; job_id = 3; printer = 'P'; size_bytes = 1; printed_at = 'x'; tries = 2 }})
Save-ArchivePending $l
$r = Get-ArchivePending
"um=" + $r.Count + "," + $r[0].tries
Set-Content $ArchivePendingPath 'lixo{{'
"ilegivel=" + (Get-ArchivePending).Count
""")
    assert out.splitlines() == ["apos-vazio=0", "um=1,2", "ilegivel=0"]


def test_only_shared_local_queues_keep_jobs():
    out = run("""
$cases = @(
  [pscustomobject]@{ Name = 'FINANCEIRO-CA'; Shared = $true; Type = 'Local' },
  [pscustomobject]@{ Name = 'RH-CA'; Shared = $false; Type = 'Local' },
  [pscustomobject]@{ Name = 'Microsoft Print to PDF (1 redirecionada)'; Shared = $true; Type = 'Local' },
  [pscustomobject]@{ Name = 'ENF-2PAV-HU2 em Srv-prints-hu2 (4 redirecionada)'; Shared = $true; Type = 'Local' },
  [pscustomobject]@{ Name = 'Fax'; Shared = $true; Type = 'Local' },
  [pscustomobject]@{ Name = 'Microsoft XPS Document Writer'; Shared = $true; Type = 'Local' },
  [pscustomobject]@{ Name = '\\\\outro\\fila'; Shared = $true; Type = 'Connection' })
($cases | ForEach-Object { "$($_.Name)=$(Test-ArchivePrinter $_)" }) -join '|'
""")
    got = dict(x.rsplit("=", 1) for x in out.split("|"))
    assert got == {"FINANCEIRO-CA": "True", "RH-CA": "False", "Microsoft Print to PDF (1 redirecionada)": "False",
                   "ENF-2PAV-HU2 em Srv-prints-hu2 (4 redirecionada)": "False", "Fax": "False",
                   "Microsoft XPS Document Writer": "False", "\\\\outro\\fila": "False"}


def test_sync_reverts_queues_turned_on_by_130():
    out = run("""
$global:set = @()
function Import-Module { }
function Get-Printer { @(
  [pscustomobject]@{ Name = 'FINANCEIRO-CA'; Shared = $true; Type = 'Local'; KeepPrintedJobs = $true },
  [pscustomobject]@{ Name = 'Fax'; Shared = $false; Type = 'Local'; KeepPrintedJobs = $true },
  [pscustomobject]@{ Name = 'COMPRAS-CA'; Shared = $true; Type = 'Local'; KeepPrintedJobs = $false }) }
function Set-Printer { param($Name, $KeepPrintedJobs, $ErrorAction) $global:set += "$Name=$KeepPrintedJobs" }
function Get-PrintJob { param($PrinterName, $ErrorAction) }
$state = [pscustomobject]@{ ArchiveKeptPrinters = @('FINANCEIRO-CA', 'Fax', 'Sumiu (2 redirecionada)') }
Sync-KeepPrintedJobs $true $state
"set=" + ($global:set -join ';')
"managed=" + (@($state.ArchiveKeptPrinters) -join ',')
""")
    assert out.splitlines() == ["set=Fax=False;COMPRAS-CA=True", "managed=FINANCEIRO-CA,COMPRAS-CA"]
