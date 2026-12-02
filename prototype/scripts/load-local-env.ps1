param(
    [string]$EnvironmentFile = (Join-Path $PSScriptRoot '..\.env')
)

$ErrorActionPreference = 'Stop'
$resolvedEnvironmentFile = (Resolve-Path -LiteralPath $EnvironmentFile -ErrorAction Stop).Path
foreach ($line in [System.IO.File]::ReadAllLines($resolvedEnvironmentFile)) {
    $trimmedLine = $line.Trim()
    if (!$trimmedLine -or $trimmedLine.StartsWith('#')) { continue }
    $separator = $trimmedLine.IndexOf('=')
    if ($separator -lt 1) { throw 'The local environment file contains a malformed setting.' }
    $name = $trimmedLine.Substring(0, $separator).Trim()
    $value = $trimmedLine.Substring($separator + 1).Trim()
    if ($name -notmatch '^[A-Z][A-Z0-9_]*$') { throw 'The local environment file contains an invalid setting name.' }
    [Environment]::SetEnvironmentVariable($name, $value, 'Process')
}

foreach ($setting in @('JAVA_HOME', 'NEO4J_HOME', 'NEO4J_DATA_DIR', 'NEO4J_LOG_DIR')) {
    if ([string]::IsNullOrWhiteSpace([Environment]::GetEnvironmentVariable($setting, 'Process'))) {
        throw "Set $setting in prototype/.env before running this command."
    }
}
$repositoryRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$repositoryPrefix = $repositoryRoot.TrimEnd('\') + '\'
foreach ($setting in @('JAVA_HOME', 'NEO4J_HOME', 'NEO4J_DATA_DIR', 'NEO4J_LOG_DIR')) {
    $path = [IO.Path]::GetFullPath([Environment]::GetEnvironmentVariable($setting, 'Process'))
    if (
        $path.Equals($repositoryRoot, [StringComparison]::OrdinalIgnoreCase) -or
        $path.StartsWith($repositoryPrefix, [StringComparison]::OrdinalIgnoreCase)
    ) {
        throw "$setting must point outside the repository so local runtime files cannot be committed."
    }
    [Environment]::SetEnvironmentVariable($setting, $path, 'Process')
}
$dataPath = $env:NEO4J_DATA_DIR.TrimEnd('\') + '\'
$logPath = $env:NEO4J_LOG_DIR.TrimEnd('\') + '\'
if ($dataPath.StartsWith($logPath, [StringComparison]::OrdinalIgnoreCase) -or
    $logPath.StartsWith($dataPath, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'NEO4J_DATA_DIR and NEO4J_LOG_DIR must be separate directories.'
}
if (!(Test-Path (Join-Path $env:JAVA_HOME 'bin\java.exe'))) { throw 'JAVA_HOME does not point to a JDK.' }
if (!(Test-Path (Join-Path $env:NEO4J_HOME 'bin\neo4j.bat'))) { throw 'NEO4J_HOME does not point to Neo4j.' }
