# P-04a Neo4j Community Prototype Deployment

**Milestone:** P-04 storage implementation, subdecision A: local deployment  
**Status:** User-approved 2026-11-29 and implemented for the Windows prototype. The configured Neo4j Community 5.26.34 instance passed connectivity, migration/schema/index readiness and offline structural checks on 2026-12-03. On 2026-12-08 the pinned version passed two fresh offline restores apiece for a synthetic dataset with source files and for a detached copy of the configured application store. The configured original stayed offline and its files matched their pre-capture hashes. [M6 prototype verification summary](docs/implementation/modules/M6-input-family-parser-routing.md#recorded-prototype-evidence)
**Backend already approved:** Neo4j Community Edition. This document chooses only how to run it for the Windows prototype; it does not select a production deployment.

## 1. Recommendation

For the current Windows prototype machine, use **Neo4j Community Edition from the official Windows ZIP distribution, run as a console process under the current user**, with a separately installed supported JDK (Neo4j's current Windows guide lists Oracle JDK 21 or Zulu JDK 21, and notes Java 25 support beginning with Neo4j 2025.10). Pin the exact Neo4j and Java versions in the project setup notes. Do not install Neo4j as a Windows service for the first prototype; it adds service-account configuration and the default service account has broad privileges.

Why this path: it keeps the approved Community Edition, runs directly on Windows, avoids adding Docker as a new dependency, and leaves database start/stop visible and easy to reproduce. Neo4j documents ZIP-based Windows installation and console startup. [Official Windows installation guide](https://neo4j.com/docs/operations-manual/current/installation/windows/)

The workspace check found **no Docker CLI on PATH** and **Java 23.0.2**. Neo4j's current Windows guide does not list Java 23 among the stated supported versions. So neither Docker nor the currently visible Java runtime is yet confirmed ready for this deployment. This is a readiness finding, not an attempt to install software. Before implementation, choose one of these routes:

- Preferred under the current approval: install/use JDK 21 or 25 and run the Windows ZIP Community Edition.
- Alternate if the team prefers containerized, pinned deployment: install a container runtime and use Neo4j's official Community image. Docker's official Neo4j guide documents version-tagged Community images, but this adds a runtime dependency. [Official Docker guide](https://neo4j.com/docs/operations-manual/current/docker/introduction/)

Neo4j Desktop is convenient for local graph work, but its current Desktop documentation says a Developer Edition license is included and offers Enterprise capabilities for individual development. Desktop can also connect to Community instances. Since the user approved Community Edition specifically, do not silently use Desktop's bundled local Developer Edition as the prototype backend. It could be used as a client/visualization tool connected to the approved Community instance if useful. [Neo4j Desktop](https://neo4j.com/docs/desktop/current/)

## 2. Proposed local setup boundary

- Run one local Neo4j Community instance for the prototype. Logical user/topic graphs remain separated through approved graph IDs and access-scope properties; do not assume that “one logical graph per topic” means one Neo4j database per topic.
- Keep database files in an explicit data directory outside source-controlled code. Add local database files, logs, and credentials to ignore rules before any data is created.
- Set an initial non-default password before first use; keep credentials in a local environment file excluded from version control.
- Bind the service to loopback/local development access only unless a later shared-service decision requires remote access. Do not expose the database port to a network by default.
- Start/stop the database through documented scripts or commands, but do not commit credentials or machine-specific absolute paths.
- Record exact Neo4j, JDK, OS, configuration, and driver versions in the run manifest so experiment results are reproducible.
- Use Neo4j Browser or another approved client only as an inspection aid; production retrieval code goes through the `GraphStore` adapter and uses parameterized Cypher.

## 3. Installation choices compared

| Route | Edition and fidelity | Advantages | Risks/cost | Assessment |
|---|---|---|---|---|
| Windows ZIP + supported JDK, console process | Direct Community Edition | Fewest new moving parts; native Windows; transparent startup; matches approved edition | Must install/maintain JDK and Neo4j versions; manual process lifecycle; need explicit data/config paths | **Recommended for this prototype** |
| Official Docker Community image | Community Edition | Version-pinned image; repeatable dependency packaging; isolated process; convenient reset/backup volume handling | Docker/container runtime not currently visible; extra install and volume/network details; filesystem performance/configuration require care | Good alternative if reproducible container deployment is preferred |
| Neo4j Desktop local DBMS | Developer Edition (Enterprise features for individual development) | Easiest UI-based local exploration; bundled runtime; visual tools | Edition differs from approved Community target; Desktop state can hide setup/runtime details; do not use it as a silent substitute | Use only as a client for Community or reconsider edition explicitly |
| Windows service installation | Community Edition | Can start automatically and run in background | More privileges/service lifecycle; official docs caution about default LocalSystem privileges; unnecessary for a research prototype | Defer |
| Remote managed service | Service-dependent | Avoid local database operations | Network, account, cost, data-governance, and environment differences; changes experimental conditions | Not selected for the prototype |

## 4. Failures and mitigations

| Foreseeable problem | Prevention | Detection | Recovery/fallback | Residual risk |
|---|---|---|---|---|
| Unsupported Java/Neo4j pairing | Pin a Neo4j version and use a JDK version explicitly supported by its matching manual | Capture startup logs and `java -version`; perform a clean start/stop check | Switch to supported JDK or official container image | Future Neo4j versions may change supported runtimes |
| Database accidentally committed to Git | Put data/log/config paths outside code where practical; ignore local data paths before initialization | `git status` and repository file scan before committing | Remove generated DB artifacts from index and restore from local data location | A developer may override ignore rules |
| Password or secret exposed | Set a non-default initial password; keep credentials local and ignored; never add secrets to command scripts | Secret scanning and manual config review | Rotate password and remove exposed credential from history as needed | Local machine compromise is outside the prototype's control |
| Service exposed beyond local machine | Bind to loopback; keep firewall and listen configuration local; no remote port publishing | Inspect configured listen address and local network exposure | Stop instance and restore local-only configuration | Host firewall/configuration can be changed outside the project |
| Database process left running and locks files | Provide explicit start/stop instructions and owner process ID | Check port/process and startup logs | Stop through Neo4j command or process manager after confirming the correct instance | Abrupt termination can require recovery time |
| Local data path lost during upgrade/uninstall | Keep data directory separate from binaries; export canonical source/record data; document versioned migration | Verify path before upgrade and run a backup/restore drill | Restore from dump/export or rebuild graph projections from immutable sources | Offline Community backups require stopping the instance |
| Desktop edition confusion | Use Desktop only to connect to CE unless version/edition is explicitly changed by user | Record edition and server metadata in run manifest | Stop experiment and recreate on approved CE instance | UI may visually obscure which edition is connected |
| Local install varies between collaborators | Record versions and exact setup steps; keep configuration template in repository without secrets | Fresh-machine setup walkthrough | Use official container image if environment drift becomes costly | OS/JDK differences may still affect performance |
| DB starts but application cannot connect | Pin driver; document Bolt URI and authentication variables; use health/connectivity check | Adapter smoke check before ingestion; report connection failures distinctly | Restart service or fail closed; do not mark ingestion complete | Port/firewall/credential issues remain environment-specific |
| Performance result reflects one machine's setup | Record hardware, OS, JVM, heap/config, cache state, dataset size, and versions | Include environment manifest with measured results | Repeat with controlled settings; report limits | Single-machine prototype results do not establish production scalability |

## 5. Evidence and limits

- Neo4j's current official Windows guide supports ZIP installation, console startup, and describes supported JDK versions. It notes that service installation is possible and warns that the default LocalSystem account is overly privileged. [Windows installation](https://neo4j.com/docs/operations-manual/current/installation/windows/)
- Neo4j's official Docker manual provides Community images and documents Docker startup. [Docker installation](https://neo4j.com/docs/operations-manual/current/docker/introduction/)
- Neo4j Desktop's current documentation describes the included Developer Edition and its local database management role. This matters because the selected prototype adapter is Community Edition. [Desktop overview](https://neo4j.com/docs/desktop/current/)
- This is an operational configuration decision, so a database benchmark paper cannot determine whether ZIP or container setup is better for this workstation. The trade-off is reproducibility/setup burden and matching the approved edition; performance must later be measured under the recorded environment.

## 6. Decision record and remaining checks

P-04a specifies the Windows Neo4j Community ZIP distribution as a foreground console process, using a supported JDK, loopback access, local credentials, and database paths outside tracked source files. The pinned version, restart, and same-version application recovery have been verified with the synthetic store and a detached copy of the configured store. P-04b–P-04g are separately approved and design-complete. Production storage remains a later post-prototype deployment choice.
