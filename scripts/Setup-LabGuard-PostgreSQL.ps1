$ErrorActionPreference = "Stop"

trap {
    Write-Host "ERROR: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}

function Read-ValidatedValue {
    param(
        [string]$Prompt,
        [string]$Default,
        [string]$Pattern,
        [string]$ErrorMessage
    )

    while ($true) {
        $value = Read-Host "$Prompt [$Default]"
        if ([string]::IsNullOrWhiteSpace($value)) {
            $value = $Default
        }
        if ($value -match $Pattern) {
            return $value
        }
        Write-Host $ErrorMessage -ForegroundColor Red
    }
}

function Convert-SecureStringToPlainText {
    param([Security.SecureString]$Value)

    $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($Value)
    try {
        return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
    }
    finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
    }
}

function Invoke-Psql {
    param([string[]]$Arguments)

    & $script:PsqlPath @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "psql exited with code $LASTEXITCODE."
    }
}

$serverRoot = Join-Path $PSScriptRoot "..\labguard-server"
$serverRoot = [IO.Path]::GetFullPath($serverRoot)
$venvPython = Join-Path $serverRoot ".venv\Scripts\python.exe"
$envPath = Join-Path $serverRoot ".env"
$exampleEnvPath = Join-Path $serverRoot ".env.example"

if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
    throw "Server virtual environment not found. Follow labguard-server\README.md to create it first."
}
if (-not (Test-Path -LiteralPath $exampleEnvPath -PathType Leaf)) {
    throw "Server environment template not found: $exampleEnvPath"
}

& $venvPython -c "import alembic, dotenv, psycopg, labguard_server.cli" 2>$null
if ($LASTEXITCODE -ne 0) {
    throw "Server dependencies are missing. Run the server setup instructions before using this script."
}

$psqlCommand = Get-Command "psql.exe" -ErrorAction SilentlyContinue
if ($psqlCommand) {
    $script:PsqlPath = $psqlCommand.Source
}
else {
    $installedPsql = @(Get-ChildItem -Path "C:\Program Files\PostgreSQL\*\bin\psql.exe" -File -ErrorAction SilentlyContinue |
        Where-Object { $_.Directory.Parent.Name -match '^\d+$' } |
        Sort-Object { [version]($_.Directory.Parent.Name) } -Descending)
    if ($installedPsql.Count -gt 0) {
        $script:PsqlPath = $installedPsql[0].FullName
    }
}

if (-not $script:PsqlPath) {
    $providedPath = Read-Host "Path to psql.exe (install PostgreSQL first)"
    if (-not (Test-Path -LiteralPath $providedPath -PathType Leaf)) {
        throw "psql.exe was not found at the provided path."
    }
    $script:PsqlPath = (Resolve-Path -LiteralPath $providedPath).Path
}

Write-Host ""
Write-Host "This script configures an existing local PostgreSQL installation."
Write-Host "It does not install PostgreSQL or delete existing databases."
Write-Host "The LabGuard database role will be a non-superuser owner of only its database."
Write-Host ""

$hostName = Read-ValidatedValue "PostgreSQL host" "localhost" '^[A-Za-z0-9_.:-]{1,255}$' "Enter a hostname, IPv4 address, or IPv6 address."
$port = Read-ValidatedValue "PostgreSQL port" "5432" '^\d{1,5}$' "Port must be an integer from 1 to 65535."
if ([int]$port -lt 1 -or [int]$port -gt 65535) {
    throw "Port must be an integer from 1 to 65535."
}
$adminRole = Read-ValidatedValue "PostgreSQL administrator account" "postgres" '^[a-z_][a-z0-9_]{0,62}$' "Use a lowercase PostgreSQL role name."
$databaseName = Read-ValidatedValue "LabGuard database name" "labguard" '^[a-z_][a-z0-9_]{0,62}$' "Use a lowercase database identifier."
$applicationRole = Read-ValidatedValue "LabGuard application role name" "labguard_app" '^[a-z_][a-z0-9_]{0,62}$' "Use a lowercase PostgreSQL role name."
if ($databaseName -eq $applicationRole) {
    throw "The database name and PostgreSQL role name must be different."
}

Write-Host ""
Write-Host "Creating database '$databaseName' and non-superuser role '$applicationRole'."
Write-Host "Enter the PostgreSQL administrator password when psql asks."
Write-Host "Then enter and confirm a password for the new application role."

$sqlPath = Join-Path ([IO.Path]::GetTempPath()) ("labguard-postgres-" + [guid]::NewGuid().ToString("N") + ".sql")
$sqlLines = @(
    "DO `$`$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '$applicationRole') THEN RAISE EXCEPTION 'Role $applicationRole already exists; refusing to alter it.'; END IF; IF EXISTS (SELECT 1 FROM pg_database WHERE datname = '$databaseName') THEN RAISE EXCEPTION 'Database $databaseName already exists; refusing to alter it.'; END IF; END `$`$;"
    "CREATE ROLE `"$applicationRole`" LOGIN;"
    "CREATE DATABASE `"$databaseName`" OWNER `"$applicationRole`";"
)
[IO.File]::WriteAllLines($sqlPath, $sqlLines, [Text.UTF8Encoding]::new($false))

try {
    Invoke-Psql @(
        "-h", $hostName,
        "-p", $port,
        "-U", $adminRole,
        "-d", "postgres",
        "-W",
        "-v", "ON_ERROR_STOP=1",
        "-f", $sqlPath
    )
}
finally {
    if (Test-Path -LiteralPath $sqlPath) {
        Remove-Item -LiteralPath $sqlPath -Force
    }
}

Invoke-Psql @(
    "-h", $hostName,
    "-p", $port,
    "-U", $adminRole,
    "-d", "postgres",
    "-W",
    "-c", "\password $applicationRole"
)

$connected = $false
$databasePassword = $null
while (-not $connected) {
    $securePassword = Read-Host "Re-enter the application role password to configure and verify the server connection" -AsSecureString
    $databasePassword = Convert-SecureStringToPlainText $securePassword
    [Environment]::SetEnvironmentVariable("PGPASSWORD", $databasePassword, "Process")
    try {
        & $script:PsqlPath -w -h $hostName -p $port -U $applicationRole -d $databaseName -c "SELECT 1;" | Out-Host
        $connected = ($LASTEXITCODE -eq 0)
    }
    finally {
        [Environment]::SetEnvironmentVariable("PGPASSWORD", $null, "Process")
    }
    if (-not $connected) {
        Write-Host "Connection failed; the password did not authenticate or PostgreSQL is unavailable." -ForegroundColor Red
        $retry = Read-Host "Reset the database role password in psql and retry? [y/N]"
        if ($retry -notmatch '(?i)^y(es)?$') {
            throw "Could not verify the new PostgreSQL application account."
        }
        Write-Host "Enter the PostgreSQL administrator password, then set and confirm the application role password."
        Invoke-Psql @(
            "-h", $hostName,
            "-p", $port,
            "-U", $adminRole,
            "-d", "postgres",
            "-W",
            "-c", "\password $applicationRole"
        )
    }
}

$urlHost = $hostName
if ($hostName.Contains(":") -and -not $hostName.StartsWith("[")) {
    $urlHost = "[$hostName]"
}
$escapedPassword = [Uri]::EscapeDataString($databasePassword)
$databaseUrl = "postgresql+psycopg://${applicationRole}:${escapedPassword}@${urlHost}:${port}/${databaseName}"
$databasePassword = $null
$securePassword = $null

if (-not (Test-Path -LiteralPath $envPath -PathType Leaf)) {
    Copy-Item -LiteralPath $exampleEnvPath -Destination $envPath
}

$envLines = [Collections.Generic.List[string]]::new()
$envLines.AddRange([IO.File]::ReadAllLines($envPath))
$databaseUrlFound = $false
$sessionSecretFound = $false
$randomBytes = New-Object byte[] 48
$randomGenerator = [Security.Cryptography.RandomNumberGenerator]::Create()
try {
    $randomGenerator.GetBytes($randomBytes)
}
finally {
    $randomGenerator.Dispose()
}
$generatedSessionSecret = [Convert]::ToBase64String($randomBytes).TrimEnd("=").Replace("+", "-").Replace("/", "_")

for ($index = 0; $index -lt $envLines.Count; $index++) {
    if ($envLines[$index] -match '^\s*DATABASE_URL\s*=') {
        $envLines[$index] = "DATABASE_URL=$databaseUrl"
        $databaseUrlFound = $true
    }
    elseif ($envLines[$index] -match '^\s*SESSION_SECRET\s*=\s*(.*)$') {
        $currentSecret = $Matches[1].Trim()
        $unquotedSecret = $currentSecret.Trim('"').Trim("'")
        if ($unquotedSecret.Length -lt 32 -or $unquotedSecret -match '(?i)^(replace|change_me)') {
            $envLines[$index] = "SESSION_SECRET=$generatedSessionSecret"
        }
        $sessionSecretFound = $true
    }
}
if (-not $databaseUrlFound) {
    $envLines.Add("DATABASE_URL=$databaseUrl")
}
if (-not $sessionSecretFound) {
    $envLines.Add("SESSION_SECRET=$generatedSessionSecret")
}
[IO.File]::WriteAllLines($envPath, $envLines, [Text.UTF8Encoding]::new($false))

Write-Host ""
Write-Host "Applying LabGuard database migrations..."
Push-Location $serverRoot
try {
    & $venvPython -m alembic upgrade head
    if ($LASTEXITCODE -ne 0) {
        throw "Database migration failed. Review the error above; the server was not started."
    }
}
finally {
    Pop-Location
}

Write-Host ""
Write-Host "Select the LabGuard account role to create:"
Write-Host "1. VIEWER"
Write-Host "2. OPERATOR"
Write-Host "3. LAB_ADMIN"
Write-Host "4. SUPER_ADMIN"
$createAdministrator = Read-Host "Create a LabGuard account now? [Y/n]"
if ($createAdministrator -notmatch '(?i)^n(o)?$') {
    $roleChoices = @{
        "1" = "VIEWER"
        "2" = "OPERATOR"
        "3" = "LAB_ADMIN"
        "4" = "SUPER_ADMIN"
    }
    do {
        $roleChoice = Read-Host "Choose account role (1-4)"
    } while (-not $roleChoices.ContainsKey($roleChoice))
    $username = Read-ValidatedValue "LabGuard account username" "lab-admin" '^[A-Za-z0-9_.-]{1,80}$' "Username must be 1-80 letters, digits, dots, underscores, or hyphens."
    Push-Location $serverRoot
    try {
        & $venvPython -m labguard_server.cli create-admin --username $username --role $roleChoices[$roleChoice]
        if ($LASTEXITCODE -ne 0) {
            throw "LabGuard account creation failed. Review the error above."
        }
    }
    finally {
        Pop-Location
    }
}

Write-Host ""
Write-Host "PostgreSQL is configured, migrations are current, and the server .env is ready."
Write-Host "Start the server with scripts\Start-LabGuard-Server.bat."
