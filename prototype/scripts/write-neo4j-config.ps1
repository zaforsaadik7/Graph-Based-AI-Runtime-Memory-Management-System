$ErrorActionPreference = 'Stop'
$env:NEO4J_CONF = Join-Path $env:LOCALAPPDATA 'GraphMemoryRuntime\neo4j\conf'
New-Item -ItemType Directory -Force -Path $env:NEO4J_CONF, $env:NEO4J_DATA_DIR, $env:NEO4J_LOG_DIR | Out-Null
$configPath = Join-Path $env:NEO4J_CONF 'neo4j.conf'
$config = @"
server.default_listen_address=127.0.0.1
server.bolt.listen_address=127.0.0.1:7687
server.bolt.advertised_address=127.0.0.1:7687
server.http.listen_address=127.0.0.1:7474
server.http.advertised_address=127.0.0.1:7474
dbms.usage_report.enabled=false
server.directories.data=$($env:NEO4J_DATA_DIR -replace '\\', '/')
server.directories.logs=$($env:NEO4J_LOG_DIR -replace '\\', '/')
"@
[IO.File]::WriteAllText($configPath, $config, [Text.UTF8Encoding]::new($false))
