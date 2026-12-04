#Requires -RunAsAdministrator
[CmdletBinding()]
param([string]$BaseDir = "$env:ProgramData\Bilhetador", [switch]$KeepData)
Unregister-ScheduledTask -TaskName 'Bilhetador Agent' -Confirm:$false -ErrorAction SilentlyContinue
if (-not $KeepData) { Remove-Item $BaseDir -Recurse -Force -ErrorAction SilentlyContinue }
Write-Host 'Agente removido. O log PrintService/Operational permanece habilitado.'
