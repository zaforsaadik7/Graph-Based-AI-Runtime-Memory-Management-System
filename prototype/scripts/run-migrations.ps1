param(
    [switch]$DryRun,
    [switch]$ReleaseStaleLock,
    [switch]$NoActiveMigrationConfirmed
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'load-local-env.ps1')

if ([string]::IsNullOrWhiteSpace($env:NEO4J_PASSWORD)) {
    throw 'Set NEO4J_PASSWORD in prototype/.env before running migrations.'
}
if ([string]::IsNullOrWhiteSpace($env:NEO4J_URI)) {
    throw 'Set NEO4J_URI in prototype/.env before running migrations.'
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

$env:MIGRATION_DB_URL = "jdbc:neo4j:$($env:NEO4J_URI)"
$migrationPom = Join-Path (Split-Path $PSScriptRoot -Parent) 'migrations\pom.xml'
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
