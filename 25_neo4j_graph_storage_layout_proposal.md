# P-04b Neo4j Graph Storage Layout

**Status:** User approved 2026-11-29; implementation checks remain. P-04a deployment is separately approved.  
**Decision scope:** Physical representation of the already accepted source-item, typed-record, semantic graph, evidence, history, and graph-directory design in Neo4j. This proposal does not change those semantics, settle P-05 schema governance, or settle P-06 entity matching.

## Recommendation

Use one Neo4j Community user database for the prototype. Store each approved topic/work-area graph as a **logical graph identified by `graph_id` and `scope_id`**, with a directory entry consulted before graph content is searched. Do not create a physical Neo4j database per conversation/topic.

Use stable node labels for the durable record families, meaningful relationship types for semantic projections, and stable application IDs. Keep the typed memory record authoritative; semantic edges are a traversal projection that points back to the record. Preserve source items and processing runs independently. Use explicit scalar properties for fields queried often, and canonical versioned JSON text for the remaining nested type payload. Store large/binary originals outside Neo4j and keep verified source references in Neo4j.

## Proposed physical model

### Nodes

- `MemoryGraph`: `graph_id`, `scope_id`, topic/work-area key, lifecycle, directory version.
- `GraphDirectoryEntry`: graph ID and scope, topic label/summary, key entity IDs/names/aliases, topic/relation labels, time coverage, lifecycle, update/version marker. This is the required first retrieval lookup.
- `SourceItem`: stable `source_id`, scope, declared media type, provenance, received time, digest, inline small text or durable `payload_ref`, parent/revision reference. Intake and processing status live on operational records, not on the source payload envelope.
- `IntakeReceipt`: operational request record with stable `intake_id`, scope, caller-bound request fingerprint, source ID, reserved processing-run ID, durable intake status, received time, and status-update time. It is not a semantic memory node and remains distinct from parser/extractor attempts.
- `ProcessingRun`: `run_id`, source ID, parser/extractor/model and version, prompt/config/schema version, start/end time, status, warnings, output IDs.
- `MemoryRecord`: `memory_id`, scope, graph ID, `record_type`, `schema_version`, interpretation kind, recorded time, valid-time fields, validation/lifecycle state, evidence/source references, canonical JSON payload.
- `Entity`: stable application entity ID, scope, canonical name, aliases, entity type, resolution state. Whether an entity node may be shared across logical graphs remains governed by P-06; the storage adapter must enforce graph/scope filters independently of node sharing.
- Typed event/role nodes or records where needed to preserve n-ary events and named roles. A transfer event remains one event instance with sender, recipient, amount and source evidence attached to that event.

### Relationships

- Structural/provenance: `HAS_DIRECTORY_ENTRY`, `CONTAINS_SOURCE`, `PRODUCED`, `SUPPORTED_BY`, `MENTIONS`, and event `HAS_ROLE`/named role relationships.
- History: `UPDATES` and `EXTENDS` connect the applicable versioned memory records. They do not overwrite or delete earlier records. The directed edge runs **from the prior record to the newer record**, creating an appendable chronological chain; a historical query can traverse the chain backward.
- Meaningful semantic projection: preserve actual predicates such as `USES_FRAMEWORK`, `WORKS_ON`, or `FRIEND_OF` between the relevant entity/value nodes. Each projected relationship carries or points to the authoritative `memory_id`, plus the graph/scope, temporal/version, and qualifier references needed to select the right claim. Multiple source-backed assertions remain separate records/relationship instances; do not merge their evidence or viewpoints into one untraceable edge.
- `DERIVES` is only created at query time under the accepted architecture, labeled as inference, and carries its supporting record IDs; it is not stored as a direct source fact.

For literal-valued claims, connect to a typed value node or a typed value record so units, currency, approximation and original wording are preserved. For uncertain identities, retain unresolved mentions rather than forcing a merge. No semantic edges are created from unsupported/GenericRecord inputs.

### Graph isolation and directory-first retrieval

Every directory entry, source item, record, and semantic projection carries a stable `scope_id`; graph-specific data also carries `graph_id`. Retrieval first filters the caller's authorized scopes, then selects candidate directory entries, then resolves starting entities and traverses only records/relationships in the selected graph IDs and scope. The service checks scope again after lexical/vector candidate generation. The database credential is held only by the memory service; Community Edition has no fine-grained roles, so model clients must not connect directly as database users. This physical design does not grant access by itself.

Do not use Neo4j internal element IDs as application IDs. Use stable IDs generated by the application and uniqueness constraints for them. Neo4j's Community constraints do not enforce every required property, so the storage adapter must validate the full record and run invariant checks.

## Payload and index placement

- Keep IDs, scope, graph, record type, status, timestamps, source references, relation endpoints, and version markers as indexed/queryable scalar properties.
- Keep complex nested `payload` as canonical JSON text with a recorded `schema_version`. Neo4j cannot store arbitrary nested map values as node/relationship properties. Round-trip validate JSON on write/read; promote a nested field to a separately queryable property/node only through a versioned migration.
- Keep images, audio, video, documents, archives, large text and repositories in the external immutable `SourceStore`/blob layer, referenced by stable source ID, object reference and digest.
- Do not choose vector/FTS configuration here; that is P-04f. P-04b only requires the directory fields and IDs to be indexable and every index result to retain scope/graph identity.

## Failure cases and mitigations

| Case | Prevention | Detection | Recovery / remaining limit |
|---|---|---|---|
| A storage representation loses claim qualifiers or source evidence | Keep versioned `MemoryRecord` authoritative; semantic edge points back to claim; source links and named roles are explicit | Round-trip tests for every approved type; verify each semantic projection resolves to a record and source locator | Rebuild projections from source-backed records; unsupported source stays GenericRecord |
| Same statement from different sources is collapsed and loses disagreement | One assertion/claim record per source-backed viewpoint/version; no destructive merge | Multi-source conflicting-claim fixture, count and evidence-link assertions | Rebuild from immutable source; entity/proposition identity still depends on P-06 |
| Query traverses into a different logical graph or scope | Scope and graph IDs on all relevant nodes/edges; apply filters before and during traversal; never rely on `graph_id` labels alone | Cross-graph/scope adversarial path fixture and invariant scan | Deny result, quarantine inconsistent records, repair from source; CE DB-level roles do not provide per-user isolation |
| Shared entity node becomes a bridge that leaks or pollutes paths | Bind every traversed semantic relationship to a graph/scope; entity sharing is controlled by P-06 | Same entity across scopes/graphs fixtures; inspect full path and returned records | Separate graph-local entity nodes if safe scoping cannot be demonstrated |
| Duplicate relationship projection after retry or reprocessing | Stable `memory_id` and projection key; idempotent create/merge in adapter; immutable record version | Find repeated projection keys/edges; compare to record count | Rebuild projection idempotently from memory records |
| LLM proposes arbitrary or unsafe relationship type | Relation type must be registry-approved; dynamic type must be parameterized/allow-listed; no string concatenation | Reject unregistered type and injection fixtures; query-plan checks | Preserve candidate/source and hold proposal for P-05 review |
| Nested JSON is malformed, too large, or out of sync with indexed properties | Validate canonical JSON and payload schema; keep only stable query fields duplicated as scalar properties; define payload-size cap | Schema validation and scalar-vs-payload consistency checks | Keep original source; quarantine invalid projection and regenerate from source; cap needs calibration |
| Schema change breaks old record readers | Immutable payload schema versions; preserve validators; migration scripts add/rebuild new representation without overwriting old | Load fixtures for every supported version and migration round-trip | Keep old payload/source usable; roll forward or rebuild projection |
| Directory card becomes stale relative to its graph | Update directory version in same Neo4j transaction as accepted graph mutation; store a monotonic graph update marker | Compare card marker/counts/key-entity set against underlying graph; directory routing gold cases | Recompute directory card from records/graph; fail safe to expand candidate search or clarify |
| Graph property changes are written outside the adapter | Restrict access to the memory service; validate all writes in adapter; provide reconciliation | Audit DB connections and scan schema/invariants | Repair/rebuild from source; malicious/admin direct writes cannot be prevented by application checks alone |

## Audit supplements: directory freshness and safe routing

These clarifications preserve the approved graph-directory-first design and make its failure behavior explicit:

1. Treat each directory card as a derived routing index, not as authoritative evidence. Keep its graph/scope identity and monotonic version marker tied to accepted graph mutations. The card summary and aliases must be traceable to current accepted records or clearly marked as stale/pending refresh.
2. At query time, verify the selected card version against the graph's current routing version. If the directory is known to be incomplete, stale, or unavailable, do not interpret an empty candidate set as “no memory”; use a bounded same-scope directory fallback/reconciliation path or report incomplete routing and abstain.
3. Apply authorized-scope filtering before every directory, lexical, vector, and graph traversal operation. Validate all identifiers and filter values against the approved schema/registry; pass data values as query parameters and never concatenate model- or user-provided values into Cypher structure.
4. If a directory or identity correction races with retrieval, validate the selected graph IDs and versions again before evidence is returned. On mismatch, reroute or restart the bounded retrieval; do not return a result from a stale route.

These are routing-integrity clarifications, not changes to P-02's accepted graph partition, directory fields, ranking signals, or provisional candidate cap. Neo4j driver and query construction must be checked against current supported APIs during implementation. A Graphiti security advisory is an implementation precedent for validating search filters; it is not evidence that this design is vulnerable.

## Research basis and limits

- **Approved logical graph projection** in [09_heterogeneous_memory_record_design.md](09_heterogeneous_memory_record_design.md): the semantic edge exposes the actual relation; the versioned claim record remains authoritative; provenance links supplement rather than replace semantic links; event roles and `UPDATES`/`EXTENDS` history remain explicit.
- **Neo4j property types and constraints:** maps cannot be stored as arbitrary graph properties; uniqueness is available but other constraints are edition-dependent. [Property values](https://neo4j.com/docs/cypher-manual/current/values-and-types/property-structural-constructed/) · [Constraints](https://neo4j.com/docs/cypher-manual/current/schema/constraints/create-constraints/)
- **Dynamic relationship types:** Cypher supports dynamic type expressions, but planner behavior varies with version; values still need a registry/allow-list and query-plan checks. [MERGE](https://neo4j.com/docs/cypher-manual/current/clauses/merge/)
- **Graph query correctness:** the GQS SIGMOD/PODS 2026 work supports testing expected paths/results against explicit ground truth; it does not validate this specific schema or prove Neo4j is best for the memory workload. [Paper](https://people.inf.ethz.ch/basin/pubs/sigmod2026.pdf)
- **Implementation precedent:** Graphiti has separate graph-driver operations for entities, episodes, edges and search. This shows a practical adapter boundary, not a schema that should be copied wholesale. [Graphiti Neo4j driver](https://github.com/getzep/graphiti/blob/main/graphiti_core/driver/neo4j_driver.py)

This proposal covers the physical storage risks currently predictable for P-04b. It does not settle identity matching (P-06), extraction semantics (P-05), retrieval traversal (P-07), or deletion/archive lifecycle (P-09).

## Decision record and implementation checks

P-04b's physical mapping is approved: preserve the common `MemoryRecord` authority, meaningful semantic-edge projections, separate source/evidence records, graph/scope IDs, and versioned JSON payload while keeping the accepted logical graph semantics unchanged. Remaining work is implementation verification: projection round-trips, scope-isolation paths, directory freshness/rerouting, and projection consistency. These checks do not reopen the approved mapping.
