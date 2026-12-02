# M1 — Runtime and Local Setup

**Status:** Complete. The local runtime, dependency lock, minimal API shell, startup instructions, and required checks are in place.
**Decision date:** 2026-12-02 (Asia/Dhaka)
**Governing plan:** [`../../../48_prototype_implementation_plan.md`](../../../48_prototype_implementation_plan.md)
**Architecture constraints:** P-04a, P-04b, P-04c, P-05, P-10.2 and P-14.

## Goal

Prepare a reproducible, local development environment and a clean application skeleton. This module does not implement memory behavior, extraction, graph writes, retrieval, authentication, or TERRA integration.

## Environment observed

- Windows workspace: `F:\AI Memory Managemnet`.
- Python 3.14.5 and Python 3.12.16 are installed.
- Java currently available on `PATH`: Eclipse Temurin/OpenJDK 17.0.21. Neo4j uses a separate user-local Zulu JDK 21.0.13.1; the existing Java 17 installation is unchanged.
- Neo4j Community 5.26.34 is extracted under `%LOCALAPPDATA%\GraphMemoryRuntime\tools`; database and logs are outside the repository.
- Git repository is connected to `origin/main`; the working tree was clean before starting M1.
- No Docker requirement is introduced; P-04a approved Windows ZIP plus foreground console for Neo4j Community.

## Recommended stack for this module

| Component | Recommendation | Reason and boundary |
|---|---|---|
| Python runtime | Python 3.12.16 in `prototype/.venv` | Already installed locally; the lock restricts the project to Python 3.12. |
| HTTP framework | FastAPI 0.165.0 with Pydantic 2.14.4 and Uvicorn 0.55.0 | Small REST service that produces the approved OpenAPI contract; it does not own scope policy or database access. |
| Neo4j backend | Neo4j Community Edition 5.26.34 LTS, Windows ZIP | Keeps the approved edition and runs locally. Neo4j identifies 5.26 as LTS, with support through June 2028. This is preferred over the newest feature branch for a reproducible research prototype unless a required approved feature is unavailable in 5.26. |
| Java runtime | Azul Zulu 21.0.13.1 (Zulu 21.54.201) | Kept user-local and invoked only for this Neo4j runtime; Temurin 17 was left unchanged. |
| Python driver | Official `neo4j` package 6.4.1 | Current driver docs support Python 3.12 and Neo4j 5.x. Do not use the deprecated `neo4j-driver` package alias. |
| Dependency/environment management | `uv` with `pyproject.toml`, committed `uv.lock`, and a project-local virtual environment | One tool provides dependency resolution, a lock file, and environment creation without adding a container runtime or a second app framework. |
| Checks and formatting | pytest 9.2.0, Ruff 0.17.6, HTTPX 0.29.0 | Separate tests from application runtime and use one formatter/linter configuration. No test is skipped to meet the deadline. |

The exact application dependencies are pinned in `prototype/pyproject.toml` and `prototype/uv.lock`. These setup choices do not change the graph architecture or add a research method.

## Inputs and outputs

**Inputs:** approved Windows ZIP/Community deployment decision; current machine/runtime inventory; repository rules; dependency compatibility documentation.

**Outputs:** pinned Python/Neo4j/JDK/driver versions; `prototype/` package skeleton; dependency configuration and lock; safe configuration template with no credentials; local Neo4j start/stop instructions; environment manifest fields; `.gitignore` coverage for virtualenvs, DB data/logs, secrets and generated artifacts.

## Work steps

1. Check that Python 3.12.16 is invokable through the Windows Python launcher and create only a project-local virtual environment.
2. Check Neo4j 5.26.34 Community ZIP availability and its current Windows/JDK 21 compatibility; pin the selected build and its official checksums.
3. Make a user-local supported JDK 21 available without committing binaries or machine paths. Keep the existing Java 17 install untouched.
4. Use `uv` to resolve and lock exact compatible FastAPI, Pydantic, Neo4j driver, pytest, Ruff, HTTPX, and Uvicorn versions. Record Python and platform version constraints in `pyproject.toml` and commit `uv.lock`.
5. Create the source/test/config/migration/script directories from the implementation plan. Add no graph behavior yet.
6. Write setup/start/stop instructions, local-only binding defaults, `.env.example`, and environment capture fields. Keep secret values and Neo4j files outside Git.

## Completion checks

- **Pass:** Created a fresh environment outside the repository using `uv sync --locked --all-groups`; all 29 locked packages installed under Python 3.12.16.
- **Pass:** `uv run pytest` in the clean environment: 8 tests passed, no warnings. These include seven allowed/denied URI cases for the setup connectivity check.
- **Pass:** `uv run ruff check src tests scripts`; `uv run ruff format --check src tests scripts`; `uv lock --check`.
- **Pass:** Started the API as a real process, requested `GET http://127.0.0.1:8000/health`, received `{"status":"ok"}`, confirmed the listener is `127.0.0.1`, then stopped it.
- **Pass:** Neo4j reports Community 5.26.34 through the pinned driver; a disposable create/read transaction was rolled back and a subsequent query confirmed no node remained.
- **Pass:** `Get-NetTCPConnection` confirmed Neo4j Bolt `7687` and HTTP `7474` listeners are both bound to `127.0.0.1`. Neo4j runs in the foreground and was stopped after the check.
- **Pass:** Disabled Neo4j anonymous usage reporting in the local configuration; startup log no longer reports sending usage data.
- **Pass:** `.env` is ignored by Git; `.venv`, Neo4j data/logs, and runtime binaries are outside the tracked source. No credential or database file is staged.
- **Pass:** Local setup refuses Java, Neo4j, data, or log paths inside the repository; data and log directories must also be separate.
- **Audit recheck:** Added executable PowerShell tests for each of the four path variables, checking both the repository root and a nested path. All eight rejection cases, one valid external-path case, and two overlapping data/log path cases pass. This caught and corrected a prior guard that checked only the `prototype/` subfolder instead of the full repository root.
- **Pass:** The disposable connectivity check accepts only loopback Bolt URLs on port 7687 and refuses embedded credentials or remote hosts before opening a connection.
- **Pass:** Architecture boundary review: only a process health endpoint exists; there is no model/TERRA call, memory write, graph API, or retrieval behavior.

## Failure and recovery rules

- If Neo4j 5.26.34 lacks an approved feature, identify the exact feature and compare it with the supported current release before changing the server choice. Do not call the current feature branch an LTS release.
- If JDK21 installation fails, leave the existing Java installation unchanged and use only a supported local ZIP alternative. Do not silently fall back to an unsupported Java version.
- If any dependency cannot install under Python 3.12, isolate the failing package and compare a supported version before changing the Python baseline.
- If local binding, credential handling, or clean restore cannot be verified, do not expose the service beyond the local machine and do not mark M1 complete.
- No project credential, key, actual database file, or unreviewed benchmark data is allowed in Git.

## M1 execution record

### Verified artifact checksums

| Artifact | SHA-256 | Source |
|---|---|---|
| Azul Zulu `zulu21.54.201-ca-jdk21.0.13.1-win_x64.zip` | `14e7a0395df4f09b508d50aa65a858650d59eb8d2221df57b4742d0830f3a3a0` | Azul package metadata API |
| Neo4j Community `neo4j-community-5.26.34-windows.zip` | `b9e110ca379b06fde84baac0f0ae31ae2453d6c314e0f474f98253736beefd25` | Neo4j official checksum endpoint |

### Commands and files

- Python environment: `uv sync --locked --all-groups`; clean-environment recheck used `%TEMP%\graph-memory-m1-clean-venv`.
- Tests and checks: `uv run pytest`; `uv run ruff check src tests scripts`; `uv run ruff format --check src tests scripts`; `uv lock --check`.
- Neo4j: `scripts/load-local-env.ps1`, `scripts/write-neo4j-config.ps1`, `scripts/initialize-neo4j.ps1`, `scripts/start-neo4j.ps1`, and `scripts/neo4j-connectivity-check.py`.
- API: `uv run memory-service` with an HTTP health request to loopback.
- Added the `prototype/` package, test folders, local config template, dependency lock, and setup scripts. The local `.env`, JDK, Neo4j binaries, data, and logs are not tracked.
- A first setup attempt exposed two setup defects: password initialization used the wrong Neo4j data path, and the initial socket binding was not sufficiently explicit. Both were corrected before the passing checks. The final initialization writes the matching external data path first; the final socket checks confirm loopback-only binds.

M1, M2, and M3 are complete. M4 — Neo4j layout, IDs, constraints, and migrations — is next. M1's repository-path guard was corrected during the M1–M2 consistency audit; the added regression tests remain part of the current suite.

## Source references

- [Neo4j Windows installation](https://neo4j.com/docs/operations-manual/current/installation/windows/)
- [Neo4j system requirements](https://neo4j.com/docs/operations-manual/current/installation/requirements/)
- [Neo4j current versions / Deployment Center](https://neo4j.com/deployment-center/)
- [Neo4j 5.26 LTS lifecycle](https://neo4j.com/blog/developer/neo4j-v5-lts-evolution/)
- [Neo4j Python Driver 6.4 documentation](https://neo4j.com/docs/api/python-driver/current/)
- [Neo4j driver compatibility and upgrade notes](https://neo4j.com/docs/python-manual/current/upgrade/)
- [Neo4j Community 5.26.34 Windows ZIP](https://dist.neo4j.org/neo4j-community-5.26.34-windows.zip)
- [Neo4j Community 5.26.34 SHA-256](https://dist.neo4j.org/neo4j-community-5.26.34-windows.zip.sha256)
- [Azul Zulu package metadata and SHA-256](https://api.azul.com/metadata/v1/zulu/packages/0b2738b0-e246-41dc-82ce-fc211c930075)
