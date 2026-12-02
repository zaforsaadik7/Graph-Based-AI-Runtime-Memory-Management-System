# P-04 Storage Backend Reassessment

**Date:** 2026-11-27  
**Status:** Research recommendation accepted for the prototype: Neo4j Community Edition. Production backend remains undecided.  
**Supersedes:** The SQLite-first recommendation in the initial version of [20_storage_persistence_proposal.md](20_storage_persistence_proposal.md).  
**Architecture decisions preserved:** graph directory is consulted before selecting graph(s); graph relationships carry their actual semantic meaning; source records remain authoritative; typed interpretations retain provenance and time/version links; traversal is bounded; TERRA and its grader stay above the storage adapter; graph semantics are not changed by this database choice.

## 1. Decision question

Which storage backend best supports this project's prototype and its intended architecture: directory-first routing across logical graphs, semantic multi-hop traversal, versioned and source-linked memory records, ingestion updates, and eventual access through a shared interface by more than one LLM?

This is a workload-fit decision, not a search for the universally fastest graph database. A general graph-database benchmark cannot establish which product is fastest for our memory workload. We should choose a technically suitable prototype backend, then measure end-to-end behavior on our own defined workload before making performance claims.

## 2. Revised recommendation

**Neo4j Community Edition is the approved prototype backend.** It best represents the system's defining graph operations while its server-and-driver model permits multiple model clients to call one memory service. Keep the application behind `GraphStore`, `DirectoryStore`, and related interfaces so the implementation remains replaceable if a specific blocker is documented and reviewed. This is a design selection, not a claim that Neo4j is fastest or that its performance has been proven for this workload.

**LadybugDB is the embedded alternative** if avoiding a separate server is more important than straightforward multi-process sharing. LadybugDB is a graph database, not the archived original Kùzu project. To serve multiple clients safely, the documented pattern is one API-server process holding one read-write database object, with clients calling that API.

**SQLite should remain available as a baseline or fallback, but it should not be called the best fit by default.** It can store graph-shaped records and recursive queries can walk graphs, but our system would need to implement and maintain much of the graph behavior through relational tables and SQL. SQLite is a good choice when a single-file, low-setup system is the dominant requirement; that is not the only requirement here.

This recommendation is conditional on checking that the team can run and inspect a local Neo4j Community instance (for example via the official Docker image or Desktop) in the prototype environment. That is a concrete implementation prerequisite, not evidence that Neo4j's retrieval accuracy or speed is already proven.

## 3. What the comparison says for our workload

| Requirement from our architecture | Neo4j Community | LadybugDB | SQLite | Apache AGE |
|---|---|---|---|---|
| Native nodes, semantic edges, and multi-hop patterns | Direct property-graph model and Cypher; strongest fit | Direct property graph and Cypher; strong fit | Possible through normalized edge tables and recursive CTEs; application must manage more graph details | Graph queries through openCypher integrated into PostgreSQL |
| Directory-first selection | Model directory cards and graph scopes as indexed graph records or relational/service metadata; enforce directory query before graph traversal | Same logical design can be modeled, subject to predefined table schema | Straightforward relational directory table; good fit | Relational directory table can coexist with graph data |
| Evolving types and predicates | Flexible labels, relationship types, and properties; still needs controlled application schema and migrations | Schema is predefined and strongly typed; better predictability, but type/predicate evolution needs planned DDL or a generic relation table | Flexible record payloads, but graph semantics become application conventions | Can combine SQL tables and graph labels, but requires care across two query styles |
| Version, source, and time history | Can store source-backed claim/event versions and UPDATES/EXTENDS links as normal graph structures | Same semantic model can be stored; schema-first tables need mapping choices | Can store fully, but joins and recursive traversal are the application's burden | Can store across relational and graph layers |
| Multiple LLM clients later | Server endpoint and official drivers fit a shared access service | Possible through one API-server process; embedded file must not be opened read-write by separate processes | Can serve through an application API, but writes serialize; WAL is local-machine-oriented | Server-based PostgreSQL service supports multiple clients |
| Low-friction local start | More setup than embedded stores; official Docker path available | Low setup: embedded, no database server required | Easiest: standard local file | Highest setup among the listed candidates: PostgreSQL plus AGE extension |
| Operational/maturity trade-off | Established ecosystem; Community is single-instance and lacks some Enterprise deployment features | Active successor project with a younger ecosystem; embedded concurrency constraints matter | Very mature and simple, but not graph-native | Apache project on PostgreSQL foundations; extension compatibility/deployment are extra variables |

## 4. Candidate-by-candidate findings

### 4.1 Neo4j Community Edition — leading candidate

**Why it fits:** Our retrieval is explicitly graph traversal, not merely metadata lookup. Neo4j's native graph data model and Cypher let us express and inspect directory-to-graph routing, entity anchoring, meaningful relationships, and bounded paths as graph operations. Its server and official application drivers give us a direct route to the shared memory API envisioned for different LLM clients. Community Edition includes ACID transactions, Cypher, and programming APIs and is documented for single-instance deployments.

**Trade-offs:** It introduces a running server and operational setup compared with SQLite or LadybugDB. Community Edition does not include all Enterprise features such as clustering and online backup. For this prototype we can remain single-instance; backups can be offline dumps, with restore drills documented. This is sufficient for a research prototype if we do not claim high availability or production-scale operations.

**Schema approach:** Do not make every arbitrary extracted predicate a new physical relationship type automatically. Use a stable graph model with controlled core labels/relationship types and store the exact semantic predicate, qualifiers, evidence references, time, and status on a versioned claim/edge representation where necessary. Validate identifiers and relation names in application code. This prevents LLM-generated vocabulary from causing uncontrolled schema growth while retaining meaningful relation values.

### 4.2 LadybugDB — embedded graph alternative

**Why it fits:** It provides a property graph and Cypher with on-disk persistence and no separate server. This is attractive for a local prototype and for reducing deployment work.

**Trade-offs:** Its documented graph schema uses predefined node and relationship tables with strongly typed properties. Our approved record family is known for the prototype, but meaningful relation and record vocabulary may evolve. The schema can support this if we choose a stable generic `MemoryObject`/`SemanticRelation` representation and store controlled type/predicate values as properties, though we should check whether that limits convenient traversal or validation. More importantly, the documented concurrency model permits one read-write database object per database path; separate processes must not independently open that same database with a writer. Multi-client access therefore needs one API server process.

**Project status:** The original Kùzu repository was archived. LadybugDB is an active successor/fork with current releases; it should be evaluated as LadybugDB itself, not selected by relying on old Kùzu articles or libraries.

### 4.3 SQLite — useful baseline/fallback, not default winner

**Why it fits:** It is lightweight, local, mature, and transaction-capable. SQLite recursive CTEs can walk a graph; JSON functions and FTS5 can support flexible record payloads and lexical lookup. It is also an excellent baseline to determine whether native graph storage adds practical value for our workload.

**Why it is not the best default fit:** Our architecture gives the graph a central role. With SQLite, semantic edges, traversal depth, cycle prevention, result limits, path handling, and many graph invariants become application/SQL responsibilities. WAL allows readers alongside a writer but still only one writer at a time, and WAL depends on same-machine shared memory rather than a network filesystem. Foreign-key enforcement must be enabled on every connection. These are manageable, but they make SQLite's simplicity less decisive once we need a shared service and graph-centric traversal.

### 4.4 PostgreSQL + Apache AGE — credible later alternative

**Why it fits:** AGE adds openCypher graph queries inside PostgreSQL and uses PostgreSQL transaction/storage machinery. It may be attractive if the project later needs one server for relational source metadata and graph data, or has PostgreSQL expertise/operations already.

**Why it is not the initial recommendation:** It requires a PostgreSQL deployment plus an extension. The prototype has no established PostgreSQL operational requirement, and the hybrid SQL/Cypher setup adds configuration and query-boundary complexity before it solves a demonstrated need.

### 4.5 FalkorDB — keep in candidate set, do not choose from current evidence

FalkorDB is a server-based graph database with an OpenCypher-oriented interface. The sources reviewed establish that it is a real candidate, but this pass did not sufficiently verify the exact persistence, transaction, backup, and failure-recovery behavior against our ingestion unit-of-work. Since those behaviors matter for source-linked graph updates, I do not recommend it yet. It can re-enter the shortlist after a focused review of the official operational documentation and adapter behavior.

## 5. Research evidence and its limits

1. **Official product documentation** establishes data models, query capabilities, transaction/edition behavior, concurrency limits, and deployment requirements. It does not establish which backend is fastest for our graph-memory workload.
2. **Yin, Liu, and Basin, “Testing Graph Databases with Synthesized Queries,” SIGMOD/PODS 2026** presents a testing method that compares graph query results with generated ground truth and reports 36 previously unknown bugs across four graph databases. This reinforces an important design choice for us: graph query correctness needs tests with known expected facts and paths, not only timing comparisons. It is not a benchmark proving one candidate is best for our workload. [Paper](https://people.inf.ethz.ch/basin/pubs/sigmod2026.pdf) · [ETH publication record](https://www.research-collection.ethz.ch/entities/publication/5c6033ea-d336-4494-b6cc-24fd481810a1)
3. **SQLite documentation** explicitly says recursive CTEs can walk graphs; its WAL documentation describes concurrent readers/writer behavior and the one-writer limit. This supports SQLite's feasibility but does not make it a native graph database. [Recursive CTEs](https://www.sqlite.org/lang_with.html) · [WAL](https://www.sqlite.org/wal.html)
4. **Neo4j documentation** describes Community Edition as supporting ACID transactions, Cypher, and programming APIs for single-instance use; some production features are Enterprise-only. The official Docker image provides a reproducible local-server route. [Editions](https://neo4j.com/docs/operations-manual/current/introduction/) · [Docker](https://neo4j.com/docs/operations-manual/current/docker/introduction/)
5. **LadybugDB documentation** describes a structured property graph with predefined schemas, embedded on-disk use, and its database-object concurrency restrictions. Its public release history shows active development through 2026. [Graph setup and schema](https://docs.ladybugdb.com/get-started/) · [Concurrency](https://docs.ladybugdb.com/concurrency/) · [Releases](https://github.com/LadybugDB/ladybug/releases)
6. **Apache AGE documentation** describes its PostgreSQL extension, openCypher query processing, and use of PostgreSQL's ACID transactions. [Overview](https://age.apache.org/overview/) · [FAQ](https://age.apache.org/faq/)

## 6. Proposed prototype persistence layout (backend-neutral)

This recommendation changes the backend candidate, not the data design. Preserve the earlier persistence proposal's boundaries:

- Keep immutable original inputs in a `SourceStore`; large files live in a content-addressed blob store, while the database stores source IDs, digests, metadata, scope, and durable references.
- Keep typed memory records versioned and linked to their source evidence. Prototype typed families remain Fact/Claim, Event, Preference, and GoalOrPlan; unsupported content remains preservable as SourceItem/GenericRecord.
- Store entities and meaningful semantic relations, including evidence and time/version links. Preserve `UPDATES` and `EXTENDS` history; do not overwrite prior source-backed claims.
- Keep the graph directory/catalog as the required first retrieval step. It narrows candidate graph(s) before the system looks for starting entities/nodes and traverses relevant relations.
- Bound every traversal by allowed relation policy, depth, node/edge count, scope, time, and token budget. Return a trace of which graph, path, records, and sources were selected.
- Make one ingestion commit atomic for the chosen database's records, entities, links, and directory metadata. Parser/LLM calls happen before the transaction; external blobs are written and hash-verified before metadata points to them. Derived vector indexes use a replayable outbox and remain replaceable.
- Keep `GraphStore`, `DirectoryStore`, `MemoryStore`, `SourceStore`, `VectorIndex`, and transaction-unit-of-work contracts independent of Cypher/SQL and a particular database driver.

## 7. Risk and mitigation plan

| Foreseeable risk | Mitigation before/during prototype | Detection/evaluation | Recovery or fallback | Remaining risk |
|---|---|---|---|---|
| Neo4j local service is unavailable or too difficult to run on the project machine | Confirm Docker/Desktop/local-service path before adapter work; pin an explicit version; document startup and data-volume setup | Clean-machine startup procedure and repeatable connection check | Use LadybugDB behind one API process, or SQLite adapter if graph deployment blocks the prototype | Team environment may differ from local workstation |
| Backend makes architecture code vendor-specific | Define backend-neutral repository contracts and stable IDs; keep Cypher inside adapter | Run the same behavioral conformance cases against adapter contract | Export canonical source/record/edge envelopes and migrate through another adapter | Query optimizations and constraints still need backend-specific code |
| LLM relation vocabulary expands without control | Keep a stable set of physical relation categories; store predicate meaning as validated data; LLM proposes, validator admits | Unknown predicate, ambiguous entity, and relation-direction fixtures | Save source as GenericRecord and queue for reprocessing; do not silently create a bad relation | Ontology design remains imperfect and must evolve |
| Ingestion writes only part of a source's graph | Atomic DB unit-of-work; deterministic IDs/idempotency; source-of-truth envelope | Fault-injection at commit boundaries; assert each typed record has provenance and directory update | Roll back and replay from immutable source | Blob writes are outside DB transaction and can create harmless orphans |
| Backup/restore assumptions fail in Neo4j Community | Use offline dump/restore process for the prototype; backup database and blob manifest together | Restore into a fresh directory and verify IDs, counts, links, source hashes | Rebuild derived indexes; replay from source envelopes if a graph export is corrupt | Backup requires stopping the instance; operational overhead |
| Graph query returns a wrong path or silently misses evidence | Store expected result/path for synthetic fixtures; validate traversal boundaries and predicate direction | Correctness tests separate from latency measurements; include cycles, hubs, conflicting versions, scopes, and high-degree entities | Report partial/ambiguous result and include source provenance; switch to exact-ID/source lookup if path query errors | Correct database query does not guarantee the extracted graph facts are true |
| Multi-client workload creates contention or leaks scope | Centralize through adapter/service; include scope filters in all repository methods; use least-privilege service credentials | Concurrent reads/writes and cross-scope adversarial cases | Queue/retry writes; deny result on scope uncertainty | Production security design still needs a dedicated phase |
| Database speed dominates and obscures memory-architecture results | Measure extraction, directory lookup, graph traversal, context construction, model inference, and grader separately | Report p50/p95 latency and per-stage overhead, not only total wall time | Use same backend/config per architecture comparison; optionally compare SQLite/Ladybug adapter as storage sensitivity analysis | Results depend on dataset, hardware, cache warmth, and query mix |
| Schema evolves during prototype | Version payload schemas and migrations; never mutate original source; record adapter version | Migration round-trip and old-record retrieval cases | Rebuild typed projection from original source and extractor version when needed | Re-extraction may change due model/version differences |
| Graph backend's own logic or query semantics are faulty | Pin backend version and use known-ground-truth query fixtures; do not infer correctness from agreement with another DB alone | Differential plus expected-answer tests; cite GQS as rationale for explicit oracle | Quarantine affected release/query; rerun fixture suite after upgrade | No test suite proves all query combinations correct |

## 8. Decision gates

Before approving a backend, answer these practical checks:

1. Can the team run Neo4j Community locally and inspect nodes/relationships without deployment friction?
2. Can we implement the graph directory-first query and a bounded multi-hop path with the required provenance/version fields without awkward schema workarounds?
3. Can a single ingestion transaction commit records, graph links, and directory changes while source payloads remain safely recoverable?
4. Can we export the canonical record and graph data independently of the native database format?
5. Do the correctness fixtures demonstrate the same expected results across path, history, temporal, scope, and ambiguous-entity cases?

If Neo4j fails the first practical gate, compare LadybugDB with its single API-server pattern. If the native graph option creates more setup cost than useful experimental fidelity, SQLite remains a defensible baseline. Do not select based on assumed speed; measure on the same workload after the semantics are correct.

## 9. Recommendation in one sentence

Use **Neo4j Community Edition as the first prototype candidate**, subject to confirming local runnability; retain **LadybugDB as the embedded alternative** and **SQLite as the simple baseline/fallback**; preserve a backend-neutral storage contract and decide any final/production store only from measured correctness, latency, total cost, and deployment needs.
