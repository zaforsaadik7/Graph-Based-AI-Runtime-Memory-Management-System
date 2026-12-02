# M4 Completeness and Consistency Audit

**Review status:** Draft for user review; no M4 code or completion status has been changed by this audit.
**Date:** 2026-12-03 (Asia/Dhaka)
**Scope:** Only M4 Neo4j storage layout, identifiers, constraints, indexes, migration runner, tests, and their agreement with P-04b/P-04c and the implementation plan.

## Plain-English conclusion

M4 provides a useful working base: the project has a live Neo4j layout, validated mappings for the main record/source/run/directory types, uniqueness constraints and indexes, a pinned migration tool, and successful local recovery/concurrency checks. The final recorded run passed 117 tests.

However, the evidence does **not** support saying that every P-04b storage requirement has been implemented and tested. The code does not yet provide mappings for `MemoryGraph` and `Entity`; it has no stored-property contract for semantic projection edges, named event-role links, or typed literal-value nodes; and the integration test creates graph/entity properties by hand rather than exercising a project-owned mapper. Scope safety is checked only on one valid graph/scope path, not on an adversarial cross-scope path. Registry snapshots are serialized but are not read back and validated. These are material gaps against the approved physical model.

Migration behavior was tested well for this new local database, but the command does not yet perform all preflight/postflight checks described in P-04c. It restricts itself to loopback; it does not confirm server/database identity and version, enforce the tested Java/Maven versions, or verify that all created indexes have reached `ONLINE` before declaring readiness. Backup/adoption checks are also absent. Those omissions do not invalidate the initial migration on the fresh local prototype database, but they must be resolved or explicitly gated before applying migrations to a populated or production database.

**Recommendation:** treat M4 as **not fully closed against P-04b/P-04c yet**. Keep its completed work. Before M5 depends on persistence, review and approve a short M4 remediation plan, implement missing storage contracts and safety checks, rerun the checks, and then correct the completion status consistently. Actual transactional memory writes and traversal remain in their later modules; M4 should define and test the data shapes those modules must use.

## What was checked

- Compared P-04b's proposed nodes, relationships, scope rules, payload handling, and failure cases with M4 source and tests.
- Compared P-04c's migration lifecycle, preflight, backup, postflight, and recovery expectations with the migration project and script.
- Inspected the M4 implementation report, current implementation plan, root README, Liquibase changelog/POM/script, property codecs, and unit/integration tests.
- Checked current official Neo4j and Liquibase guidance and the public Neo4j-Migrations repository. Reviewed graph-schema and graph-schema-evolution research for applicable validation/evolution ideas.

## Findings and proposed dispositions

| Priority | Finding | Evidence in the current implementation | Proposed disposition |
|---|---|---|---|
| High | Some approved node/edge storage shapes are missing. | There are codecs for `MemoryRecord`, `SourceItem`, `ProcessingRun`, and `GraphDirectoryEntry`; `MemoryGraph` and `Entity` are hand-built only inside the integration test. Semantic relationship resolution returns a safe type name, but there is no property codec for its `memory_id`, graph/scope, time, qualifiers, or evidence. `HAS_ROLE`, `UPDATES`, and `EXTENDS` are names in an enum, not validated edge records. Typed literal-value and event-role representations are also absent. | Add explicit codecs/contracts and round-trip tests for graph/entity nodes, evidence/history links, semantic projections, and the event-role/value shape required by P-04b. Keep actual transaction execution in M10, but make the storage contract M10 must obey explicit now. If a proposed shape belongs to a later module, document that allocation without claiming the M4 contract is already complete. |
| High | Scope isolation has only a positive-path test. | The integration test verifies one graph and directory with matching scope. It does not test a wrong-scope endpoint, a record linked to a source from another scope, or a shared entity reached through two graphs. The M4 code has no write adapter that prevents callers from bypassing these mappings. | Add fail-closed invariant checks and negative fixtures for mismatched graph/scope references. At M10/M11, require the same checks on committed writes and traversal paths. Keep Community Edition's lack of per-user database roles explicit. |
| High | Migration preflight and readiness checks are incomplete. | The script checks for a password, Bolt, loopback host, Maven availability, and an explicit stale-lock confirmation. It does not assert the expected Neo4j/JDK/Maven version or target database identity, check the prior migration state before changes, require a verified backup for data-changing migrations, or poll index state after creation. A separate audit query on the current local database showed its expected named indexes online, but the runner does not enforce that condition. | Keep the local loopback guard. Before a migration can touch existing data, add explicit target/version/history preflight; require an operator-verified backup for destructive or bulk data changes; verify all expected indexes/constraints are online after apply; fail with a clear repair instruction if they are not. The initial empty-database bootstrap can record why no data backup was required. |
| Medium | Registry snapshot write coverage is one-way. | Tests check relation/event-kind snapshot IDs and create a relation snapshot, but there is no decoder that checks the stored JSON against its declared kind/version, and the integration test does not compare the snapshot readback. Registry-change property storage does receive readback equality coverage. | Add snapshot decode/validation and independent round trips for relation and event-kind snapshots. Verify a kind/version mismatch fails closed. Keep promotion policy with M15. |
| Medium | The initial migration test does not cover an existing populated store. | The live database was fresh. The uniqueness constraints were not challenged with duplicates or missing IDs; only index names, not index state, were checked. No old-record fixture was migrated. | Add a disposable adoption fixture containing valid old-schema records, duplicates, incomplete nodes, and a wrong baseline. Verify migration preflight stops safely and that a valid additive migration preserves existing record/source/version data. Do not use a destructive migration against the project data to create this fixture. |
| Medium | The completed-status claim got ahead of the architecture contract. | The M4 plan/report were marked complete, and the implementation moved semantic writes to M10, before the user had reviewed an M4 plan report. M4's initial approved plan row included entities and semantic projections; the post-implementation plan now describes only a vocabulary and says M10 writes them. The new rule in Section 13 of the working rules addresses the missing plan-review step for future work. | Review the proposed M4 boundary and remediation plan with the user. After approval and implementation, update the report, plan, README, and P-04c together. Keep historical commits intact; do not silently rewrite the record of what happened. |
| Low | The P-04c comparison with Neo4j-Migrations is stale. | It says current 2026 compatibility still needs checking and suggests less evidence of current support. The public repository currently states that it supports Neo4j 5 and all 2025/2026 releases, and documents a Java 17 minimum for the JVM CLI/API. | Correct the comparison to reflect the current repository. This does not by itself justify replacing Liquibase: Liquibase 5.0.4 was exercised with the exact local Neo4j version, while Neo4j-Migrations was not run in this project. Decide on the prototype's runner from measured compatibility and operational fit, not stale wording. |

## Coverage that is already good

- App-generated external IDs are used instead of Neo4j internal IDs.
- The five M3 record families are schema-validated and property-round-tripped.
- Source items support inline content and external references; processing runs preserve partial status and warnings.
- Graph directory and memory-record properties retain graph/scope/version/time fields; complex nested values are stored as canonical JSON text.
- Arbitrary model predicate strings are not accepted as Neo4j relationship types; aliases resolve through the reviewed registry.
- Constraints and indexes are versioned through two immutable changesets.
- The exact local Liquibase/plugin/Neo4j pairing was exercised for fresh apply, repeat apply, checksum drift, partial failure/retry, concurrent invocation, and explicit stale-lock release. All test fixtures were cleaned afterward.
- The M4 test run covered 117 tests, including the local Neo4j integration case; lint, formatting, and lock checks passed.
- During this audit, the local Neo4j integration suite was rerun: 117 passed. A direct post-migration inspection confirmed Neo4j Community 5.26.34, both local databases online, the expected named indexes in `ONLINE` state, and zero application/test nodes. This is a manually observed state; the runner still needs an automated postflight check.

These checks establish a local prototype base. They do not prove multi-tenant isolation, production deployment readiness, data-scale performance, or complete graph-semantic fidelity.

## Research and implementation sources

- **P-04b Neo4j Graph Storage Layout** and **P-04c Memory Schema Versioning and Neo4j Migrations** are the controlling approved project designs.
- Neo4j's constraint documentation states that property-existence constraints are Enterprise-only; this supports the need for full application-side validation on the selected Community Edition. [Neo4j Constraints](https://neo4j.com/docs/cypher-manual/current/schema/constraints/create-constraints/)
- Liquibase Neo4j documents that one changeset runs in one transaction by default, schema and data operations must be separated, the history is stored in the same database, and concurrent execution against one database is prohibited. The current M4 changelog separates its two schema changesets and the local concurrency probe confirmed lock serialization. [Liquibase Neo4j execution model](https://neo4j.com/labs/liquibase/docs/reference-intro/) · [Plugin features](https://neo4j.com/labs/liquibase/docs/reference-features/)
- The peer-reviewed **PG-Schemas: Schemas for Property Graphs** paper proposes a formal way to define graph types and constraints; it supports the recommendation to write a precise schema contract, but does not provide a drop-in Neo4j Community feature. [SIGMOD 2023 paper record](https://doi.org/10.1145/3589778)
- **Estimation, Impact and Visualization of Schema Evolution in Graph Databases** discusses previewing schema-evolution effects and violations before applying changes. It supports migration preflight/impact checks; it does not demonstrate that M4 currently implements them. [MODELS Companion 2024 paper](https://doi.org/10.1145/3652620.3688196)
- The **Neo4j-Migrations GitHub project** is a current alternative to compare: its README describes Cypher/programmatic migrations, a history subgraph, Neo4j 5 and 2025/2026 support, and Java 17+ for its JVM tooling. [GitHub repository](https://github.com/michael-simons/neo4j-migrations)

## Proposed corrective work plan for review

This is a proposal, not authorization to change M4 code. If approved, do it as a bounded M4 remediation before M5, in this order:

1. **Confirm the M4 storage contract:** enumerate node/edge property shapes from P-04b, assign execution ownership (M4 codecs versus M10 transactional writes), and resolve any conflict with P-06 identity sharing. Expected output: one reviewed schema table with required/optional properties and edge direction.
2. **Complete codecs and validators:** add graph/entity and edge/value/role mapping where the approved contract requires it; add registry snapshot decoding; reject unsupported or inconsistent version/kind data.
3. **Add adversarial tests:** wrong scope/graph, source from a different scope, duplicate evidence/projections, multiple sources with conflicting claims, old payload versions, malformed JSON, invalid/unknown relation names, and directory graph/scope mismatch. Tests that require transaction materialization remain assigned to M10 but must have a named acceptance test there.
4. **Strengthen migration preflight/postflight:** validate exact target database and tested versions; verify expected migration history; wait for and assert index/constraint readiness; add a safe populated-store adoption fixture; document backup gates for future data-changing migrations. Keep automatic destructive recovery prohibited.
5. **Update sources and status:** correct the stale Neo4j-Migrations comparison; refresh M4/P-04c/plan/README status only after all checks pass; record the final decisions and test evidence in the M4 report.
6. **Final checks:** run unit tests, live Neo4j integration tests, migration apply/repeat/recovery probes, scope invariants, lint/format/lock checks, and a cross-document M4 status search. Report actual inputs and outputs before proceeding to M5.

## Approval boundary

No M4 source code, migration, architecture semantics, or completion status was changed by this audit. The user should review the findings and proposed corrective work plan before any M4 remediation or M5 implementation begins.
