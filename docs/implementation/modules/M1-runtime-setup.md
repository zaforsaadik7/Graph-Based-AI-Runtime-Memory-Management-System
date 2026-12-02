# M1 — Runtime and Local Setup

**Status:** Module contract and runtime recommendation; setup checks and project scaffold are not complete.
**Decision date:** 2026-12-02 (Asia/Dhaka)
**Governing plan:** [`../../../48_prototype_implementation_plan.md`](../../../48_prototype_implementation_plan.md)
**Architecture constraints:** P-04a, P-04b, P-04c, P-05, P-10.2 and P-14.

## Goal

Prepare a reproducible, local development environment and a clean application skeleton. This module does not implement memory behavior, extraction, graph writes, retrieval, authentication, or TERRA integration.

## Environment observed

- Windows workspace: `F:\AI Memory Managemnet`.
- Python 3.14.5 and Python 3.12.16 are installed.
- Java currently available on `PATH`: Eclipse Temurin/OpenJDK 17.0.21.
- Git repository is connected to `origin/main`; the working tree was clean before starting M1.
- No Docker requirement is introduced; P-04a approved Windows ZIP plus foreground console for Neo4j Community.

## Recommended stack for this module

| Component | Recommendation | Reason and boundary |
|---|---|---|
| Python runtime | Python 3.12.16 in a project virtual environment | Already installed locally; mature compatibility for web, schema and parser libraries. Keep Python 3.14 out of the first lock until the full dependency set is checked. |
| HTTP framework | FastAPI with Pydantic v2 | Small REST service that produces the approved OpenAPI contract; it does not own scope policy or database access. Exact compatible patch versions are pinned in the lock after environment verification. |
| Neo4j backend | Neo4j Community Edition 5.26.34 LTS, Windows ZIP | Keeps the approved edition and runs locally. Neo4j identifies 5.26 as LTS, with support through June 2028. This is preferred over the newest feature branch for a reproducible research prototype unless a required approved feature is unavailable in 5.26. |
| Java runtime | Supported Zulu JDK 21 for Windows 11 | The currently installed Temurin 17 is not listed among the Windows 11 JDK choices in the current Neo4j requirements table. Neo4j's current Windows guide lists Oracle or Zulu JDK 21; use an explicitly supported distribution/version. |
| Python driver | Official `neo4j` package, 6.4 series, exact patch pinned | Current driver docs support Python 3.12 and Neo4j 5.x. Do not use the deprecated `neo4j-driver` package alias. |
| Dependency/environment management | `uv` with `pyproject.toml`, committed `uv.lock`, and a project-local virtual environment | One tool provides dependency resolution, a lock file, and environment creation without adding a container runtime or a second app framework. |
| Checks and formatting | pytest and Ruff as development tools | Separate tests from application runtime and use one formatter/linter configuration. No test is skipped to meet the deadline. |

These are M1 implementation recommendations based on current local compatibility and official support documentation. They do not change the graph architecture or add a research method. If a compatibility check fails, stop and report the concrete reason before switching versions or products.

## Inputs and outputs

**Inputs:** approved Windows ZIP/Community deployment decision; current machine/runtime inventory; repository rules; dependency compatibility documentation.

**Outputs:** pinned Python/Neo4j/JDK/driver versions; `prototype/` package skeleton; dependency configuration and lock; safe configuration template with no credentials; local Neo4j start/stop instructions; environment manifest fields; `.gitignore` coverage for virtualenvs, DB data/logs, secrets and generated artifacts.

## Work steps

1. Check that Python 3.12.16 is invokable through the Windows Python launcher and create only a project-local virtual environment.
2. Check Neo4j 5.26.34 Community ZIP availability and its current Windows/JDK 21 compatibility; pin the selected build and its official checksums.
3. Make a user-local supported JDK 21 available without committing binaries or machine paths. Keep the existing Java 17 install untouched.
4. Use `uv` to resolve and lock exact compatible FastAPI, Pydantic, Neo4j driver, pytest, and Ruff versions. Record Python and platform version constraints in `pyproject.toml` and commit `uv.lock`.
5. Create the source/test/config/migration/script directories from the implementation plan. Add no graph behavior yet.
6. Write setup/start/stop instructions, local-only binding defaults, `.env.example`, and environment capture fields. Keep secret values and Neo4j files outside Git.

## Completion checks

- Create a fresh virtual environment from the committed lock and install the project without relying on global Python packages.
- Confirm the runtime and all pinned versions match the environment manifest.
- Confirm import/start checks for the empty application package and API skeleton work without reaching any model provider.
- Confirm Neo4j Community starts and stops as a foreground local process under the supported JDK; verify edition/version, local bind, and password is not default.
- Connect using the pinned Python driver, run a minimal read/write/read/rollback connectivity check against a disposable local database, then remove only the disposable test data.
- Confirm secrets, virtualenv, database files/logs, and temporary outputs are ignored and absent from the staged file list.
- Recreate the environment from instructions in a fresh shell and confirm the setup does not depend on hidden global packages or absolute workspace paths.
- Review the scaffold against the architecture: no direct TERRA/model access, no raw graph API, no retrieval behavior, and no changes to approved data semantics.

## Failure and recovery rules

- If Neo4j 5.26.34 lacks an approved feature, identify the exact feature and compare it with the supported 2026.10 current release before changing the server choice. Do not call 2026.10 an LTS release.
- If JDK21 installation fails, leave the existing Java installation unchanged, preserve the error and package checksum, and propose a supported local ZIP alternative. Do not silently fall back to an unsupported Java version.
- If any dependency cannot install under Python 3.12, isolate the failing package and compare a supported version before changing the Python baseline.
- If local binding, credential handling, or clean restore cannot be verified, do not expose the service beyond the local machine and do not mark M1 complete.
- No project credential, key, actual database file, or unreviewed benchmark data is allowed in Git.

## M1 report template

After completion, record exact installed versions, files changed, commands run, each check's pass/fail result, any deviations, and the commit hashes. M1 is complete only after the checks above pass and the user receives that report. Module M2 depends on M1 completion.

## Source references

- [Neo4j Windows installation](https://neo4j.com/docs/operations-manual/current/installation/windows/)
- [Neo4j system requirements](https://neo4j.com/docs/operations-manual/current/installation/requirements/)
- [Neo4j current versions / Deployment Center](https://neo4j.com/deployment-center/)
- [Neo4j 5.26 LTS lifecycle](https://neo4j.com/blog/developer/neo4j-v5-lts-evolution/)
- [Neo4j Python Driver 6.4 documentation](https://neo4j.com/docs/api/python-driver/current/)
- [Neo4j driver compatibility and upgrade notes](https://neo4j.com/docs/python-manual/current/upgrade/)
