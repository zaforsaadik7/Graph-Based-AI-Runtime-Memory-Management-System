# M4 Completeness and Consistency Audit

**Review status:** User-approved remediation complete (2026-12-03). M4 status is synchronized as complete; M5 may proceed.
**Date:** 2026-12-03 (Asia/Dhaka)
**Scope:** Only M4 Neo4j storage layout, identifiers, constraints, indexes, migration runner, tests, and their agreement with P-04b/P-04c and the implementation plan.

## Current plain-English conclusion

The initial audit below found real gaps in the M4 storage contract and migration safeguards. The user approved the six-step remediation plan. The changes are now implemented, tested against the live local Neo4j database, and reflected in the active plan, README, P-04b/P-04c documents, and M4 module report. The full suite passes **135 tests**, including the Neo4j integration test.

M4 now has codecs for logical graph/entity/value nodes, semantic claims, event roles and event relations, provenance, processing outputs, and version history. It preserves the full typed memory as authoritative while recording graph/scope/schema/time/evidence metadata on projections. `UPDATES` and `EXTENDS` are explicitly prior→newer, and the mapping validators reject graph/scope mismatches. Registry snapshot JSON decodes into the declared validated registry type.

The migration runner now targets an explicit database, checks the pinned local Neo4j Community 5.26.34/JDK 21.0.13.1/Maven 3.9.16 setup, rejects unknown or misordered Liquibase history, gates populated-store migrations on operator backup confirmation, validates Liquibase history/checksums, and confirms required constraints and online indexes after applying changes. Liquibase changeset `m4-003` was applied and a repeated run was a no-op.

The final closeout check found that the live integration test created graph and entity nodes but did not read them back through their codecs. This was closed by adding graph codec round-trip coverage and decoding both nodes from Neo4j inside the rollback-only integration test. Existing migration/readiness tests and module boundaries remain unchanged.

This closes the M4 audit against its approved scope. It does not implement M10's atomic memory writes, M11 retrieval, production backup/restore drills, or graph-scale guarantees.

## What was checked

- Compared P-04b's proposed nodes, relationships, scope rules, payload handling, and failure cases with M4 source and tests.
- Compared P-04c's migration lifecycle, preflight, backup, postflight, and recovery expectations with the migration project and script.
- Inspected the M4 implementation report, current implementation plan, root README, Liquibase changelog/POM/script, property codecs, and unit/integration tests.
- Checked current official Neo4j and Liquibase guidance and the public Neo4j-Migrations repository. Reviewed graph-schema and graph-schema-evolution research for applicable validation/evolution ideas.

## Initial findings and remediation outcomes

The table records the state found before remediation. The final column now reports what was done; it is not a list of pending work.

| Priority | Finding | Evidence at the pre-remediation baseline | Remediation outcome |
|---|---|---|---|
| High | Some approved node/edge storage shapes were missing. | At audit baseline, graph/entity properties were hand-built and semantic/event/history/value relationships lacked validated property mappings. | **Closed:** added validated MemoryGraph, Entity, TypedValue, semantic projection, event role/relation, evidence, mention, processing-output, and history mappings. Integration now uses the project-owned graph/entity codecs and proves prior→newer direction. |
| High | Scope isolation had only a positive-path test. | Baseline integration covered a valid graph/directory path but not mismatches. | **Closed for M4 codecs:** added wrong graph/scope, directory generation, evidence source, history endpoint, and unresolved entity checks. M10/M11 still must enforce the same invariants during actual writes and retrieval. |
| High | Migration preflight and readiness checks were incomplete. | Baseline runner did not verify exact target/history/runtime or postflight readiness. | **Closed for local M4:** explicit DB/version checks, ordered known-history gate, Liquibase validation, populated-data backup confirmation, and bounded index-ONLINE polling are implemented. The confirmation switch does not itself verify a backup restore. |
| Medium | Registry snapshot coverage was one-way. | Baseline tests did not decode stored JSON. | **Closed:** relation and event-kind snapshots round-trip into the proper Pydantic types; mismatched ID/version fails closed. Promotion policy remains with M15. |
| Medium | The initial migration test did not cover a populated store. | The project data store was fresh; there was no real legacy application schema to migrate. | **Mitigated within M4's additive scope:** a temporary populated-store fixture proved the backup gate refuses unconfirmed execution and was removed/verified absent. Since no legacy app schema exists and M4 performs no data rewrite, a legacy data-adoption transformation fixture remains a requirement for the first future data migration, not for this schema-only M4 change. |
| Medium | The prior completion/status documents did not reflect the approved storage boundary. | M4 had been marked complete without documented codec ownership; M10 writes were described without the M4 contract. | **Closed:** M4 now owns codecs and validation, while M10 still owns atomic writes. The module report, implementation plan, README, and P-04c have been synchronized. The user's implementation-plan-review rule remains in Section 13. |
| Low | The P-04c comparison with Neo4j-Migrations was stale. | The earlier note overstated uncertainty and did not reflect the current official support statement. | **Closed:** P-04c now records Neo4j Labs' current statement that Neo4j-Migrations supports Neo4j 5 and 2025.x, with Java 17+ for JVM tooling and native CLI options. Liquibase remains selected because its exact local pairing/recovery behavior was exercised here; no unsupported 2026 compatibility claim is made. |

## Coverage that is already good

- App-generated external IDs are used instead of Neo4j internal IDs.
- The five M3 record families are schema-validated and property-round-tripped.
- Source items support inline content and external references; processing runs preserve partial status and warnings.
- Graph directory and memory-record properties retain graph/scope/version/time fields; complex nested values are stored as canonical JSON text.
- Arbitrary model predicate strings are not accepted as Neo4j relationship types; aliases resolve through the reviewed registry.
- Constraints and indexes are versioned through three immutable changesets.
- The exact local Liquibase/plugin/Neo4j pairing was exercised for fresh apply, repeat apply, checksum drift, partial failure/retry, concurrent invocation, and explicit stale-lock release. All test fixtures were cleaned afterward.
- The remediation test run covered 135 tests, including the live local Neo4j integration case; lint, formatting, and lock checks passed.
- The M4 changeset was applied and repeated successfully. Automated preflight verified the explicit target, exact Neo4j server version, expected ordered migration history, and backup gate; automated postflight verified every expected constraint and all expected indexes in `ONLINE` state. The populated-store gate was manually exercised using a temporary marker and refused execution without backup confirmation; the marker was removed and verified absent.

These checks establish a local prototype base. They do not prove multi-tenant isolation, production deployment readiness, data-scale performance, or complete graph-semantic fidelity.

## Research and implementation sources

- **P-04b Neo4j Graph Storage Layout** and **P-04c Memory Schema Versioning and Neo4j Migrations** are the controlling approved project designs.
- Neo4j's constraint documentation states that property-existence constraints are Enterprise-only; this supports the need for full application-side validation on the selected Community Edition. [Neo4j Constraints](https://neo4j.com/docs/cypher-manual/current/schema/constraints/create-constraints/)
- Liquibase Neo4j documents that one changeset runs in one transaction by default, schema and data operations must be separated, the history is stored in the same database, and concurrent execution against one database is prohibited. The current M4 changelog separates schema changesets from any data transformation, and the local concurrency probe confirmed lock serialization. [Liquibase Neo4j execution model](https://neo4j.com/labs/liquibase/docs/reference-intro/) · [Plugin features](https://neo4j.com/labs/liquibase/docs/reference-features/)
- The peer-reviewed **PG-Schemas: Schemas for Property Graphs** paper proposes a formal way to define graph types and constraints; it supports the recommendation to write a precise schema contract, but does not provide a drop-in Neo4j Community feature. [SIGMOD 2023 paper record](https://doi.org/10.1145/3589778)
- **Estimation, Impact and Visualization of Schema Evolution in Graph Databases** discusses previewing schema-evolution effects and violations before applying changes. It supports migration preflight/impact checks; it does not demonstrate that M4 currently implements them. [MODELS Companion 2024 paper](https://doi.org/10.1145/3652620.3688196)
- Neo4j Labs' **Neo4j-Migrations** page lists support for Neo4j 5 and 2025.x and describes its Java-driver basis; the current docs distinguish the JVM CLI (Java 17+) from native CLI binaries. [Neo4j Labs page](https://neo4j.com/labs/neo4j-migrations/) · [Neo4j-Migrations compatibility docs](https://michael-simons.github.io/neo4j-migrations/current/)

## Approved corrective work plan and completion

The user approved the six-step remediation plan. Its implementation and verification results are:

1. **Contract and ownership — complete:** M4 owns storage codecs/validation; M10 owns atomic memory writes. History arrows are prior→newer in P-04b and the main architecture.
2. **Codecs — complete:** graph/entity/value, semantic fact, event role/relation, source/evidence, processing output, history, and registry snapshot mappings are implemented.
3. **Adversarial tests — complete for M4:** tests cover graph/scope mismatch, stale directory generation, unsupported/unknown claims, unresolved identities, event/history endpoint errors, malformed or mismatched registry data, and migration-history anomalies. Atomic write conflicts/materialization and retrieval authorization remain M10/M11 responsibilities.
4. **Migration checks — complete for the local prototype:** explicit target/version checks, known ordered history, Liquibase checksum validation, populated-data backup confirmation, and bounded index readiness polling. The backup switch is an operator assertion, not proof of restoreability. No old application schema existed, so there was no data transformation to adopt.
5. **Source/status sync — complete:** P-04c comparison updated; M4 report, plan, README, and architecture history direction synchronized.
6. **Final verification — complete:** 135 tests passed including live Neo4j integration; Ruff lint/format and lock check passed; migration apply/repeat, preflight, postflight, and temporary fixture cleanup passed.

## Remaining boundary

At the time this M4 audit closed, M5 durable source intake was next; the current implementation plan now records M1–M5 complete and M6 as current. M10 must enforce these graph/scope/evidence/history rules inside atomic writes, and M11 must enforce them during retrieval. Any future legacy-data migration needs its own valid/invalid baseline fixture and verified backup/restore drill. This audit does not claim production deployment or graph-scale guarantees.
