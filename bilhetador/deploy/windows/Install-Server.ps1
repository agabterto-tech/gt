<#
.SYNOPSIS
    Instala o servidor central do Bilhetador (painel + API) no Windows 10/11 ou Windows Server 2016+,
    sem Docker.

.DESCRIPTION
    - Cria C:\Bilhetador com ambiente Python isolado (venv) e instala as dependências;
    - Gera a configuração (.env) com chave secreta e senha do administrador local;
    - Configura HTTPS com o seu certificado .pfx ou, na falta dele, um autoassinado;
    - Registra a tarefa "Bilhetador Server" (inicia com o Windows, conta NETWORK SERVICE)
      e a tarefa diária de sincronização com o AD;
    - Libera a porta no Firewall do Windows.

    Pré-requisito: Python 3.12+ instalado PARA TODOS OS USUÁRIOS:
        winget install Python.Python.3.13 --scope machine

.EXAMPLE
    # Teste rápido com dados fictícios (SQLite + certificado autoassinado)
    .\Install-Server.ps1 -Demo

.EXAMPLE
    # Produção com certificado da CA interna e PostgreSQL
    .\Install-Server.ps1 -HostName bilhetador.empresa.local -CertPfx C:\certs\bilhetador.pfx -Database postgres
#>
#Requires -RunAsAdministrator
[CmdletBinding()]
param(
    [string]$InstallDir = 'C:\Bilhetador',
    [string]$HostName = $env:COMPUTERNAME,
    [int]$Port = 443,
    [string]$CertPfx,
    [ValidateSet('sqlite', 'postgres')][string]$Database = 'sqlite',
    [string]$PgHost = 'localhost',
    [int]$PgPort = 5432,
    [switch]$Demo
)

$ErrorActionPreference = 'Stop'
$SourceDir = Resolve-Path (Join-Path $PSScriptRoot '..\..\server')
$AppDir    = Join-Path $InstallDir 'app'
$VenvDir   = Join-Path $InstallDir 'venv'
$DataDir   = Join-Path $InstallDir 'data'
$CertDir   = Join-Path $InstallDir 'certs'
$LogDir    = Join-Path $InstallDir 'logs'
$Python    = Join-Path $VenvDir 'Scripts\python.exe'
$EnvFile   = Join-Path $AppDir '.env'
$NetworkService = New-Object Security.Principal.SecurityIdentifier('S-1-5-20')

function Step([string]$Text) { Write-Host "`n==> $Text" -ForegroundColor Green }

function Invoke-App([string[]]$Arguments, [string]$StdIn) {
    Push-Location $AppDir
    try {
        if ($PSBoundParameters.ContainsKey('StdIn')) { $out = $StdIn | & $Python @Arguments }
        else { $out = & $Python @Arguments }
        if ($LASTEXITCODE -ne 0) { throw "Falha ao executar: python $($Arguments -join ' ')" }
        return $out
    } finally { Pop-Location }
}

function Find-Python {
    foreach ($candidate in @('py -3', 'python')) {
        $exe, $arg = $candidate.Split(' ')
        if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
        $path = & $exe $arg -c "import sys; print(sys.executable if sys.version_info >= (3, 12) else '')" 2>$null
        if ($LASTEXITCODE -eq 0 -and $path -and $path -notmatch 'WindowsApps') { return $path.Trim() }
    }
    throw "Python 3.12+ não encontrado. Instale com: winget install Python.Python.3.13 --scope machine (e abra um novo PowerShell)"
}

function Set-RestrictedAcl([string]$Path, [string]$NetworkServiceRights) {
    $acl = Get-Acl $Path
    $acl.SetAccessRuleProtection($true, $false)
    $acl.Access | ForEach-Object { [void]$acl.RemoveAccessRule($_) }
    $inherit = if ((Get-Item $Path).PSIsContainer) { 'ContainerInherit,ObjectInherit' } else { 'None' }
    foreach ($sid in 'S-1-5-18', 'S-1-5-32-544') {
        $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule(
            (New-Object Security.Principal.SecurityIdentifier($sid)), 'FullControl', $inherit, 'None', 'Allow')))
    }
    if ($NetworkServiceRights) {
        $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule(
            $NetworkService, $NetworkServiceRights, $inherit, 'None', 'Allow')))
    }
    Set-Acl -Path $Path -AclObject $acl
}

# ------------------------------------------------------------------------------------------
Step '1/8 Verificando Python'
$BasePython = Find-Python
if ($BasePython -like "$env:USERPROFILE*") {
    throw "O Python está instalado só para o seu usuário ($BasePython). Reinstale com: winget install Python.Python.3.13 --scope machine"
}
Write-Host "Python: $BasePython"

Step '2/8 Copiando aplicação'
New-Item -ItemType Directory -Force -Path $InstallDir, $AppDir, $DataDir, $CertDir, $LogDir | Out-Null
Get-ScheduledTask -TaskName 'Bilhetador Server' -ErrorAction SilentlyContinue | Stop-ScheduledTask
Copy-Item (Join-Path $SourceDir 'app') $AppDir -Recurse -Force
Copy-Item (Join-Path $SourceDir 'requirements.txt') $AppDir -Force

Step '3/8 Criando ambiente Python e instalando dependências (pode levar alguns minutos)'
if (-not (Test-Path $Python)) { & $BasePython -m venv $VenvDir; if ($LASTEXITCODE) { throw 'Falha ao criar venv' } }
& $Python -m pip install --upgrade pip --quiet --disable-pip-version-check
& $Python -m pip install -r (Join-Path $AppDir 'requirements.txt') --quiet --disable-pip-version-check
if ($LASTEXITCODE) { throw 'Falha ao instalar dependências (verifique acesso à internet/proxy)' }

Step '4/8 Banco de dados'
if ($Database -eq 'sqlite') {
    $DbUrl = 'sqlite:///' + ((Join-Path $DataDir 'bilhetador.db') -replace '\\', '/')
    Write-Host "SQLite em $DataDir (indicado para teste/homologação; para produção use -Database postgres)"
} else {
    $psql = Get-ChildItem 'C:\Program Files\PostgreSQL\*\bin\psql.exe' -ErrorAction SilentlyContinue |
        Sort-Object FullName -Descending | Select-Object -First 1
    if (-not $psql) { throw 'psql.exe não encontrado. Instale o PostgreSQL 16 para Windows (instalador EDB) e rode novamente.' }
    $pgAdmin = Read-Host 'Senha do usuário "postgres" (definida na instalação do PostgreSQL)' -AsSecureString
    $env:PGPASSWORD = [Runtime.InteropServices.Marshal]::PtrToStringAuto(
        [Runtime.InteropServices.Marshal]::SecureStringToBSTR($pgAdmin))
    $dbPass = -join ((1..32) | ForEach-Object { '{0:x}' -f (Get-Random -Maximum 16) })
    $exists = & $psql.FullName -h $PgHost -p $PgPort -U postgres -tAc "SELECT 1 FROM pg_roles WHERE rolname='bilhetador'"
    if ($LASTEXITCODE) { throw 'Não foi possível conectar ao PostgreSQL com o usuário postgres.' }
    $verb = if ($exists -match '1') { 'ALTER' } else { 'CREATE' }
    & $psql.FullName -h $PgHost -p $PgPort -U postgres -c "$verb ROLE bilhetador LOGIN PASSWORD '$dbPass'" | Out-Null
    $hasDb = & $psql.FullName -h $PgHost -p $PgPort -U postgres -tAc "SELECT 1 FROM pg_database WHERE datname='bilhetador'"
    if ($hasDb -notmatch '1') {
        & $psql.FullName -h $PgHost -p $PgPort -U postgres -c 'CREATE DATABASE bilhetador OWNER bilhetador' | Out-Null
    }
    Remove-Item Env:\PGPASSWORD
    $DbUrl = "postgresql+psycopg://bilhetador:$dbPass@${PgHost}:$PgPort/bilhetador"
}

Step '5/8 Certificado HTTPS'
$CertFile = Join-Path $CertDir 'bilhetador.crt'
$KeyFile  = Join-Path $CertDir 'bilhetador.key'
if ($CertPfx) {
    $pfxPass = Read-Host "Senha do arquivo $CertPfx" -AsSecureString
    $env:BILHETADOR_PFX_PASSWORD = [Runtime.InteropServices.Marshal]::PtrToStringAuto(
        [Runtime.InteropServices.Marshal]::SecureStringToBSTR($pfxPass))
    $env:BILHETADOR_SECRET_KEY = 'install'
    Invoke-App @('-m', 'app.cli', 'pfx-to-pem', (Resolve-Path $CertPfx), $CertDir)
    Remove-Item Env:\BILHETADOR_PFX_PASSWORD
} elseif (-not (Test-Path $CertFile)) {
    Write-Host "Gerando certificado autoassinado para $HostName (agentes precisarão confiar nele)"
    $cert = New-SelfSignedCertificate -DnsName $HostName, "$HostName.$env:USERDNSDOMAIN".TrimEnd('.'), 'localhost' `
        -CertStoreLocation Cert:\LocalMachine\My -NotAfter (Get-Date).AddYears(3) -KeyExportPolicy Exportable `
        -FriendlyName 'Bilhetador'
    $tmpPass = [guid]::NewGuid().ToString()
    $tmpPfx = Join-Path $CertDir 'selfsigned.pfx'
    Export-PfxCertificate -Cert $cert -FilePath $tmpPfx -Password (ConvertTo-SecureString $tmpPass -AsPlainText -Force) | Out-Null
    Export-Certificate -Cert $cert -FilePath (Join-Path $InstallDir 'bilhetador-ca.cer') | Out-Null
    $env:BILHETADOR_PFX_PASSWORD = $tmpPass
    $env:BILHETADOR_SECRET_KEY = 'install'
    Invoke-App @('-m', 'app.cli', 'pfx-to-pem', $tmpPfx, $CertDir)
    Remove-Item Env:\BILHETADOR_PFX_PASSWORD, $tmpPfx
    Write-Host "Certificado público para os agentes: $InstallDir\bilhetador-ca.cer"
}

Step '6/8 Configuração (.env)'
$env:BILHETADOR_SECRET_KEY = 'install'
if (-not (Test-Path $EnvFile)) {
    do {
        $adminPass = Read-Host 'Defina a senha do administrador local "admin" (mín. 12 caracteres)' -AsSecureString
        $plain = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($adminPass))
    } while ($plain.Length -lt 12)
    $adminHash = Invoke-App @('-m', 'app.cli', 'hash-password', '--stdin') $plain
    $plain = $null
    $secret = Invoke-App @('-m', 'app.cli', 'new-secret')
    @"
# Gerado por Install-Server.ps1 em $(Get-Date -Format 'dd/MM/yyyy HH:mm'). Não compartilhe este arquivo.
BILHETADOR_DATABASE_URL=$DbUrl
BILHETADOR_SECRET_KEY=$secret
BILHETADOR_ADMIN_USERNAME=admin
BILHETADOR_ADMIN_PASSWORD_HASH=$adminHash
BILHETADOR_TIMEZONE=America/Sao_Paulo
BILHETADOR_COOKIE_SECURE=true
# Cópias das impressões (rodízio configurado no painel)
BILHETADOR_ARCHIVE_DIR=$DataDir\archive

# Active Directory: preencha e reinicie a tarefa "Bilhetador Server"
#BILHETADOR_LDAP_URL=ldaps://dc01.empresa.local
#BILHETADOR_LDAP_BASE_DN=DC=empresa,DC=local
#BILHETADOR_LDAP_UPN_SUFFIX=empresa.local
#BILHETADOR_LDAP_BIND_DN=CN=svc-bilhetador,OU=Servicos,DC=empresa,DC=local
#BILHETADOR_LDAP_BIND_PASSWORD=
#BILHETADOR_LDAP_ADMIN_GROUP_DN=CN=GG-Bilhetador-Admin,OU=Grupos,DC=empresa,DC=local
#BILHETADOR_LDAP_VIEWER_GROUP_DN=CN=GG-Bilhetador-Consulta,OU=Grupos,DC=empresa,DC=local
#BILHETADOR_LDAP_COST_CENTER_ATTR=extensionAttribute1

# Tarifas padrão (R$/página)
BILHETADOR_DEFAULT_COST_MONO=0.08
BILHETADOR_DEFAULT_COST_COLOR=0.45
"@ | Set-Content -Path $EnvFile -Encoding UTF8
} else {
    Write-Host '.env existente mantido (atualização).'
}
Remove-Item Env:\BILHETADOR_SECRET_KEY -ErrorAction SilentlyContinue

# Cria as tabelas e, se pedido, dados fictícios
Invoke-App @('-c', 'from app.db import init_db; init_db()')
if ($Demo) { Invoke-App @('-m', 'app.cli', 'seed-demo') -ErrorAction SilentlyContinue }

Step '7/8 Permissões, firewall e tarefas agendadas'
Set-RestrictedAcl $InstallDir 'ReadAndExecute'
Set-RestrictedAcl $DataDir 'Modify'
Set-RestrictedAcl $LogDir 'Modify'
Set-RestrictedAcl $CertDir 'Read'
Set-RestrictedAcl $EnvFile 'Read'

if (-not (Get-NetFirewallRule -DisplayName 'Bilhetador HTTPS' -ErrorAction SilentlyContinue)) {
    New-NetFirewallRule -DisplayName 'Bilhetador HTTPS' -Direction Inbound -Protocol TCP -LocalPort $Port -Action Allow | Out-Null
}

$runCmd = Join-Path $InstallDir 'run-server.cmd'
@"
@echo off
cd /d "$AppDir"
"$Python" -m uvicorn app.main:app --host 0.0.0.0 --port $Port --ssl-certfile "$CertFile" --ssl-keyfile "$KeyFile" --proxy-headers >> "$LogDir\server.log" 2>&1
"@ | Set-Content -Path $runCmd -Encoding ASCII

$principal = New-ScheduledTaskPrincipal -UserId 'NT AUTHORITY\NETWORK SERVICE' -LogonType ServiceAccount
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName 'Bilhetador Server' -Description 'Painel e API do Bilhetador' -Force `
    -Action (New-ScheduledTaskAction -Execute $runCmd) -Trigger (New-ScheduledTaskTrigger -AtStartup) `
    -Principal $principal -Settings $settings | Out-Null

$syncCmd = Join-Path $InstallDir 'ad-sync.cmd'
@"
@echo off
cd /d "$AppDir"
"$Python" -m app.cli ad-sync >> "$LogDir\ad-sync.log" 2>&1
"@ | Set-Content -Path $syncCmd -Encoding ASCII
Register-ScheduledTask -TaskName 'Bilhetador AD Sync' -Description 'Sincroniza usuários e setores do AD' -Force `
    -Action (New-ScheduledTaskAction -Execute $syncCmd) -Trigger (New-ScheduledTaskTrigger -Daily -At '06:00') `
    -Principal $principal | Out-Null

Step '8/8 Iniciando'
Start-ScheduledTask -TaskName 'Bilhetador Server'
$ok = $false
foreach ($i in 1..20) {
    Start-Sleep -Seconds 2
    try {
        # Ignora a validação só neste teste local (o certificado pode ser autoassinado)
        $r = & curl.exe -sk "https://localhost:$Port/healthz"
        if ($r -match '"ok"') { $ok = $true; break }
    } catch { }
}
if ($ok) {
    Write-Host "`nBilhetador no ar: https://${HostName}:$Port  (usuário: admin)" -ForegroundColor Green
} else {
    Write-Warning "O servidor não respondeu. Veja $LogDir\server.log"
}
