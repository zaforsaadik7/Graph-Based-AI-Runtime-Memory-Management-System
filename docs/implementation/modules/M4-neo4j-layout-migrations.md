# M4 — Neo4j Layout, IDs, Constraints, and Migrations

**Status:** Complete after the user-approved M4 remediation on 2026-12-03. At M4 close, M5 was the next module; see the current implementation plan for present status.
**Governing plan:** [`../../../48_prototype_implementation_plan.md`](../../../48_prototype_implementation_plan.md)
**Approved design sources:** [`../../../06_main_architecture.md`](../../../06_main_architecture.md), [`../../../25_neo4j_graph_storage_layout_proposal.md`](../../../25_neo4j_graph_storage_layout_proposal.md), and [`../../../26_p04c_schema_migrations_proposal.md`](../../../26_p04c_schema_migrations_proposal.md).

## Goal and boundary

M4 establishes how the approved logical graph objects map to Neo4j properties, labels, relationship types, constraints, and indexes. It adds an explicit, versioned migration runner. It does not implement user-facing memory writes, extraction, query routing, traversal, or retrieval. M5 builds durable source intake; M10 owns atomic accepted-memory materialization and creation of semantic projections.

The mandatory graph directory remains the entry point for later retrieval. Each relevant graph object carries its application `graph_id` and `scope_id`; Neo4j internal element IDs are not used as application identity. A `MemoryRecord` remains the authoritative typed interpretation, with source evidence retained separately. Semantic relationship names are resolved through the approved relation registry; arbitrary model text never becomes a Cypher relationship type.

## Implemented layout

### Node labels and property mappings

- `MemoryGraph` — logical graph identity, scope, lifecycle, and directory-generation state.
- `GraphDirectoryEntry` — graph routing summary, key entities, relation/topic labels, lifecycle, time coverage, and generation.
- `SourceItem` — preserved inline content or an external payload reference, media type, provenance, digest, metadata, and source lineage fields.
- `ProcessingRun` — parser/extractor identity and versions, status, warnings, output IDs, and processing times.
- `MemoryRecord` — authoritative interpretation, typed schema/version, source references, interpretation kind, validation/lifecycle state, scope, graph ID, and valid/recorded time.
- `Entity` — application entity ID, graph/scope, canonical name, aliases, and identity-resolution state.
- `TypedValue` — application ID, graph/scope, typed JSON value, unit, and original wording for literal-valued claims.
- `RegistrySnapshot` — immutable relation or event-kind registry version and canonical JSON snapshot.
- `RegistryChange` — append-only change proposal/review evidence shape, including proposer, optional approver, prior/new version, evidence references, validator versions, and timezone-aware occurrence time.

The common wrapper's existing `record_type` is persisted under the approved Neo4j property name `schema_id`. These are two names for the same value; M4 does not create a second, independently editable schema field. Typed payloads, source references, directory key-entity records, registry snapshots, and registry validator-version maps are stored as deterministic JSON text where Neo4j scalar properties cannot preserve the nested structure directly. Timezone-aware instants are stored as ISO-8601 text, while indexable time boundaries and status fields remain scalar properties. Project-owned codecs now cover logical graph and graph-local entity nodes as well as typed literal values; integration tests no longer hand-build those node properties.

The `SourceItem` mapping supports both inline source payloads and an external `payload_ref`. It does not upload blobs or manage an external object store. The `ProcessingRun` mapping preserves partial/failed status and warnings instead of turning an unsuccessful parse into a successful record.

### Relationship vocabulary and safe semantic labels

Structural relationship names are constrained to the code-defined vocabulary: `HAS_DIRECTORY_ENTRY`, `CONTAINS_SOURCE`, `PRODUCED`, `SUPPORTED_BY`, `MENTIONS`, `HAS_ROLE`, `UPDATES`, and `EXTENDS`. Event-to-event relationships use the validated event relation vocabulary (`BEFORE`, `AFTER`, `PART_OF`, and `CAUSES`). The approved relation registry provides canonical semantic names for fact projections. Each semantic projection is source-backed and records memory ID, graph/scope, schema and registry versions, factuality/world mode, valid time, and qualifier JSON. Literal endpoints preserve typed values, units, and original wording. Event-role links preserve role names and repeated role indexes. Unresolved entity identities cannot create semantic projections. History edges point **from the prior record to the newer record**, so adding a version appends to the chronological chain; both endpoint records must match the declared graph and scope. Actual transaction execution remains in M10 so projection, evidence, history, directory update, and outbox intent can be committed under the agreed atomic-write contract. `DERIVES` remains query-time only and is not a stored relationship type.

### Constraints and indexes

The ordered migrations add uniqueness constraints for graph IDs, directory graph IDs, source IDs, processing-run IDs, memory-record IDs, entity IDs, registry snapshot IDs, registry change IDs, and typed-value IDs. They add composite lookup indexes for graph/scope/lifecycle, directory/scope/lifecycle, source/scope/recorded time, memory/scope/graph/validation/recorded time, entity/scope/name, entity graph/name, run/source/start time, registry kind/version, and registry change kind/time. Vector and full-text indexes remain in M11, as planned. Changesets `m4-001` and `m4-002` remain unchanged; `m4-003` adds the typed-value uniqueness constraint and graph-local entity lookup index.

## Migration runner and recovery controls

The prototype uses Liquibase Neo4j as an explicit operator command, with Liquibase Core 5.0.4 and plugin 5.0.4. The local compatibility run used Neo4j Community 5.26.34, Zulu JDK 21.0.13.1, and Maven 3.9.16. This selection is validated only for that version combination; repeat the checks before changing any of those versions.

`prototype/scripts/run-migrations.ps1` loads local settings, requires a password, accepts only loopback Bolt addresses, and targets the explicit `NEO4J_DATABASE`. It enforces the reviewed Neo4j Community 5.26.34, Azul Zulu JDK 21.0.13.1, and Maven 3.9.16 pairing. Before Liquibase runs, a guard verifies server edition/version, selected database status, that recorded changesets are an ordered prefix of the known M4 history, and that populated application data has an operator-confirmed restorable backup (`-BackupVerified`). Liquibase then validates history/checksums before preview/apply. After apply, a second guard requires all expected constraints and waits through repeated checks until every expected index reports `ONLINE`; an incomplete state fails the command. The backup switch is an operator assertion, not proof that a backup file is readable; the restore drill remains an operational responsibility. App startup does not auto-run migrations. Applied changelog entries are immutable; corrections require a new changeset. The lock-release option requires `-NoActiveMigrationConfirmed`; this is a human assertion and must only be used after checking that no runner is active.

## Test inputs and expected results

All test values are synthetic and local. The tests do not claim that extraction is factually correct or that every modality can be parsed.

### Property-mapping unit cases

Thirty-one focused M4 mapping and guard tests exercise these inputs and expected results:

1. **Five typed memory records:** Fact/Claim, Event, Preference, GoalOrPlan, and GenericRecord. Each is mapped to Neo4j-safe properties and decoded again. The schema ID/version, source references, payload, scope/graph IDs, and temporal values must be preserved.
2. **Two source forms:** small inline text/JSON and a PDF represented by an external reference. The original content or reference, declared media type, provenance, and metadata must survive the round trip.
3. **A partial processing run:** one warning and an output ID remain visible with the `partial` status.
4. **A directory entry:** topic summary, key entity/alias, routing labels, time coverage, lifecycle, generation, and update time survive.
5. **Separate registries:** relation and event-kind snapshots keep distinct IDs/kinds despite sharing a version number.
6. **A registry change proposal:** prior/new versions, proposer/approver, evidence references, validator versions, and aware timestamp are preserved; a timezone-naive timestamp is rejected.
7. **Graph, directory, source, processing-output, evidence, and mention links:** matching graph/scope/source/output references are accepted; generation, scope, source, and record mismatches are rejected.
8. **Semantic claims:** an approved predicate and alias create the canonical edge type; the edge retains schema/registry version, factuality/world mode, time, and qualifiers; unknown predicates, unresolved identities, wrong scopes, and unsupported argument shapes are rejected.
9. **Typed literals and event roles/relations:** units/original wording, repeated role indexes, event relation names, and source references are preserved; wrong endpoint types, IDs, scopes, or evidence are rejected.
10. **History edges:** the Neo4j path is prior→newer for both `UPDATES` and `EXTENDS`; self-links and cross-graph/scope endpoints are rejected.
11. **Registry snapshots:** relation and event-kind JSON decode back into their own validated schema types; kind/version/ID mismatches fail closed.
12. **Registry change record, safe relationship names, generated IDs, and canonical JSON:** the earlier timezone, alias, injection-shaped value, invalid ID kind, ordering, and NaN cases remain covered.

### Live Neo4j integration case

The test connects using the local `NEO4J_URI`, explicit database, and credentials loaded from the ignored `.env`. It first checks named constraints/indexes. Within one transaction it creates a graph, directory entry, source, processing run, memory records, graph-local entity, registry snapshot, and registry change; adds directory, source, produced, evidence, and prior→newer history edges using project-owned mapping functions; reads and decodes the graph, entity, and records plus the history path; then rolls back. It confirms every test object is absent afterward. Expected result: structures exist, round trips match, the history path orientation is correct, and rollback leaves no test data.

### Migration compatibility and recovery probes

On the local test database, the pinned runner was exercised against disposable changesets:

- First application created one unique constraint and one data record; a second run reported no changes to apply.
- Editing an already-applied changeset caused checksum validation to fail, as intended.
- A two-step changelog applied its first step and then failed on invalid syntax in step two. After correcting step two, rerunning completed without duplicating the first record.
- Two migration processes were launched together against a changelog that created 300,000 uniquely keyed probe nodes. One runner applied it; the other waited and then reported the database was current. The database contained exactly 300,000 nodes afterward.
- A deliberately created stale lock was released only through the explicit recovery flag after asserting no migration was active.
- The project changelog was previewed and reapplied; it reported no pending changes.

All probe nodes, smoke-test history rows, and the temporary constraint were removed. The database was checked afterward: only the two project changesets remain in the Liquibase history; no probe nodes or lock nodes remain. Project constraints and indexes remain.

## Verification

From `prototype/`, with local Neo4j running and `.env` loaded for the integration test:

```powershell
. .\scripts\load-local-env.ps1
uv run pytest -q
uv run ruff check src tests scripts
uv run ruff format --check src tests
uv lock --check
```

Final results after the approved remediation:

- Full suite, including live Neo4j integration: **135 passed**.
- Ruff lint: passed.
- Ruff format check: passed; 26 files already formatted.
- Lockfile check: passed; 29 locked packages resolved without changes.
- New migration `m4-003` applied; the repeat run reported no changes.
- Migration preflight, Liquibase validation, postflight constraints/index readiness, live history-direction round trip, and rollback cleanup all passed.

## Limits and later modules

- The graph remains logical within one Neo4j database; M4 does not create one physical database per graph.
- M4 defines registry snapshot/change storage shapes but does not authorize or perform registry promotion. M7 validates proposals; M15 owns serialized promotion and audit governance; M10 handles committed notification delivery.
- M4 maps and validates semantic relationship names but does not write semantic projections. M10 owns atomic materialization.
- Vector and full-text retrieval indexes, query routing, traversal, and ranking are not implemented here; M11 and M12 own those.
- No old application-data schema existed on this new prototype database. The initial migration therefore creates constraints/indexes and does not rewrite old records. The code keeps payload schema/version explicit; when a later module introduces an actual record transformation, that migration must include a legacy-version fixture proving old interpretation and source references are preserved.
- M4's runner is deliberately local-only. It is not a production deployment command. A remote deployment mode requires an approved secret/identity, target verification, backup/restore and operational runbook before that mode is enabled.
- The integration test is skipped when `NEO4J_PASSWORD` is absent. Run it with the local environment loaded when validating storage changes.

## Related documentation and references

- Neo4j, **Liquibase Plugin documentation**: https://neo4j.com/labs/liquibase/docs/
- Neo4j, **Liquibase Plugin quickstart**: https://neo4j.com/labs/liquibase/docs/quickstart/
- Neo4j, **Liquibase Plugin configuration**: https://neo4j.com/labs/liquibase/docs/reference-configuration/
- Liquibase Neo4j, **GitHub repository and releases**: https://github.com/liquibase/liquibase-neo4j
