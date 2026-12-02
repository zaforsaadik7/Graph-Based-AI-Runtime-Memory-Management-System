$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'load-local-env.ps1')
if ([string]::IsNullOrWhiteSpace($env:NEO4J_PASSWORD)) {
    throw 'Set a strong local NEO4J_PASSWORD in prototype/.env before initialization.'
}

$env:JAVA_HOME = [IO.Path]::GetFullPath($env:JAVA_HOME)
$env:NEO4J_HOME = [IO.Path]::GetFullPath($env:NEO4J_HOME)
. (Join-Path $PSScriptRoot 'write-neo4j-config.ps1')
& (Join-Path $env:NEO4J_HOME 'bin\neo4j-admin.bat') dbms set-initial-password $env:NEO4J_PASSWORD
if ($LASTEXITCODE -ne 0) { throw 'Neo4j did not accept the initial-password command. Check whether this database was already initialized.' }
Write-Output 'Neo4j initial local password configured. No password was printed.'
