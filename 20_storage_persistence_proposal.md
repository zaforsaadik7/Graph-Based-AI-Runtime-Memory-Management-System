# Prototype Storage and Persistence: Research-Informed Proposal

**Milestone:** Prototype-readiness, P-04: storage implementation  
**Status:** **Neo4j Community Edition approved for the prototype.** The original SQLite-first recommendation is superseded by the reassessment in [21_storage_backend_reassessment.md](21_storage_backend_reassessment.md). This approval selects the prototype adapter only; it does not select a production backend or close the remaining implementation details listed below.
**Constraints preserved:** The graph directory remains the first retrieval stage; the graph keeps meaningful semantic relationships; source records remain authoritative; typed interpretations are versioned and evidence-linked; all input types remain preservable; Event is prototype-approved and subject to post-prototype architecture review.

## 1. Decision to make

Choose a practical persistence design for the prototype and specify transaction boundaries, source-payload handling, schema migrations, and a replaceable storage interface. This choice should let the team evaluate the memory architecture without turning the prototype into a database deployment project or changing the approved graph semantics.

## 2. Recommendation

The first review recommended SQLite before fully comparing native graph systems. That recommendation is withdrawn. **Neo4j Community Edition is approved as the prototype storage adapter.** LadybugDB remains the embedded alternative and SQLite remains a simple baseline or fallback; neither replaces the approved prototype choice unless a concrete setup blocker is found and brought back for discussion.

Whichever backend is selected, keep an explicit storage interface and external immutable file storage for large/binary source payloads. Preserve the graph directory as the first retrieval stage; keep source records authoritative; represent approved typed records, meaningful semantic relations, named event roles, provenance, and temporal/version links; and bound all graph traversal. Database selection must not change these architecture decisions.

### Candidate store comparison

| Option | Strengths for this prototype | Costs / risks | Assessment |
|---|---|---|---|
| **Neo4j Community Edition (leading candidate)** | Native property graph and Cypher; ACID transactions; server and language drivers fit a shared API used by multiple model clients; schema constraints/indexes; practical graph inspection | Requires a running service and operational setup; Community is single-instance and lacks some Enterprise availability/online-backup features; graph-specific Cypher creates some migration work | Best fit when we want the prototype to exercise the actual graph-centered retrieval and shared-service shape of the intended architecture |
| **LadybugDB (embedded alternative)** | Native property graph and Cypher; in-process setup; on-disk support; avoids managing a separate DB server; active development | Requires predefined typed node/relationship tables; one read-write database object per database path, so multiple application processes need a single API-server wrapper; relatively young ecosystem and migration risk | Strong choice if local simplicity dominates and we are willing to run all writes through one process/API server |
| **SQLite with normalized graph tables (fallback/baseline)** | Single local file; low setup burden; transactions; recursive CTE graph walks; JSON and FTS capabilities | Relational rather than graph-native; recursive traversal, path limits, edge semantics, and graph inspection are application responsibilities; WAL allows concurrent readers but only one writer; foreign keys require explicit activation | Suitable when minimal deployment is the overriding need or as a comparative baseline, but no longer the leading fit for our graph-centric system |
| **PostgreSQL + Apache AGE** | Combines relational and graph data in PostgreSQL; openCypher query support; PostgreSQL transactional/storage foundations; useful if shared source metadata and graph must live together | Requires PostgreSQL plus extension installation/compatibility and Cypher-in-Postgres operational learning; less direct than a dedicated graph service for this prototype | Keep as a serious later alternative if relational source management, SQL integration, and server deployment become central |
| **FalkorDB** | Server-based native graph with OpenCypher-oriented query interface; could serve multiple clients | Requires a server/Redis-style operational component; we have not established from this review that its operational and transaction behavior is a better match than Neo4j for our ingestion transaction needs | Do not select without a focused follow-up on persistence, transaction boundaries, and deployment constraints |
| **Kùzu** | Previously attractive embedded graph/Cypher design | Original repository archived in October 2025; the maintained successor is LadybugDB, but this creates a migration/lineage distinction | Do not adopt the archived project; evaluate LadybugDB instead |

Neo4j Community supports ACID transactions, Cypher, and programming APIs, while clustering and online backup are Enterprise features. LadybugDB offers embedded Cypher graph storage, but its documented process model requires one read-write database object for a given database path; multiple clients should go through one API server process. SQLite supports recursive graph walks, but WAL still permits only one writer at a time and foreign-key support must be enabled. These are product constraints, not performance claims for our workload. [Neo4j editions](https://neo4j.com/docs/operations-manual/current/introduction/) · [Neo4j Docker deployment](https://neo4j.com/docs/operations-manual/current/docker/introduction/) · [LadybugDB data model](https://docs.ladybugdb.com/get-started/) · [LadybugDB concurrency](https://docs.ladybugdb.com/concurrency/) · [SQLite recursive CTEs](https://www.sqlite.org/lang_with.html) · [SQLite WAL](https://www.sqlite.org/wal.html) · [SQLite foreign keys](https://www.sqlite.org/foreignkeys.html)

## 3. Proposed persistence layout

### A. Core tables

- `graph_directory`: graph ID, access scope, topic label/summary, key entity IDs/aliases, relation/topic labels, time coverage, lifecycle state, and update/version marker. **This table remains the required directory-first route.**
- `source_items`: immutable source envelope, payload form or durable payload reference, declared media type, scope, provenance, receipt time, digest, metadata, and parent/revision links.
- `processing_runs`: source ID, parser/extractor and version, configuration, run times, status, warnings, and output IDs.
- `entities`: stable entity IDs, scope, canonical names, aliases, entity type, and resolution state.
- `memory_records`: shared wrapper fields (record type, schema version, source refs, interpretation kind, recorded/valid time, validation/lifecycle state, scope) plus a versioned JSON payload.
- `semantic_edges`: source and target graph objects, meaningful predicate, direction, edge attributes, source claim/record reference, temporal/history fields, and scope. Enforce stable IDs; preserve `UPDATES`/`EXTENDS` versions rather than overwriting history.
- `event_roles`: event record, named role, value/entity or literal, order where relevant, and evidence locator. This retains n-ary events without forcing an event into a single binary edge.
- `record_sources` or equivalent provenance links: record ID, source ID, source locator, and role of the evidence link.
- `schema_migrations`: ordered migration ID/version and applied timestamp.

Add backend-supported uniqueness and referential-integrity constraints. For a SQLite adapter specifically, foreign-key enforcement must be enabled and checked on every connection. Use explicit graph and scope IDs in all reads and writes.

### B. Payloads and indexes

Keep extensible typed fields in a versioned payload, but keep routing, access scope, stable IDs, timestamps, type, lifecycle, and graph relationship endpoints queryable and indexed by the selected backend. Use a canonical JSON interchange form unless measurement justifies a backend-specific representation.

Use the selected backend's lexical indexing where appropriate for directory cards, entity names/aliases, and supported text fields. Embedding/vector search remains a separate replaceable `VectorIndex` adapter keyed by graph/record/source IDs and tagged with embedding model/version. P-04 still needs to choose whether the prototype uses Neo4j's vector index or an external adapter. Embedding-model selection and retrieval ranking/traversal policy remain separate evaluation decisions (P-15/P-07).

### C. Large and binary payloads

Store small text/JSON inline or in the source store according to the adapter's transaction and payload behavior. Store large files, images, audio, video, and archives in a content-addressed blob directory/object store; the database keeps the stable payload reference, digest, media type, scope, and metadata. Never replace the original with parser output.

For file-backed payloads, write and verify the blob before committing a source row that references it. If the database transaction later fails, the result may be an unreferenced blob; keep it and clean it through an audited orphan-recovery process after a grace period. This ordering avoids a committed database pointer to a blob that was never durably written. A later production object store may replace the local blob adapter without changing source IDs.

## 4. Transaction and update boundary

Treat one memory-ingestion commit as a single database transaction containing:

1. Source-item metadata (for inline payloads) or verified external-payload reference.
2. Processing-run status/output IDs.
3. New versioned typed records and their provenance links.
4. New entity candidates/resolutions and semantic edges/role links that passed admission/validation.
5. Graph-directory card updates and searchable index/outbox markers.

If any database write in this unit fails, roll back all those database changes. Do not make a half-graph from a source that failed midway. Parser/model calls happen before the commit and are recorded as processing runs; they are not run while holding a database write transaction. Persistent vector-index updates can be driven from an outbox/change record after the database commit; readers must tolerate temporarily missing vector entries by using lexical/ID lookup and a controlled retry/rebuild path.

Corrections and reprocessing create new memory-record versions linked to the same source or a new corrected source item. They do not replace the original source or erase prior claim/event history. Hard deletion, archive cleanup, and retention cascades are handled under the separately approved lifecycle policy and P-09; routine graph updates should not cascade-delete evidence.

## 5. Replaceable interface

Keep application logic behind interfaces such as:

- `SourceStore`: save/get/list source items and payload streams.
- `MemoryStore`: create/get/version typed records and source/provenance links.
- `GraphStore`: add/query entities, semantic edges, named roles, bounded traversal, and scoped graph reads.
- `DirectoryStore`: filter by scope and retrieve/rank candidate directory cards; it must be called before graph-node search.
- `VectorIndex`: optional upsert/delete/search of embeddings, with model/version metadata.
- `TransactionUnitOfWork`: commit related source/record/graph/directory metadata atomically within the selected backend.

The selected backend is the first adapter. Other backends can be implemented against the same semantic contract. Do not leak backend query syntax, row shape, or JSON representation into retrieval, extraction, TERRA, or LLM-facing code.

## 6. Foreseeable storage failures and mitigation

| Failure | Prevention | Detection | Fallback / recovery | Evaluation case | Residual risk |
|---|---|---|---|---|---|
| Partial ingestion leaves source without records or graph half-written | Atomic DB transaction across source metadata, records, provenance, semantic edges, directory update | Invariant checks for required links and graph cardinality | Roll back; replay from immutable source using idempotency IDs | Inject failure at each write boundary | External blob creation is outside the database transaction and may leave safe orphans |
| Source blob missing after DB commit | Verify durable blob before inserting DB reference; content digest | Read-back/hash check and dangling payload-reference scan | Mark source unavailable/failed; restore from backup/reupload; never invent parsed facts | Simulate blob-write failure and missing object | Local disk loss can affect both DB and blobs unless backup separates them |
| Orphan blobs after failed DB commit | Content-addressed IDs and delayed garbage collection | Compare blob inventory with committed source references | Keep until a grace period expires; delete only through audited cleanup | Crash after blob write but before DB commit | Cleanup races are possible if grace period is too short |
| Duplicate source, retry, or concurrent idempotent write | Stable source/run/output IDs and uniqueness constraints; idempotent commit key | Duplicate-key and duplicate-output monitoring | Return existing committed result or retry after checking status | Replay identical source/run multiple times | Semantically duplicate but byte-different sources still require dedup policy |
| Referential-integrity enforcement is absent or misconfigured | Define and verify the selected backend's constraints and application-level link invariants; for SQLite, enable foreign keys on every connection | Startup assertions and periodic dangling-link checks | Refuse unsafe writes; repair/rebuild from immutable source and provenance links | New connection pool, restart, and adapter conformance cases | Constraint support and behavior vary across backends |
| Cyclic graph or runaway recursive traversal | Visited-node set/path tracking, max depth, row/token/time cap; traversal allowed-edge policy | Query plan and runtime counters; cycle fixture | Stop traversal and return partial evidence with limit status | Cyclic graph, high-degree hub, and deep chain | Limits can cut off a relevant path; P-07 must tune them |
| Out-of-scope graph/record leaks into query | Scope key on all rows and scope filter before directory and graph retrieval | Cross-scope adversarial query tests | Quarantine affected records/index entries and audit accesses | Same entities/aliases across scopes | A bug in any adapter could omit the scope predicate |
| Index is stale after DB commit | Treat DB records as source of truth; outbox with versioned index operations; periodic reconciliation | Compare index version/checkpoint to DB change sequence | Rebuild/replay index; exact-ID/lexical fallback | Crash between DB commit and index write | Temporary retrieval omissions until repair |
| Schema migration drops data or changes meaning | Versioned migrations, backups, forward/backward compatibility rules; keep opaque payload/source | Migration fixture with all record types and old versions; row/link counts | Restore backup or reprocess immutable sources; retain old interpretation version | Upgrade/downgrade and interrupted migration | New semantics may not map losslessly to an older schema |
| SQLite foreign-key/index/FTS build differs across machines | Pin minimum SQLite capabilities; check FTS5/JSON support at startup; migrations validate schema | Capability probe in bootstrap and runtime | Disable optional FTS and use exact/lexical fallback; report unsupported build | Fresh environment and packaged runtime test | Different platform builds may have feature differences |
| Long write locks or multiple agents contend | SQLite WAL for local readers plus queued/serialized writes; keep transactions short; no model calls inside transaction | Busy/lock duration counters | Retry bounded transient failures; queue writes; migrate to server DB only if measurements require it | Parallel read/write and duplicate update load | SQLite remains single-writer; WAL does not provide multi-host writes |
| Crash or power loss around commit | Use documented journal/WAL settings and backups; commit only after payload durability | Startup integrity check and transaction/recovery status | SQLite recovery; restore verified backup if integrity checks fail | Process termination at commit boundaries | Hardware/filesystem failures can exceed software guarantees |
| Directory card and graph updates diverge | Update both in same transaction; derive cards from graph state when repair needed | Compare card version/count/time coverage with underlying graph | Rebuild card/index from authoritative graph records | Crash/update between node insertion and card refresh | Semantic summary fields may need LLM regeneration after rebuild |
| Historical versions accidentally overwritten/deleted | Immutable source rows; new versions; restrictive FK behavior; no cascading delete on normal update | Audit version-chain continuity and evidence links | Restore from audit/backup; reprocess source | `UPDATES`, `EXTENDS`, correction, rollback cases | Administrative deletion policy may intentionally remove dependent records |
| JSON payload has wrong version/malformed data | Validate JSON and schema version before commit; store unknown fields; keep original source | Schema validator and migration checks | Keep raw source/GenericRecord; quarantine invalid typed output | Malformed JSON, unknown field, old schema version | Validation cannot ensure semantic truth |
| Storage backend leaks into system behavior | Backend interfaces and conformance contract; stable IDs/semantic relationships | Run same contract suite against every adapter | Disable incompatible adapter; retain canonical source/record exports | SQLite vs Neo4j adapter conformance using same fixture | Some backends differ in transaction and traversal features |
| Very large memory exceeds embedded-store target | Measure graph size, query latency, DB size, lock time; define a migration trigger before production | Prototype instrumentation for DB and index growth | Move behind another adapter; export/import using stable IDs and schema versions | Synthetic scale-up profile after functional pilot | Migration may expose backend-specific behavior and require re-tuning |
| Backups omit external payloads or indexes | Backup manifest records DB schema/version, blob digest inventory, and index rebuild metadata | Restore drill verifies source IDs and content hashes | Restore DB+payloads; rebuild derived indexes | Restore into a clean location and compare IDs/digests | Backup windows may miss writes unless coordinated |

## 7. Research and implementation basis

- **SQLite official docs** establish transaction/atomicity behavior, recursive CTE graph walks, WAL's reader/writer behavior and single-writer limitation, per-connection foreign-key activation, JSON functions, and FTS5 lexical search: [transactions](https://www.sqlite.org/lang_transaction.html) · [recursive CTEs](https://www.sqlite.org/lang_with.html) · [WAL](https://www.sqlite.org/wal.html) · [foreign keys](https://www.sqlite.org/foreignkeys.html) · [JSON](https://www.sqlite.org/json1.html) · [FTS5](https://www.sqlite.org/fts5.html).
- **Neo4j official docs** establish its ACID transaction model and Cypher/query transaction behavior, supporting it as a native-graph alternative: [database transaction behavior](https://neo4j.com/docs/operations-manual/current/database-internals/) · [transaction API](https://neo4j.com/docs/query-api/current/transactions/).
- **Graphiti** places graph operations behind a `GraphDriver` and has Neo4j/FalkorDB driver paths; this is a practical example of a replaceable backend boundary while retaining one semantic graph API: [Graphiti core](https://github.com/getzep/graphiti) · [driver/provider selection](https://github.com/getzep/graphiti/blob/main/mcp_server/src/graphiti_mcp_server.py).
- **Mem0's current OSS v3 migration documentation** says the prior external graph-store drivers were removed from the OSS SDK, while graph functionality moved to its platform. This is a caution against assuming old graph adapter examples remain current; it is not an endorsement of Mem0's graph semantics for our system: [migration guide](https://github.com/mem0ai/mem0/blob/main/docs/migration/oss-v2-to-v3.mdx).
- **Kùzu's GitHub repository is archived** (archived October 10, 2025), so despite its embedded graph capabilities it is not recommended as a fresh core dependency unless the project explicitly accepts maintaining a fork: [repository](https://github.com/kuzudb/kuzu).

## 8. Revised recommendation and open boundaries

Lead with Neo4j Community Edition for the prototype because a native graph engine directly exercises the system's defining operations—directory-routed graph selection, entity anchoring, meaningful-edge traversal, temporal/version paths, and source-linked evidence—and its server model aligns with later access by multiple LLM clients. Treat this as a fit-based recommendation, not a claim that Neo4j is fastest or universally best. Retain LadybugDB if running a server proves too burdensome and SQLite as a baseline/fallback. The detailed reasons and evidence are in [21_storage_backend_reassessment.md](21_storage_backend_reassessment.md).

The prototype backend and P-04a–P-04g design decisions are approved. P-04 is design-complete; implementation, exact-version compatibility checks, restore and migration drills, vector-index reconciliation, and workload measurements remain. P-10 separately governs authentication, access scope, and multi-client service behavior. Production storage remains a post-prototype deployment choice. See the linked P-04 subproposals for each accepted design and its remaining verification.

## 9. Decision recorded

The prototype will use **Neo4j Community Edition** as its first native-graph adapter. Keep LadybugDB as the embedded alternative and SQLite as a baseline/fallback. Keep source/blob and vector interfaces replaceable, and keep application logic behind backend-neutral storage contracts. This records the approved prototype backend and adapter boundary; P-04's detailed design decisions are accepted, with implementation and verification still outstanding.
