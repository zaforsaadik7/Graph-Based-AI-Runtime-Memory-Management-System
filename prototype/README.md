# Prototype runtime setup

This is the implementation package for the approved graph-based runtime memory architecture. The initial module supplies only a local health endpoint and reproducible runtime setup; it does not yet implement memory storage, extraction, retrieval, identity, or TERRA.

## Prerequisites

- Windows 11 x64
- Python 3.12.16
- `uv`
- Neo4j Community Edition 5.26.34
- Azul Zulu JDK 21.0.13.1

The official archives are not stored in Git. Their SHA-256 values are recorded in `../docs/implementation/modules/M1-runtime-setup.md` and must be checked when downloading them.

## Python environment

From the `prototype` directory:

```powershell
uv sync --locked --all-groups
uv run pytest
uv run ruff check src tests scripts
uv run ruff format --check src tests scripts
```

Run the local API with `uv run memory-service`. It binds to `127.0.0.1` only. `GET /health` confirms that the HTTP process responds and does not contact Neo4j or an external model.

## Local Neo4j

1. Download the verified JDK and Neo4j Community ZIP archives from the official URLs listed in the M1 module record.
2. Extract them beneath `%LOCALAPPDATA%\GraphMemoryRuntime\tools\`.
3. Copy `.env.example` to `.env`. Fill `JAVA_HOME`, `NEO4J_HOME`, `NEO4J_DATA_DIR`, and `NEO4J_LOG_DIR` with local paths. Set a unique strong `NEO4J_PASSWORD`. Do not commit `.env`.
4. Run `scripts/initialize-neo4j.ps1` once, before the first database start.
5. Run `scripts/start-neo4j.ps1` in a PowerShell window and leave it open while using the database. It runs Neo4j in the foreground and binds Bolt and HTTP to loopback only. Stop with Ctrl+C.
6. In another PowerShell window, enter the `prototype` directory and run `uv run python scripts/neo4j-connectivity-check.py`. The check writes a random disposable node inside a transaction, reads it, rolls the transaction back, and verifies that no test node remains.

Neo4j data, logs, Java, Neo4j binaries, and credentials stay outside version control. The `config/`, `migrations/`, and `runs/` directories are reserved for later modules.
