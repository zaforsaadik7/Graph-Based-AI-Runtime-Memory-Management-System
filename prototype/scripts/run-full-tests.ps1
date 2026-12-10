param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$PytestArgs = @()
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'load-local-env.ps1')

if ([string]::IsNullOrWhiteSpace($env:NEO4J_PASSWORD)) {
    throw 'Set NEO4J_PASSWORD in prototype/.env before running the full test suite.'
}
if ([string]::IsNullOrWhiteSpace($env:NEO4J_URI)) {
    throw 'Set NEO4J_URI in prototype/.env before running the full test suite.'
}
$uri = [Uri]$env:NEO4J_URI
if ($uri.Scheme -ne 'bolt' -or $uri.Host -notin @('127.0.0.1', 'localhost', '::1') -or $uri.Port -ne 7687) {
    throw 'The full test suite only permits the configured local Bolt endpoint.'
}

Write-Output 'Checking local Neo4j before running database integration tests.'
uv run python (Join-Path $PSScriptRoot 'neo4j-connectivity-check.py')
if ($LASTEXITCODE -ne 0) {
    throw 'Neo4j preflight failed; start the configured local database and retry.'
}

Write-Output 'Running the full test suite, including Neo4j integration tests.'
uv run pytest @PytestArgs
if ($LASTEXITCODE -ne 0) {
    throw 'The full test suite failed.'
}
