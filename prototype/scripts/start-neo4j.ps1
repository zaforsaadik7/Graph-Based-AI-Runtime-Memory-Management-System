$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'load-local-env.ps1')

$env:JAVA_HOME = [IO.Path]::GetFullPath($env:JAVA_HOME)
$env:NEO4J_HOME = [IO.Path]::GetFullPath($env:NEO4J_HOME)
. (Join-Path $PSScriptRoot 'write-neo4j-config.ps1')
Write-Output 'Starting local Neo4j in the foreground. Stop it with Ctrl+C.'
& (Join-Path $env:NEO4J_HOME 'bin\neo4j.bat') console
if ($LASTEXITCODE -ne 0) { throw 'Neo4j stopped with an error. Review the local Neo4j log directory.' }
