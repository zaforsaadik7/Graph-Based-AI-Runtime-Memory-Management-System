param(
    [switch]$DryRun,
    [switch]$ReleaseStaleLock,
    [switch]$NoActiveMigrationConfirmed,
    [switch]$BackupVerified
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'load-local-env.ps1')

if ([string]::IsNullOrWhiteSpace($env:NEO4J_PASSWORD)) {
    throw 'Set NEO4J_PASSWORD in prototype/.env before running migrations.'
}
if ([string]::IsNullOrWhiteSpace($env:NEO4J_URI)) {
    throw 'Set NEO4J_URI in prototype/.env before running migrations.'
}
if ([string]::IsNullOrWhiteSpace($env:NEO4J_DATABASE)) {
    throw 'Set NEO4J_DATABASE in prototype/.env (normally neo4j).'
}
if ([string]::IsNullOrWhiteSpace($env:EXPECTED_NEO4J_VERSION)) {
    throw 'Set EXPECTED_NEO4J_VERSION in prototype/.env to the reviewed local server version.'
}
$uri = [Uri]$env:NEO4J_URI
if ($uri.Scheme -ne 'bolt' -or $uri.Host -notin @('127.0.0.1', 'localhost', '::1') -or $uri.Port -ne 7687) {
    throw 'Prototype migrations are restricted to the configured local Bolt endpoint.'
}
if ($DryRun -and $ReleaseStaleLock) {
    throw 'Choose either a migration dry run or lock recovery, not both.'
}
if ($ReleaseStaleLock -and -not $NoActiveMigrationConfirmed) {
    throw 'Before releasing a stale lock, confirm that no migration process is running with -NoActiveMigrationConfirmed.'
}

$maven = Get-Command mvn -ErrorAction SilentlyContinue
if ($null -eq $maven) {
    throw 'Maven is required to run the pinned Liquibase Neo4j migration runner.'
}

$mavenVersion = (& $maven.Source --version | Select-Object -First 1)
if ($mavenVersion -notmatch '^Apache Maven 3\.9\.16(?:\s|$)') {
    throw 'The migration runner is validated with Maven 3.9.16; use that pinned version.'
}
$javaReleaseFile = Join-Path $env:JAVA_HOME 'release'
if (!(Test-Path -LiteralPath $javaReleaseFile)) {
    throw 'JAVA_HOME does not contain the JDK release metadata file.'
}
$javaRelease = Get-Content -LiteralPath $javaReleaseFile -Raw
if ($javaRelease -notmatch 'JAVA_VERSION="21\.0\.13\.1"' -or
    $javaRelease -notmatch 'IMPLEMENTOR="Azul Systems, Inc\."') {
    throw 'The migration runner is validated with Zulu JDK 21.0.13.1; use that pinned runtime.'
}

$database = [Uri]::EscapeDataString($env:NEO4J_DATABASE)
$env:MIGRATION_DB_URL = "jdbc:neo4j:$($env:NEO4J_URI)?database=$database"
$env:BACKUP_VERIFIED = if ($BackupVerified -or $DryRun -or $ReleaseStaleLock) { '1' } else { '0' }
$python = Join-Path (Split-Path $PSScriptRoot -Parent) '.venv\Scripts\python.exe'
if (!(Test-Path -LiteralPath $python)) {
    throw 'Create the locked prototype environment with uv sync before running migration guards.'
}
& $python (Join-Path $PSScriptRoot 'migration_guard.py') preflight
if ($LASTEXITCODE -ne 0) {
    throw 'Migration preflight rejected the target or current database state.'
}

$migrationPom = Join-Path (Split-Path $PSScriptRoot -Parent) 'migrations\pom.xml'
$validate = 'liquibase:validate'
& $maven.Source --batch-mode --no-transfer-progress -f $migrationPom $validate
if ($LASTEXITCODE -ne 0) {
    throw 'Liquibase validation failed; inspect changelog checksum/history before continuing.'
}
$goal = if ($ReleaseStaleLock) {
    'liquibase:releaseLocks'
} elseif ($DryRun) {
    'liquibase:updateSQL'
} else {
    'liquibase:update'
}
& $maven.Source --batch-mode --no-transfer-progress -f $migrationPom $goal
if ($LASTEXITCODE -ne 0) {
    throw 'Neo4j migration command failed. Inspect the migration output and database history before retrying.'
}
if (-not $DryRun -and -not $ReleaseStaleLock) {
    & $python (Join-Path $PSScriptRoot 'migration_guard.py') postflight
    if ($LASTEXITCODE -ne 0) {
        throw 'Migration postflight found missing constraints, indexes, or index readiness issues.'
    }
}
