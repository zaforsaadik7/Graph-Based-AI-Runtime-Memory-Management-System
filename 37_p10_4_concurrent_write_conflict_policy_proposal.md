# P-10.4 Proposal: Concurrent Memory Writes, Version Conflicts, and Safe Reprocessing

**Milestone:** Prototype readiness, P-10.4  
**Status:** User approved 2026-11-30; implementation and adversarial tests remain  
**Depends on:** Approved P-04d transactions/idempotency, P-06.4 write admission, P-09 archive/rollback/deletion, P-10.1 caller identity/effective scope, P-10.2 API contract, P-10.3 grant administration, and P-12 background consolidation.  
**This item covers:** what the system does when overlapping ingestion, updates, grant changes, deletion, rollback, or background work touch the same state.  
**Out of scope:** changing the semantic memory graph schema, choosing a production database, changing P-04d transaction boundaries, adding a new semantic conflict-resolution subsystem, or changing the approved `UPDATES`/`EXTENDS` meanings. A small concurrency-metadata representation is required; its storage is an implementation detail to document under P-04c without creating semantic memory nodes or edges.

## 1. Approval record

The user approved this rule: **let independent writes proceed in parallel, but allow a prepared write to commit only if the exact state it relied on is still current. If it is stale, stop and re-evaluate it; never let arrival order or transaction completion order decide what is true.** Implementation and adversarial concurrency tests remain required.

The policy has five outcomes:

1. **Commit** an unchanged, still-authorized write package atomically through P-04d.
2. **Return the earlier result** for a retry with the same idempotency key and same digest (P-04d behavior).
3. **Reprocess** a stale package against the new source, record, entity, policy, or authorization state.
4. **Hold or preserve separate claims** when fresh evidence still does not establish a single supported interpretation (P-06.4 behavior).
5. **Suppress** work invalidated by deletion, revocation, or a newer lifecycle fence (P-09/P-10 behavior).

## 2. Recommendation in brief

Use a **prepare-in-parallel, validate-under-keyed-lock, commit-atomically** protocol. Extract and reason outside the database transaction. At commit, lock the small set of versioned conflict/invariant guards that cover the write and its decision-relevant reads, in a deterministic order; re-read and validate their versions while the locks are held; then atomically write the memory changes and advance those guard versions. Disjoint domains can proceed concurrently. If the system cannot classify a write or prove the guard coverage, route it through a coarser entity/scope lock or hold it. Do not commit on the assumption that unclassified means independent.

Each prepared write package carries the expected versions of the state it read. At the final P-04d commit, the system atomically verifies that those versions, the writer's scope/auth epoch, the source revision, the worker fencing generation, and any P-09 deletion/suppression epoch are still current. If any check fails, the transaction commits nothing. The caller classifies the failure as stale, unauthorized, suppressed, semantic hold, or transient infrastructure failure and takes the matching path.

For two simultaneous updates to one memory, the first valid compare-and-set may commit. The other update must be re-evaluated against the new version. It must not blindly overwrite, and the first commit is not automatically the more truthful claim. A genuine contradiction remains source-backed and separate unless P-06.4 admission rules and evidence support a valid `UPDATES` or `EXTENDS` relationship.

### Chosen solution compared with alternatives

| Approach | Benefit | Why it is or is not our recommendation |
|---|---|---|
| One global writer queue | Easy to reason about; avoids most write/write races. | Correct but needlessly serializes unrelated scopes and entities. Keep only as an emergency safe mode if the guard system is unavailable. |
| One queue per scope | Simple, strong isolation within a scope. | Useful fallback for unclassifiable inputs or failed guard validation, but makes a busy scope a bottleneck. |
| Per-record compare-and-set only | Efficient for two updates to the exact same record. | Insufficient: two new claims or two different records may still conflict or violate a shared invariant. |
| Fine-grained optimistic concurrency / graph-specific OCC | High concurrency when conflicts are rare; checks read/write dependencies and aborts stale transactions. | Closest conceptual model. DDI/DD-OCC is research on graph operations, but it is not a drop-in Neo4j feature; we borrow the read/write dependency idea, not its implementation or guarantees. |
| Per-conflict-domain keyed guards with bounded coarse fallback | Prevents conflicting writes from using stale state while allowing unrelated writes to proceed. | Recommended for our current Neo4j-backed P-04d design; guard coverage and Neo4j lock sequence must be explicitly tested. |
| Always merge conflicts with an LLM or let “latest write win” | Convenient and may appear to resolve conflicts. | Rejected: transaction/arrival order does not prove fact truth, and LLM merging can discard provenance or invent precedence. LLMs may re-evaluate a stale package using original evidence under P-06.4. |
| Branch every conflict permanently | Preserves alternatives and avoids choosing a winner. | Use separate source-backed claims when evidence remains unresolved, but avoid turning every harmless stale retry into a permanent branch. |

### Concrete guard map for our memory record types

Use the following initial mapping as the prototype contract; use a broader lock when the extractor cannot safely identify the key:

| Write type | Minimum guard(s) | Conservative fallback |
|---|---|---|
| Fact/Claim | Scope + canonical subject + normalized predicate/attribute; include an existing claim/version head when updating it. | Scope + subject; if the subject is unresolved, scope guard and hold ambiguous entity resolution. |
| Multi-entity relation | Scope + canonical endpoint IDs + relation type; also lock endpoint lifecycle/identity guards. | Scope guard if endpoint or relation type is unknown. |
| Event | Stable source/event ID for retries plus scope + relevant subject(s) + event type for conflicting event assertions; valid-time overlap is checked during re-admission. | Scope + subject guard if event identity/time is unclear. |
| Preference, GoalOrPlan | Scope + owner/principal + normalized preference/goal key; include version/head when it changes. | Scope + owner guard. |
| GenericRecord or unsupported predicate | Stable record/source ID for idempotency; guard any identified entities/attributes. | Scope guard and `HOLD`/`SOURCE_ONLY` under P-06.4; never invent a conflict key. |
| Entity identity/alias correction | Scope + canonical entity ID and alias/identity key. | Scope guard and hold uncertain merge. |
| P-12 summary | Summary key plus every source record/version in its read set or a monotonic source-set watermark; scope/auth and deletion guards. | Discard and rebuild from a fresh source set. |
| Grant/revoke/delete/rollback | Existing P-10 auth epoch, P-09 lifecycle/deletion epoch, and target-scope/version guards. | Fail closed; do not bypass the corresponding P-09/P-10 operation. |

The guard is metadata, not a semantic graph edge or evidence record. The per-type mapping is a safe starting point, not a claim that all domain-specific invariants are already known. When a write rule spans several predicates/endpoints, include one shared invariant guard in every operation that reads or changes that invariant. If no reliable mapping exists, use a scope-level serialized path until that input type is specified.

## 3. Boundary with approved decisions

P-10.4 composes existing rules; it does not replace them:

- **P-04d** remains the transaction and retry contract: `preserve → prepare → validate → commit → expose/index`, one bounded atomic write, idempotency keys, stable IDs, uniqueness constraints, optimistic checks, fencing, and idempotent/version-aware outbox consumers.
- **P-06.4** still decides whether a candidate is promoted, linked as evidence, held, or kept source-only. P-10.4 detects that its input snapshot went stale; P-06.4 reconsiders semantic admission.
- **P-09** still governs archive, restore, rollback, deletion, and future suppression. A committed deletion/suppression fence defeats stale ingestion and background work.
- **P-10.1–10.3** still govern caller identity, scope authorization, grants, transfer, and revocation. A grant or auth-epoch change invalidates work prepared with old authority.
- **P-12** remains asynchronous and cannot promote stale summaries. It must check source versions and its fencing generation at commit.
- **Graph semantics remain unchanged:** `UPDATES` identifies a supported change to a previous state; `EXTENDS` adds compatible detail while both claims remain valid. Neither edge is chosen merely because one write committed later.

## 4. Concurrency contract

### 4.1 Versioned read set

Before extraction/validation, record a compact read set for every value that influenced the proposed write. Depending on the operation, it can include:

- `scope_id`, caller/client identity, effective grant/version, and authorization epoch;
- `source_item_id`, source digest/revision, and any trusted source sequence available;
- current memory-record ID and expected record version/head;
- entity IDs and identity-resolution versions used to create semantic links;
- relevant admission/schema/policy version;
- P-09 lifecycle/deletion/suppression epoch;
- P-04d processing-run lease and fencing generation;
- for a P-12 summary, the exact set or watermark of input record versions.

Only items actually read by the package need to be checked; this is not a global graph snapshot. The package must include enough detail to show which assumptions become invalid if one of those versions changes.

In addition to an individual record version, every fact/event write that could conflict with an existing or concurrent claim must identify a **logical conflict domain**: a scope plus stable subject/entity ID and predicate or typed attribute being asserted. For multi-entity relations, include the relevant canonical endpoints and relation type. A package must also identify any **invariant/read-dependency domain** it relies on, such as an expected unique-current-value rule or a relation endpoint that must remain active. Checking only the records eventually written can miss write skew: two transactions can update different records after reading overlapping state and jointly violate a rule.

The initial conservative rule is that writes to the same scope/subject/predicate domain share one monotonic guard version, even if their valid-time values differ. This may serialize a few independent time-separated updates, but it prevents two newly-created claims from bypassing conflict checks merely because neither updates the same old record. If correctness depends on multiple predicates or endpoints, the package must include the corresponding shared invariant guard(s), acquired in deterministic order. Unrelated subjects or predicates remain concurrent.

The guard is concurrency metadata, not a semantic graph node/edge and not a claim that facts in that domain contradict. Its identity must be unique per canonical guard key (using the P-04d uniqueness/`MERGE` approach); concurrent first-time guard creation must handle the uniqueness race idempotently. In the Neo4j transaction, acquire the required guard write locks in deterministic key order **before** reading the expected version and dependent state; then validate, increment the guard, and write the package atomically. Neo4j documents a temporary-property write/remove pattern to acquire a node write lock before reading dependent state. That pattern, or another officially supported and version-tested locking pattern, must be used; do not assume a version comparison made before lock acquisition is compare-and-set safe. Neo4j uses read-committed isolation by default, and whether a Cypher update locks before a property read depends on the expression. Stress-test the exact lock-and-reread sequence against the chosen Neo4j version. If the implementation cannot demonstrate atomic validation, route the affected domain through a serialized writer or hold it; do not claim OCC safety. If the domain changed since extraction, abort and re-run P-06.4 admission against the new state. Exact guard storage and handling of broad/unknown predicates depend on P-04c schema and must be finalized in the implementation specification; unsupported or unclassifiable cases use a conservative scope-level guard or are held, never silently treated as independent.

Do not garbage-collect an active guard just because it has not changed recently. Removing and recreating a guard while workers still hold its old identity could split one logical conflict domain across two lock objects. Retain guards for the life of their scope/entity key; if reclamation is later needed, require a fenced retirement epoch and proof that no in-flight package or worker can still refer to the old guard.

### 4.2 Commit-time compare-and-set

Inside the short P-04d Neo4j transaction:

1. Verify request idempotency and source receipt/digest.
2. Verify caller scope and current authorization epoch for the operation.
3. Acquire every required logical-conflict and invariant guard in deterministic key order, using a Neo4j-supported write-locking pattern.
4. After the locks are held, read and validate the current guard versions and the complete relevant read set, including entity endpoints and any conditions required by the write. Confirm the P-09 lifecycle fence and current scope/auth epoch in the transaction's defined authorization boundary.
5. Verify source/record versions, lease/fencing generation, and schema/admission-policy version where applicable.
6. Advance guard versions and apply stable-ID `MERGE`/versioned writes and history links, update affected directory metadata, and write outbox events in that same atomic transaction.
7. If any expected version or invariant check fails, abort the whole unit with a typed stale-state result; write no partial semantic update.

Do not hold a database transaction open while calling a parser, LLM, grader, embedding service, or external API. Re-read, re-extract, and re-run admission outside the transaction, then submit a new package.

Before preparing the package, also compare the candidate claims **within that one input unit** by conflict domain. If one source contains multiple incompatible claims, do not let extraction order, chunk order, or batch iteration decide which is current. Use source-supported temporal/correction evidence where present; otherwise preserve the separate claims or hold the unit under P-06.4. The transaction-level guards address races between operations; this preparation check addresses conflicts already present inside a single operation.

### 4.3 Conflict classes and responses

| Situation | Required behavior | Why |
|---|---|---|
| Same request key and same canonical digest | Return the original durable outcome; no extra records/edges/events. | Retry is not a second assertion. |
| Same request key but different digest or scope | Reject as idempotency conflict; require a new request key. | Prevents a reused key from changing its meaning. |
| Different requests add independent supported facts | Commit both as distinct source-backed records; link only when an approved semantic relation is supported. If they share a logical conflict domain, serialize the short commit through its guard, then re-admit the second against the first. | Avoids lost updates and content-hash over-deduplication while catching competing assertions that create separate records. |
| Two packages extend the same record from the same old version | One can commit; stale package is re-evaluated against the new head. It may then add its detail with `EXTENDS`, become separate evidence, or be held. | Compatible detail should not be lost, but stale assumptions must be checked. |
| Two packages update the same record from the same old version | One can commit its new version; the other must re-run P-06.4 against the new version and its evidence. If still a valid correction, create the supported next `UPDATES` version; if conflicting/uncertain, preserve separately or hold. | Commit order is not truth order. |
| Simultaneous claims disagree and have no supported temporal/causal ordering | Shared conflict-domain guard ensures the second package observes the first; preserve each supported source-backed claim separately if both remain admissible, and do not select a winner by timestamp, score, or completion order. | Keeps evidence and uncertainty intact without allowing an unseen concurrent claim to bypass admission. |
| Duplicate entity/alias proposal races a concurrent identity correction | Re-run entity resolution against the current entity version; link only when stable-ID/alias/evidence rules still support it; otherwise hold/separate. | Avoids corrupting relationships through stale entity matching. |
| Two writes touch different records but jointly violate a rule spanning multiple predicates/endpoints (write skew) | Include and lock shared invariant/read-dependency guards; validate the full relevant read set after locks are held; abort/reprocess one package or serialize that domain if the invariant cannot be represented safely. | These guards prevent separate writes from jointly violating a rule; correctness depends on identifying all relevant invariants. |
| Relationship insertion races with endpoint deletion or entity merge | Include endpoint identity/lifecycle versions and relation-domain guard; verify the endpoint remains active and in the authorized scope at commit; reject stale edge package and re-run identity/admission or hold it. | This prevents dangling, mis-scoped, or wrongly linked edges; multi-entity guard coverage must be complete. |
| One input unit itself contains competing claims for the same domain | Group candidate claims by conflict key before commit; use source-supported time/correction order or preserve/hold them. | Extraction order or chunk order must not select the winner. | Source evidence may not disambiguate its own statements. |
| Guard metadata is deleted/recreated while old work is in flight | Keep active guards stable; retire only after a fenced quiescence check; reject packages carrying an obsolete guard generation. | Avoids splitting a logical conflict domain across live lock objects; retaining small guard metadata adds storage over time. |
| Scope grant/revoke/transfer changes while a request is processing | Recheck current scope and authorization epoch at commit and again before model/provider handoff. Stale authority means no commit or exposure. | Prevents a request that began under old authority from completing under new policy. |
| Delete/suppress races with ingestion or P-12 | P-09 deletion/suppression epoch wins; stale jobs are cancelled or kept source-only according to P-09, and cannot recreate deleted records. | Prevents resurrection by delayed work. |
| Rollback races with a later independent change | Use P-09 targeted compensation with expected-version checks. If newer work exists, do not restore a broad snapshot over it; recalculate or reject. | Preserves unrelated subsequent work. |
| Outbox/index events arrive out of order | Consumer applies only a version newer than its current version; duplicate event IDs are no-ops. | Keeps derived views from moving backward. |
| Transient lock/deadlock/connection error | Retry boundedly with the same stable IDs and idempotency key; use deterministic write ordering. Exhaustion becomes visible retryable failure. | Infrastructure retry is separate from semantic conflict. |

### 4.4 Time and history

- Preserve `recorded_at` (when the system learned/committed the claim) separately from `valid_time` (when the claim applies, if supported by evidence).
- Use a source-provided revision/sequence only when its semantics and authority are known. Do not infer that newer arrival, worker completion, or commit time means newer truth.
- If two valid-time intervals overlap with incompatible claims and the sources do not justify precedence, keep both claims with their provenance and uncertainty state. Query-time answer generation/TERRA may present the distinction or abstain; P-10.4 does not add an automatic winner-selection engine.
- When a user explicitly corrects their own previous statement, the source may support `UPDATES`; the write package still must prove that it targets the expected prior record version. A correction to an already-changed record must be re-evaluated rather than silently attached to an obsolete head.

## 5. Cross-component race handling

### Identity and scope isolation

Use immutable request-scoped identity, scope, and database/session context. Do not mutate a shared client/driver's active graph or tenant in a concurrent task. Every outbox event, worker lease, processing unit, cache dependency, and write package carries an explicit scope. A mismatch fails closed.

### Entity identity and directories

Stable IDs and uniqueness constraints prevent duplicate canonical IDs, but they do not prove that two names refer to the same real entity. If the entity version or alias set changed after extraction, re-run P-06 identity resolution. Update graph-directory cards in the same transaction when they are canonical graph metadata; external derived views consume versioned outbox events.

### Background work and summaries

A P-12 job records the source versions/watermark it summarized. At commit it verifies that the source set remains current, the worker still owns its fencing generation, the scope is authorized, and no delete/suppression fence superseded it. If stale, discard and reschedule; do not attempt a costly merge inside a transaction.

### Grants, rollback, deletion, and handoff

Grant revocation/ownership changes follow P-10.3's version preconditions and auth epochs. Because the grant ledger and memory graph may not share one ACID transaction, use a **per-scope authorization fence** stored in the same transactional boundary as memory commits. All writers, readers that expose evidence, and grant transitions coordinate through this fence. It has a monotonic `auth_epoch` and a state: `ACTIVE`, `CHANGE_PENDING`, or `RECONCILING`. Memory operations are permitted only while it is `ACTIVE` and their grant/policy epoch matches.

#### Exact grant-change protocol when the grant ledger and memory database are separate

Use a durable `change_id`, expected grant-ledger version, target scope(s), actor, and target epoch so every step is retryable and auditable:

1. **Start and fence:** authenticate and authorize the administrator; in a short transaction, acquire the scope fence lock, check its expected version, and set the affected scope(s) to `CHANGE_PENDING`. For a transfer affecting two scopes, acquire both fences in sorted scope-ID order and set both pending in the same transaction. Pending denies new reads, writes, summaries, and exposure permits for the affected scope(s).
2. **Drain prior exposures:** stop issuing new handoff permits and wait for any already-issued permit to reach `COMPLETED` (the receiving model/provider has accepted the evidence) or `CANCELLED` (the payload was discarded). If the handoff outcome is uncertain after a timeout or crash, keep the scope pending until reconciled; do not acknowledge successful revocation while an old permit may still deliver data.
3. **Change the grant ledger:** apply the grant/revoke/transfer with P-10.3's version precondition and idempotent `change_id`. Keep a grant addition or transfer recipient inactive until this step is confirmed. Persist the outcome in the P-10.3 audit/outbox path.
4. **Activate the new epoch:** in one short memory-database transaction, verify the matching ledger change and change ID, advance the scope fence to the target epoch, and set it to `ACTIVE`. For multi-scope transfer, activate all affected fences atomically. New operations must obtain authorization against this epoch.
5. **Acknowledge and clean up:** only now report the grant change effective. P-11/P-12 cleanup can continue asynchronously because stale caches/summaries must fail the epoch check. If any step fails, leave the affected scope(s) pending/blocked and let the reconciler resume or compensate using the durable change ID; never guess which store's state won.

If the grant ledger and memory writes share one ACID transaction boundary, implement the grant change and fence epoch update in that single transaction instead of the multi-step protocol. In either deployment, the fence lock is the **linearization point**: an in-flight memory commit either acquires it first and completes before the transition begins, or sees `CHANGE_PENDING`/the newer epoch and aborts. Grant/transfer and memory-write operations must use the same lock order to avoid deadlocks.

#### Evidence handoff protocol

Before sending retrieved evidence to the answer model, TERRA grader, embedding/reranking service, or another recipient, the system must obtain a durable, one-use **exposure permit** under the same active scope fence. The permit records the scope, auth epoch, recipient, request ID, and `IN_FLIGHT` state. A grant transition sets the fence to `CHANGE_PENDING`, which prevents new permits, then waits for old permits to complete or be cancelled before acknowledging revocation. If the receiving provider accepted the evidence before the transition, that is a completed exposure and cannot be recalled; if delivery cannot be established, the scope remains pending until reconciled. The permit is metadata only and stores no source text.

This gives memory writes, grant changes, and evidence handoffs one explicit order. It is a local per-scope fencing protocol, not Zanzibar's global causal consistency system. Deletion uses P-09's lifecycle/deletion fence as well as the authorization fence; deletion/suppression remains authoritative and wins over delayed ingestion or summary work.

## 6. Failure scenarios and mitigation

| Failure | Prevention/detection | Safe response | Remaining risk |
|---|---|---|---|
| Lost update or unseen competing claim in one logical domain | Compare record and logical-conflict guard versions at atomic commit. | Reject stale package and reprocess/re-admit. | Repeated writes to one subject/predicate may add contention. |
| Two valid additions are accidentally collapsed or competing claims bypass one another | No global content-hash dedupe; distinct request/source IDs; shared conflict-domain guard; P-06.4 semantic decision. | Keep separate source-backed candidates until linked with evidence. | Conflict-key derivation may be incomplete for unsupported or ambiguous predicates. |
| Concurrent corrections produce a false `UPDATES` chain | Require expected prior version, evidence, and P-06.4 re-admission after conflict. | Keep competing claims separate/held if ordering is unsupported. | The source itself may be wrong or ambiguous. |
| Concurrent entity merge creates false links | Stable IDs, uniqueness, entity version checks, re-resolution, uncertain-match hold. | Abort/reprocess; no automatic merge on stale aliases. | Extraction/entity resolution errors remain possible even without races. |
| Cross-scope write due shared mutable worker/client state | Immutable request-scoped scope context; scope-bound queries/events; isolation regression tests. | Abort and quarantine suspicious result; audit and investigate. | A severe implementation bug could still leak data before detection. |
| Old worker commits after lease expiry or reassignment | Monotonic fencing generation validated in commit transaction. | Reject stale generation; discard output. | External API calls already made by stale worker may incur cost. |
| Delete/forget is undone by delayed ingestion/summary | P-09 deletion/suppression epoch checked by every worker and commit. | Suppress stale write; retain only what P-09 permits. | Missing/incorrect propagation of a deletion fence is a critical implementation risk. |
| Revoked access still affects a write or answer | Check current auth epoch at commit and model/provider handoff. | Deny and discard stale evidence/package. | Data delivered before revocation cannot be recalled. |
| Grant store and memory database disagree during a revoke/transfer | Durable change ID, `CHANGE_PENDING` scope fence, versioned ledger update, matching-epoch activation, and drain of old exposure permits. | Keep scope blocked until reconciliation; do not accept writes or handoffs on stale epochs. | Control-plane outage may delay successful grant changes or reduce availability. |
| Outbox retries overwrite newer index state | Event IDs and monotonic record/index versions; idempotent consumer. | Ignore older event and reconcile. | External index may be temporarily stale/unavailable. |
| High contention creates lock waits/deadlocks | Short transactions, deterministic lock/write order, bounded retries and hot-key metrics. | Retry transient errors; serialize only measured hot keys if needed. | High contention can lower throughput. |
| Reprocessing loops forever after repeated stale plans | Bound rebase attempts; surface `STALE_RETRY_EXHAUSTED`; preserve source and diagnostics. | Hold for explicit/manual reprocessing rather than silently dropping. | Some facts may be delayed until contention falls. |
| Snapshot/backup restore replays obsolete work | P-04e replay; preserve monotonic deletion/auth/version fences and idempotent IDs. | Keep affected scope unavailable until reconciliation if ordering cannot be proven. | Corrupt/missing change journal may require manual recovery. |

## 7. Evaluation and acceptance plan

Before enabling multi-worker writes, add deterministic concurrency cases to the integrated P-15 evaluation:

1. Same request key/same digest submitted concurrently; exactly one materialized result and identical safe outcome for retries.
2. Same request key/different digest or scope; no second write and explicit conflict.
3. Distinct concurrent facts for one entity and same predicate; conflict-domain version forces re-admission, both survive only if supported, with correct source links and no silent overwrite.
4. Two `EXTENDS` packages prepared from one version; no lost detail and no invalid history edge.
5. Two `UPDATES` packages prepared from one version; stale package is reprocessed, with no last-write-wins truth decision.
6. Incompatible claims with equal/overlapping valid times and no trusted ordering; both evidence records remain distinguishable.
7. Duplicate entity/alias creation racing with an identity correction; no wrong entity link.
8. Two updates write different records but violate a shared multi-predicate or endpoint invariant if both commit; one must fail validation.
9. Relationship insertion races with endpoint deletion or entity merge; no dangling or mis-scoped edge is committed.
10. One input unit contains two competing assertions with different chunk/extraction orders; both runs preserve the same supported result or hold, with no order-dependent winner.
11. Guard retirement/recreation racing with old prepared packages; no two live guard identities protect the same logical key.
12. Concurrent writes in separate scopes using the same worker/client process; no cross-scope graph writes or reads.
13. Lease expiry/reassignment while an LLM call is pending; stale worker cannot commit.
14. P-09 delete/suppression racing with ingestion, retry, outbox delivery, and P-12 summary; no resurrection.
15. P-10 grant revoke/transfer races with ingestion and final model handoff; old epoch cannot write, and revocation waits for existing exposure permits to complete/cancel.
16. Grant service and Neo4j fence update are delayed, duplicated, or fail after each protocol step; no change is reported complete early, steps are idempotently reconciled, and uncertain scopes remain blocked.
17. P-09 rollback racing with a later independent update; compensation does not erase the later update.
18. Outbox/index events deliberately reordered and duplicated; canonical and derived versions never move backward.
19. Deadlock/transient retry with stable IDs; no duplicate claims, edges, directory entries, or outbox effects.
20. Repeated stale conflicts; bounded retries terminate visibly and preserve the original source for recovery.

Measure lost-update count, duplicate materialization count, false entity-link count, stale-package rejection/reprocess rate, deletion/access resurrection count, cross-scope contamination count, outbox regression count, conflict latency, retry/deadlock rate, throughput, and p95/p99 commit/reprocessing time. Deterministic safety targets for lost updates, forbidden resurrection, and cross-scope writes are zero in the test corpus. These tests provide evidence for the tested conditions; they cannot prove absence of every race.

## 8. Research basis and what we take from it

- **Neo4j concurrent data access and transactions:** Neo4j documents locks, lost-update risks when read/modify/write is not protected, contention/deadlock risks for shared nodes, and the benefit of consistent lock order. We use this to keep writes short, version-checked, and deterministic; this is not a claim that Neo4j provides application-level semantic conflict resolution. [Concurrent data access](https://neo4j.com/docs/operations-manual/current/database-internals/concurrent-data-access/) · [Transaction management](https://neo4j.com/docs/operations-manual/current/database-internals/transaction-management/)
- **Fu and Cao, “Shifting Transaction Isolation on Graphs: From Systems to Data” (PVLDB 2025):** proposes data-dependent isolation and DD-OCC for graph transactions, showing why graph operations can need different isolation and why write-skew/structural invariants matter. We adopt the design lesson to identify conflict/invariant domains; we do not claim to implement DD-OCC or its formal guarantees. [PVLDB paper](https://doi.org/10.14778/3749646.3749654) · [University of Edinburgh record](https://www.research.ed.ac.uk/en/publications/shifting-transaction-isolation-on-graphs-from-systems-to-data/) · [Artifact repository](https://git.ecdf.ed.ac.uk/dbg/ddi)
- **Zhou et al., “GTX: A Write-Optimized Latch-free Graph Data System with Transactional Support” (PACMMOD 2025):** studies transactional concurrency and hot-vertex contention in a specialized in-memory graph system. Its storage-engine changes are not applicable to our selected Neo4j Community backend, but the paper supports measuring hot-key contention rather than assuming keyed locking is free. [ACM paper](https://doi.org/10.1145/3725305) · [GitHub repository](https://github.com/purduedb/GTX)
- **EMERGE: A Benchmark for Updating Knowledge Graphs with Emerging Textual Knowledge:** studies mapping evolving unstructured text into graph updates rather than extracting each text independently of graph state. It supports re-evaluating a candidate against the current graph state; it is a benchmark/research contribution, not a transaction-concurrency protocol. [Paper](https://arxiv.org/abs/2507.03617) · [Code/data pipeline](https://github.com/klimzaporojets/emerge)
- **Graphiti concurrent ingestion implementation:** its optional mode runs extraction/resolution concurrently but commits episodes in order and checks for unseen intervening commits/collisions. We use the lesson that parallel preparation and ordered/version-aware commit can be separated. Its serial mode remains default because context can depend on earlier episodes; we do not adopt Graphiti's algorithm wholesale. [Implementation](https://github.com/getzep/graphiti/blob/main/graphiti_core/graphiti.py) · [Release history](https://github.com/getzep/graphiti/releases)
- **Graphiti issue #1676:** reports shared mutable driver state causing concurrent multi-group work to route data to the wrong graph; the issue was closed with a request-scoped driver fix. We use it as a concrete reason to keep scope/tenant context immutable per operation and test isolation under concurrency. [Issue and resolution](https://github.com/getzep/graphiti/issues/1676)
- **Graphiti issue #1931:** reports order instability in previous-episode and candidate lists that can change LLM extraction/deduplication prompts across runs. We use it to require deterministic ordering of reprocessing inputs, guard keys, and evidence supplied to the LLM; deterministic ordering improves reproducibility but does not itself guarantee semantic correctness. [Issue](https://github.com/getzep/graphiti/issues/1931)
- **Zanzibar: Google's Consistent, Global Authorization System (USENIX ATC 2019):** uses causal ordering tokens between ACL changes and content operations to avoid stale permission decisions. We use the transferable design lesson—permission versions need a defined ordering point with content commits—without claiming Zanzibar-level consistency or adopting Zookies/Spanner. [USENIX paper](https://www.usenix.org/system/files/atc19-pang.pdf)
- **Approved P-04d/P-06.4/P-09/P-10.1–10.3/P-12:** these are the controlling project decisions. External projects inform implementation patterns; they do not override those decisions.

## 9. Approved conflict policy and remaining implementation choices

The approved semantic contract fixes the safety behavior below; implementation-calibrated values remain for P-15/P-04g:

| Decision area | Approved P-10.4 contract | Remaining implementation/calibration |
|---|---|---|
| Global serialization vs parallelism | Prepare optimistically; use keyed guard locks and commit-time version validation; allow disjoint domains to proceed concurrently. | Architecture rule accepted; no global lock. |
| Stale package behavior | Abort atomic commit; re-run identity/admission against current state, with bounded attempts. | Accepted; retry count/backoff values measured later. |
| Contradictory claims | Preserve separate evidence unless a source-backed temporal/correction relation is justified. | Accepted; no commit-order winner. |
| Hot-key contention | Begin without a per-key queue; add targeted serialization only if measurements show repeated contention. | Conditional optimization, not part of initial design. |
| Exact version fields and transaction query implementation | Carry stable expected-version/fencing values in prepared package and validate atomically. Exact property names depend on P-04c schema/migrations. | Contract accepted; schema details recorded in implementation spec. |
| Invariant guard coverage | List the invariants per write type; lock/check shared guards for every read dependency and graph endpoint that can change the decision. | Semantic requirement accepted; exact guard map and Neo4j locking sequence must be documented and stress-tested before implementation is considered prototype-ready. |
| Cross-store authorization ordering | Use a per-scope `ACTIVE/CHANGE_PENDING/RECONCILING` fence, durable change IDs, pending-state barrier, ledger update, epoch activation, and exposure-permit drain; use a single transaction if grants share the memory store. | Required safety semantics accepted; P-10.3 implementation must select the same-store or cross-store path and validate it under failure injection. |
| Retry/latency/queue limits | Set bounded limits using observed contention and P-15 measurements. | Open numeric tuning values, not open safety semantics. |

**Approved decision:** P-10.4 adopts the compare-and-set, re-evaluate-on-stale, evidence-preserving conflict policy. This completes the P-10 design decisions for API, identity/scope access, grant administration, and concurrent updates; implementation and integrated tests remain.

## 10. Implementation and validation plan

Implement and evaluate in this order so a failure is caught before parallel ingestion is enabled:

1. **Freeze the conflict map.** For every typed record and relationship, document canonical guard-key derivation, read dependencies, invariants, and broad/unknown fallback. Include entity-merge, endpoint deletion, temporal update, grant change, rollback, and summary cases. A type with no safe mapping stays on the scope-serialized or hold path.
2. **Implement guard identity and storage.** Define a stable canonical key encoding and uniqueness constraint. Guard records/metadata contain only the guard key, monotonically increasing revision, and minimal lifecycle fields; they carry no claim content. Guard creation uses stable IDs and idempotent `MERGE`; uniqueness races are handled as retryable conflicts.
3. **Prove locking in Neo4j.** In an isolated prototype, implement lock-before-read using the Neo4j-supported locking pattern for the selected Neo4j version. Multi-key locks are acquired in sorted guard-key order. Confirm with stress tests that the second transaction sees the revision committed by the first and cannot pass validation with an older expected revision. If this proof fails, use a per-guard serialized writer rather than weakening checks.
4. **Add atomic write-package validation.** Extend the P-04d commit package to include read-set/guard revisions, source digest/revision, scope/auth epoch, lifecycle/deletion epoch, and worker fencing generation. Within one short transaction: lock guards → re-read and validate all relevant state → advance guards → commit semantic writes, directory updates, processing result, and outbox. Any failed condition rolls back the whole materialization unit.
5. **Add stale-package reprocessing.** Return a typed conflict with the stale keys and current revisions, without exposing protected content. Re-run only affected entity resolution, source alignment, and P-06.4 admission using the preserved source. Do not merely patch the old Cypher package. Start with at most two automatic stale re-evaluations per processing attempt; after repeated conflict, retain the source and mark the unit `HOLD`/retryable for later processing. Revisit this bound using measured contention and LLM cost.
6. **Route every writer through the same path.** Chat ingestion, API/MCP ingestion, maintenance, rollback compensation, deletion, grant administration, index/outbox consumers, and P-12 jobs must all honor their relevant guards/epochs. No direct graph mutation path may bypass the coordinator.
7. **Coordinate grant transitions with memory fences.** Implement the exact same-store atomic path or the cross-store pending → drain permits → update ledger → activate epoch protocol. Use durable change IDs and idempotent reconciliation; verify behavior when either store, provider handoff, or network is unavailable.
8. **Run the adversarial P-15 matrix.** Include all 20 cases in Section 7 plus guard-creation races, multi-key opposite-order requests, unsupported-predicate fallback, invariant/write-skew cases, and replay after a crash between commit and response. Test across separate processes, not just threads in one application instance.
9. **Compare safe alternatives.** Evaluate three configurations on the same generated and representative workload: (a) one writer queue per scope, (b) proposed keyed guards with coarse fallback, and (c) record-only optimistic checking as a deliberately weaker negative-control baseline. The third is for quantifying missed anomalies and must never be used as the production candidate. Report correctness first, then throughput, abort/re-evaluation rate, p95/p99 latency, lock wait, and LLM reprocessing cost.

Do not enable the parallel path until the correctness suite shows zero lost updates, cross-scope writes, guard-validation bypasses, forbidden resurrection, and invariant violations in the tested cases. If the guard path is unavailable or validation status is ambiguous, the safe fallback is hold or scope-level serialization, not unconditional commit.
