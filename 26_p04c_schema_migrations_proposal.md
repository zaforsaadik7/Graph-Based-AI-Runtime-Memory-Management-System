# P-04c Proposal: Memory Schema Versioning and Neo4j Migrations

**Milestone:** Prototype readiness, P-04c  
**Status:** User-approved 2026-11-30; M4 implementation and exact-version compatibility checks complete for the pinned prototype setup.
**Scope:** Decide how stored memory-record payloads evolve and how Neo4j structural/data migrations are versioned, applied, checked, and recovered.  
**Preserved decisions:** Neo4j Community Edition is the prototype backend; P-04b's approved labels, IDs, graph directory, semantic relationships, source/evidence links, `UPDATES`/`EXTENDS`, and versioned JSON payload placement remain unchanged. This proposal does not redefine record families or extraction semantics.

## 1. Decision in brief

Use **two independent version tracks**:

1. Every `MemoryRecord` carries a `schema_id` and `schema_version` that say how to interpret its canonical JSON payload. Preserve old versions and never silently reinterpret a stored payload.
2. Neo4j's schema and graph-structure changes are recorded in a separate ordered database-migration history. Apply immutable, reviewed migrations through a single controlled deployment command, not automatically from each app process.

For the runner, **Liquibase Neo4j was the preferred candidate** because it provides an existing change log and migration-history mechanism and supports Community Edition. M4 tested the exact prototype combination: Neo4j Community 5.26.34, Liquibase Core 5.0.4, Neo4j plugin 5.0.4, and Zulu JDK 21.0.13.1. The plugin documentation does not itself certify every possible version combination, so repeat the compatibility checks before upgrades. The project-owned runner remains a fallback if the tested pairing becomes unsuitable. This is a tool selection, not a change to the graph model.

## 2. Why the two versions must not be conflated

| Version | Applies to | Example | What it answers |
|---|---|---|---|
| Record schema version | One `MemoryRecord` payload | `FactClaim`, version `1.2` | “Which fields and meanings does this payload use?” |
| Database migration version | The Neo4j database as a whole | `2026-04-add-record-schema-index` | “Which constraints, indexes, or structural data changes have been applied?” |

A new payload schema may be introduced without changing Neo4j indexes. A new index may be added without changing the payload schema. Keeping these independent avoids making old records appear to have a new shape simply because the database changed.

## 3. Record-payload versioning rules

### 3.1 Fields on each authoritative record

Each typed `MemoryRecord` should carry:

- `schema_id`: stable type/schema name, such as `FactClaim` or `Event`.
- `schema_version`: explicit version for that payload, initially a simple integer or `major.minor` string chosen once in P-05.
- `payload_json`: canonical JSON text for the extensible payload, as approved in P-04b.
- `record_id`, `source_item_id`, and any prior-record relationship needed to preserve provenance and `UPDATES`/`EXTENDS` history.

P-04c chooses the presence and behavior of version markers; P-05 will choose the exact schema definition language, validation library, and field-level rules.

### 3.2 Compatibility policy

- **Additive, backward-compatible change:** publish a new schema version. A reader may support both old and new versions. Do not rewrite old records solely to make version numbers match.
- **Breaking interpretation change:** create a new versioned `MemoryRecord` derived from the same source evidence and link it to the previous record using the approved history relationship (`UPDATES` or `EXTENDS`, according to meaning). Keep both records and their provenance.
- **Read of an unknown or invalid version:** do not guess. Preserve the source, return an explicit unsupported/invalid-record status to the caller, and use a safe generic/source-evidence path if the query can still be answered from original material.
- **Migration of payloads:** only run a separately identified, deterministic, repeatable backfill when a measurable need exists. Record which source and record IDs were converted, the converter version, and the result. Never overwrite the only source or prior record.
- **Removal of old readers:** only after inventory proves that no retained record uses the older version, or after a deliberate compatibility policy says those records remain readable through a version adapter.

The `UPDATES`/`EXTENDS` links already preserve historical record evolution. Schema versioning complements that feature; it does not replace or weaken it.

## 4. Database migration policy

### 4.1 Migration unit and history

Maintain an ordered, checked-in migration changelog. Each migration has a stable ID, description, checksum, author/source version, and any applicable preconditions. The database history records successfully applied IDs/checksums and the execution metadata the runner supports; detailed attempt/failure diagnostics go to a protected deployment log. Do not assume a failed or partially completed change has an accurate “failed” history row: inspect the graph and runner logs. Changing an already-applied migration is a hard error; make a new migration instead. When upgrading Liquibase/plugin versions, test their checksum and history behavior on a restored copy before touching the target database.

Use one controlled migration process per target database. The application should check that the database is at an accepted migration level and refuse incompatible writes with a clear diagnostic. Application startup must not have every instance attempt to migrate concurrently.

### 4.2 Safe change pattern

1. **Prepare:** pin the Neo4j server, plugin, Liquibase core, Java runtime, and app versions. Review the migration and its checksum into source control.
2. **Preflight:** verify database identity/version, expected prior migration state, constraints/indexes, free disk/transaction headroom, and backup health. Fail closed when assumptions are false.
3. **Trial:** restore a recent copy or create a representative test database; apply the migration; run data-integrity and application compatibility checks.
4. **Protect:** take and verify a recoverable backup before any migration that can change or remove data, storage formats, or many records. Back up external source/blob storage and its manifest consistently with graph references.
5. **Apply:** use one migration runner; separate Neo4j schema operations (constraints/indexes) from data transformations into separate changesets where the plugin requires it. Use bounded, resumable batches for large backfills. Treat each non-transactional batch as potentially partially committed: make it idempotent, record a durable key/range checkpoint or make the completed work discoverable from the data itself, and verify/reconcile before retry. Do not rely on the migration tool to know which statements in a failed non-transactional changeset already ran. For scans of mutable records, pause writes for the maintenance window or establish a high-water mark and run a catch-up pass for records created/changed during the backfill. Do not assume one index scan sees a stable snapshot while concurrent writers modify indexed values.
6. **Verify:** check migration history/checksum, constraint and index state, record counts and required links, sampled payload validity, directory routing, and application read/write compatibility.
7. **Release:** permit only app versions compatible with the resulting DB migration level. For zero-downtime or rolling deployments, use expand/migrate/contract: add compatible structure first, deploy readers/writers that support both states, backfill, then remove old structure in a later migration after all old app versions are retired.

For the initial single-machine prototype, a maintenance-window migration is simpler and appropriate. The same versioned change log, validation, backup, and compatibility discipline remains useful in production; production may add automated deployment orchestration and online backup without changing the migration contract. If a production rollout must remain online, use the stated expand/migrate/contract process plus a high-watermark/catch-up strategy (or equivalent dual-compatible write behavior) so concurrently arriving records are not missed.

### 4.2.1 Fresh database versus adopting an existing database

- **Fresh database:** apply the complete initial changelog from an empty supported Neo4j database, then verify the expected indexes, constraints, and graph invariants.
- **Existing/populated database:** inventory the actual schema and data first, compare it with the expected baseline, and identify drift or duplicates. Only mark/baseline a migration as already applied after this comparison proves the database really matches its effects. Otherwise create a corrective migration. Never use a “mark applied”/changelog-sync operation to skip unknown changes merely to make the tool pass.
- Preserve an exported schema snapshot, database identity, migration version, record counts, and source/blob manifest with the adoption report. This makes later audits distinguish a clean bootstrap from an adopted historical store.

### 4.3 Recovery and rollback

Do not promise that arbitrary graph/data migrations can be automatically rolled back. A Cypher operation may have committed before the runner records completion, or a data transformation may discard information needed to reverse it.

- Prefer additive changes and reversible metadata/index changes where practical.
- For data migrations, write idempotent forward repair or compensating migrations and retain the old records/source evidence.
- On uncertain partial completion, stop writes, inspect the migration ledger and graph invariants, then resume an idempotent migration or restore the verified pre-migration backup.
- Neo4j server-version upgrades are separate from application schema migrations. Neo4j documents that server downgrades are unsupported; a failed server upgrade requires restoring a pre-upgrade backup with a compatible earlier server version. A backup is not a “downgrade” button.
- Test restore procedures, including source/blob objects, IDs, manifests, encryption keys, and a database version compatible with the restore target.

## 5. Migration-runner assessment

| Option | Strengths | Risks/limits | Recommendation |
|---|---|---|---|
| Liquibase Neo4j plugin | Ordered change log and tracking; Community support; external deployment command; exact pinned pairing was exercised with this project's local server | Adds Java/Maven setup; future server/plugin upgrades need a repeat of the compatibility checks; no application-data backfill is part of M4 | **Selected for the prototype:** Liquibase Core and Neo4j plugin 5.0.4 with Neo4j Community 5.26.34, tested on the local setup. Keep the migration contract independent of this tool and recheck compatibility before upgrades. |
| Neo4j-Migrations | Purpose-built, Cypher-oriented migration tool built on the official Neo4j Java driver; has CLI, native CLI binaries, Maven/plugin and API options | Neo4j Labs' current page lists Neo4j 5 and 2025.x support; its JVM Core/CLI needs Java 17+, while its native CLI does not. This project did not test the exact Neo4j 5.26.34 pairing or migration/recovery cases. | Keep as a credible alternative, but do not switch from the locally tested Liquibase pairing without a side-by-side compatibility and recovery exercise. |
| Project-owned runner | Minimal dependencies and can fit the Python prototype | Project must correctly implement locking/single-runner behavior, checksums, history, transaction boundaries, preconditions, retries, reporting, and recovery | Fallback only if Liquibase compatibility fails or integration cost proves disproportionate; implement the full contract in this proposal. |

**Compatibility gate completed for the selected prototype versions:** on Neo4j Community 5.26.34, using Zulu JDK 21.0.13.1, Maven 3.9.16, Liquibase Core 5.0.4, and the Neo4j plugin 5.0.4, the runner applied constraints/indexes, repeated an up-to-date run, rejected a changed checksum, recovered from a failed changeset without duplicating the already-applied first step, serialized two simultaneous runners, released an explicitly confirmed stale lock, and worked with the Python Bolt driver. The test fixtures were removed afterward. Online backfill/catch-up behavior and tool-upgrade behavior were not part of M4: M4 contains no application-data backfill, and any later migration/tool upgrade must add a tested fixture before use. Do not infer compatibility for other version combinations.

**M4 remediation added local target checks:** the runner now requires an explicit database name and the tested Neo4j Community/JDK/Maven versions, checks that Liquibase history is an ordered prefix of this project's known changesets, rejects populated application data unless an operator confirms a restorable backup, validates Liquibase checksums, and verifies all expected constraints/indexes after apply. A populated-store synthetic fixture confirmed that preflight refuses an unconfirmed migration and that cleanup leaves no fixture behind. These are local prototype safeguards; the operator backup switch is not a restore test.

**Alternative source reviewed during remediation:** Neo4j Labs' current Neo4j-Migrations page lists Neo4j 5 and 2025.x compatibility and documents its driver-based approach and native/JVM CLI distinction. It does not establish compatibility with every server release or reproduce this project's recovery tests. [Neo4j Labs: Neo4j-Migrations](https://neo4j.com/labs/neo4j-migrations/) · [Neo4j-Migrations documentation: compatibility and requirements](https://michael-simons.github.io/neo4j-migrations/current/)

## 6. Foreseeable failure cases and mitigations

| Failure | Prevention and detection | Recovery / fallback | Residual risk |
|---|---|---|---|
| Old app reads an unsupported payload version | Explicit `schema_id`/version; compatibility check; unknown-version fixtures | Return unsupported status; use retained source evidence or older reader | Some answers may be unavailable until reader support is added |
| Payload version changes but old records are silently relabeled | Immutable version marker; code review rule; checksum/record audit | Restore prior payload or create corrected derived record; preserve history | Incorrect app release may briefly misread data |
| Breaking schema change loses earlier facts | New record version and source linkage; no in-place destructive rewrite | Re-extract/rebuild derived record from original source | Original source may itself be unavailable if external storage is lost |
| Two migration processes run together | One controlled deployment command; lock/lease and preflight | Stop both, inspect actual graph/history, resume one after reconciliation | Process/host failures can leave a lock requiring operator review |
| Migration partly commits but history entry is absent | Idempotent steps, checksums, explicit transaction behavior; inspect postconditions | Reconcile state and rerun safely or restore backup | Neo4j/plugin transaction boundaries may make some changes non-atomic |
| Schema operation and data operation are bundled incompatibly | Separate changesets per plugin/Neo4j rules; compatibility fixture | Split and rerun with a new migration ID | Adds deployment steps and time |
| Large backfill exhausts memory or times out | Bounded batches, checkpoints, progress counters, representative load test | Resume from last verified key; throttle or pause | Backfill may take longer than planned |
| Migration checksum changes after release | Immutable files and checksum enforcement | Restore original file; add a new migration | Manual database edits can still cause drift |
| Preconditions pass on wrong database/environment | Verify database identity, environment, expected prior version and scope | Abort before applying; restore if wrong target was changed | Human deployment mistakes remain possible |
| Index/constraint build fails due to duplicates or invalid data | Preflight duplicate scan; run on copy; uniqueness checks | Repair duplicates with provenance-preserving policy, then retry | Data conflicts may need semantic review, outside a generic migration |
| Constraint/index is accepted but not online/available yet | Poll index/constraint state; gate app release on readiness | Wait, rebuild, or use supported fallback lookup | Query performance may degrade while unavailable |
| Backfill creates duplicate nodes/edges | Stable app-generated IDs and uniqueness constraints; idempotent `MERGE`; count/reconciliation checks | Deduplicate only with preserved source IDs and audit trail | Incorrect key design can still create false merges |
| App version incompatible with DB migration level | Explicit compatibility matrix and startup/health gate; expand/migrate/contract | Roll back app deployment while DB stays in compatible expanded state | Not every old binary can run after a destructive contract step; delay that step |
| Backup exists but is corrupt/incomplete or mismatched with source blobs | Scheduled restore drill; manifest/checksum; paired source/blob snapshot | Restore last verified matching set; reconcile dangling refs | Recovery point may be older than desired |
| Neo4j server upgrade is confused with data-schema migration | Separate version tracks/runbooks; pin server binary and migration tool | Restore pre-upgrade backup using compatible server; follow Neo4j upgrade guide | Downgrade of upgraded store is unsupported |
| Liquibase plugin works on one Neo4j release but not the pinned current release | Exact-version smoke check before selection; lock versions | Use contract-compatible project-owned runner, or pin compatible Neo4j LTS/release after review | Tool compatibility may change in future releases |
| Manual DB edits bypass changelog | Restricted DB credential usage; drift checks; migration-only schema changes | Reconcile intended state and add a migration to capture correction | Community Edition role limits mean operational credential protection matters |
| Migration history is deleted or edited | Back up ledger with graph; checksum and periodic audit/export | Reconstruct from checksums/logs and actual schema; require operator review | Reconstruction can be ambiguous after manual changes |
| Existing database is incorrectly marked as already migrated | Inspect actual constraints, indexes, labels, data invariants and duplicates before baseline/sync; retain a signed-off baseline report | Remove the incorrect baseline marker only after reconciling applied changes; run corrective migrations | Manual legacy structure may be hard to map reliably |
| Non-transactional or batched changeset fails after some batches commit | Treat every batch as partial; idempotent keyed ranges, durable checkpoint/progress, one controlled process, explicit postcondition checks | Stop writes; inspect completed keys/data; reconcile then resume from verified checkpoint or restore backup | A defect in checkpoint logic can skip or repeat a range |
| Backfill misses or double-processes records changed/created during its scan | Prototype maintenance window; for online runs, use a high-watermark, stable key ranges, and catch-up pass; reconcile by stable record ID | Pause writes if possible; identify affected time/key ranges and rerun idempotently | Concurrent changes to scan keys can still cause anomalies if the algorithm lacks a stable cursor |
| Developers create conflicting migration IDs/order in parallel branches | Allocate IDs through a serialized sequence or unique timestamp-plus-author scheme; detect duplicate IDs/checksum/order conflicts before merge | Rebase and issue a new migration ID; never rewrite an already-applied shared migration | Coordination mistakes can delay a release |
| Backfill misses or double-processes records changed/created during its scan | Prototype maintenance window; for online runs, use a high-watermark, stable key ranges, and catch-up pass; reconcile by stable record ID | Pause writes if possible; identify affected time/key ranges and rerun idempotently | Concurrent changes to scan keys can still cause anomalies if the algorithm lacks a stable cursor |
| Developers create conflicting migration IDs/order in parallel branches | Allocate IDs through a serialized sequence or unique timestamp-plus-author scheme; detect duplicate IDs/checksum/order conflicts before merge | Rebase and issue a new migration ID; never rewrite an already-applied shared migration | Coordination mistakes can delay a release |
| Liquibase/plugin upgrade recalculates or interprets checksums differently | Pin runner versions; test tool upgrades against restored database; export checksum/history before and after | Follow the tested tool-upgrade procedure or stay on the known-good runner; never edit migration content to silence mismatch | Tool upgrades can require maintenance windows or reviewed checksum updates |
| Two runners race or a stale Liquibase lock blocks deployment | Liquibase Neo4j documents a unique `__LiquibaseLock` node and prohibits concurrent runs on the same database; test rejection and stale-lock handling against pinned versions; keep one externally controlled migration job | Confirm no migration process/transaction is active; inspect graph and history before clearing/releasing a stale lock | Forced lock removal during an active migration can corrupt migration state |
| Migration command targets the wrong Neo4j database within the correct server | Validate server identity, database name, environment marker, expected scope/counts, and explicit target in deployment config | Stop immediately; restore from the correct pre-migration backup and reconcile external source storage | Correct credentials can still point to the wrong database |
| Migration alters semantic projection edges but not authoritative memory records | Reconcile projections against authoritative versioned records; preserve source/evidence IDs; include sampled query-path checks | Rebuild affected projections from authoritative records with a deterministic migration/re-index job | Rebuild can reproduce a pre-existing interpretation error; semantic validity remains P-05/P-06 |
| Data migration uses wrong scope/graph ID | Scope/graph invariants in fixture; verify counts per scope and directory references | Restore or run a corrective, source-linked migration | A bad broad update could affect many records before detection |
| Neo4j or Liquibase version changes unexpectedly | Lock exact binaries/dependencies and capture hashes; upgrade in a separate change | Re-run compatibility suite before upgrade; restore supported backup if needed | Future releases can introduce behavior changes |
| Disk fills during migration or backup | Capacity preflight, free-space alert, backup destination check | Stop safely, free/expand capacity, resume if idempotent or restore | Disk failure during commit can require recovery from backup |
| Migration logging exposes sensitive payloads | Log IDs/counts/status, not full source or payload values; restrict logs | Rotate/restrict affected logs and follow incident process | Diagnostic detail may be limited without carefully scoped audit records |

This is an extensive predictable-case plan, not a guarantee against every failure. P-04d handles normal ingestion atomicity/idempotency; P-04e handles the full backup/restore contract; P-05 defines concrete payload validation; P-06 handles extraction/entity-resolution quality. P-04c must integrate with those approved decisions without replacing them.

## 7. Suggested implementation layout (decision-level only)

```text
migrations/
  changelog.yaml                 # ordered root changelog
  neo4j/
    0001_initial_constraints.cypher
    0002_directory_indexes.cypher
    0003_<future_change>.cypher
schemas/
  FactClaim/<versioned-schema>   # exact format selected in P-05
  Event/<versioned-schema>
  Preference/<versioned-schema>
  GoalOrPlan/<versioned-schema>
```

The directory names are illustrative. The chosen runner may require a different file format. Keep schema definitions distinct from Neo4j structural migrations, and never put database credentials in migration files.

## 8. Decision record

P-04c decision record:

1. **Approved:** two independent version tracks; explicit schema ID/version; retain old versions/source; unknown schema fails safely; breaking interpretation creates a linked new record rather than relabeling the old one.
2. **Approved:** controlled immutable migrations; ordered/checksummed changelog; one runner; additive-first changes; preflight and test-on-copy; resumable batches; verified backup before consequential changes; and forward-fix/restore rather than universal rollback promises.
3. **Selected by M4 for the prototype:** Liquibase Neo4j Core/plugin 5.0.4 on the tested local Neo4j 5.26.34 + Zulu JDK 21.0.13.1 setup. Recheck before upgrades; retain the project-owned runner as a fallback only if required.

P-04c remains approved. M4 selects the tested pairing for the prototype, subject to repeat validation before any dependency/server upgrade. No alternate runner is currently selected.

## 9. Sources reviewed

- Neo4j, **Liquibase Plugin documentation** (current plugin version, minimum Neo4j version, Community/Enterprise support, matching-core compatibility): https://neo4j.com/labs/liquibase/docs/
- Neo4j, **Liquibase Plugin feature reference** (changesets, transactions, preconditions, schema/data operation separation): https://neo4j.com/labs/liquibase/docs/reference-features/
- Neo4j, **Liquibase Plugin mental model** (history graph and non-concurrent execution lock): https://neo4j.com/labs/liquibase/docs/reference-intro/
- Liquibase, **Preconditions** (halt safely when database assumptions are false): https://docs.liquibase.com/community/user-guide-5-0-4/what-are-preconditions
- Neo4j, **Concurrent data access** (read-committed behavior and index-scan anomalies under concurrent mutation): https://neo4j.com/docs/operations-manual/current/database-internals/concurrent-data-access/
- Liquibase Neo4j plugin, **GitHub repository and releases** (maintenance/release state): https://github.com/liquibase/liquibase-neo4j · https://github.com/liquibase/liquibase-neo4j/releases
- Neo4j, **Upgrade and Migration Guide** (test environments, version paths, no server downgrade): https://neo4j.com/docs/upgrade-migration-guide/current/
- Neo4j, **2025–2026 upgrade guidance**: https://neo4j.com/docs/upgrade-migration-guide/current/version-2025-2026/
- Neo4j, **Backup restore guide** (restore-version compatibility): https://neo4j.com/docs/operations-manual/current/backup-restore/restore-backup/
- Neo4j, **Release Notes** (current released server line; checked 29 November 2026): https://neo4j.com/release-notes/
- Neo4j-Migrations, **documentation and implementation** (alternative reviewed): https://neo4j.com/labs/neo4j-migrations/ · https://github.com/michael-simons/neo4j-migrations
