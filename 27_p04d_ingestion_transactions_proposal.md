# P-04d Proposal: Atomic Memory Ingestion, Safe Retries, and Index Updates

**Milestone:** Prototype readiness, P-04d  
**Status:** User approved 2026-11-29; implementation checks remain.  
**Scope:** Define durable intake tracking, the database write boundary for one approved memory-ingestion unit, safe retries, and post-commit handling for indexes/adapters.  
**Preserved decisions:** Neo4j Community Edition; P-04b graph layout and directory-first design; P-04c independent record-schema/database-migration versioning; source preservation; typed Fact/Claim, Event, Preference, GoalOrPlan, and GenericRecord scope; `UPDATES`/`EXTENDS`; LLM-assisted extraction/validation outside database writes; TERRA/grader remain above storage.

## 1. Decision in brief

Adopt a **preserve → prepare → validate → commit → expose/index** pipeline:

1. Preserve the source and register a durable operational `IntakeReceipt` in `RECEIVED` state, atomically with its `SourceItem` metadata, before expensive processing. The receipt reserves a stable `processing_run_id`; the separate parser/extractor `ProcessingRun` is created when processing actually starts.
2. Prepare stable IDs, extracted candidate records, evidence references, optional embeddings, and deterministic payload digests outside Neo4j transactions.
3. Validate and accept or reject the proposed records through the already planned processing/grading rules. Uncertain semantic decisions remain pending rather than being forced into a graph write.
4. Commit one bounded materialization unit in **one short Neo4j managed write transaction**: accepted typed records, entities and approved semantic relationships, `UPDATES`/`EXTENDS` links, directory routing updates, processing outcome, and durable outbox/reconciliation event(s). Recheck and link the existing source receipt by ID/digest.
5. Neo4j's native full-text/vector indexes are maintained by Neo4j from committed graph properties. The outbox is for post-commit work outside those native indexes (such as a future external index adapter, deferred embedding generation, or visibility/reconciliation checks). The database remains authoritative; outbox delivery is at least once, and workers must be idempotent.

Use the Neo4j Python driver's managed transaction callback for the ordinary path. Neo4j may retry a callback after transient errors, so callback inputs and IDs must be prepared in advance, Cypher writes must be idempotent, and the callback must contain no external calls or other side effects. If a caller times out or loses its connection after commit, it retries with the same idempotency key and reads the recorded outcome rather than creating another memory.

For a normal chat message or small source, first commit the intake receipt, then commit accepted materialization atomically: all semantic graph changes, directory updates, processing completion, and outbox/reconciliation records commit together, or none do. This preserves a durable retryable source if a parser, LLM, grader, or application step fails. For a source too large for one bounded transaction, divide it into stable child ingestion units, each atomic and idempotent; a parent `ProcessingRun` remains `IN_PROGRESS` until all children and integrity checks finish. Retrieval must not treat an incomplete run as fully ingested by default.

The outbox is a small Neo4j-backed polling worker for the prototype. Do not add Kafka, Debezium CDC, or another broker unless measured throughput/availability needs justify it. This follows the transactional outbox pattern: persist business state and the notification in the same database transaction, then publish/process asynchronously. [Debezium outbox pattern](https://debezium.io/documentation/reference/stable/transformations/outbox-event-router.html)

## 2. Why this boundary matters

An ingestion may update several related objects: a `SourceItem`, operational `IntakeReceipt`, one or more actual `ProcessingRun` attempts, `MemoryRecord`s, entity nodes, meaningful predicate edges, evidence/history links, a graph-directory card, and an index task. If the process stops after writing only some of them, the memory may be incomplete or impossible to route correctly.

Neo4j transactions make a group of database operations all-or-nothing. The Python driver's managed write callback can automatically retry certain transient failures, and the driver explicitly requires transaction functions to be idempotent. External calls cannot be rolled back with the database transaction. [Neo4j Python transaction guide](https://neo4j.com/docs/python-manual/current/transactions/) [Neo4j transaction guarantees](https://neo4j.com/docs/operations-manual/current/database-internals/)

The core problem solved by the outbox is a **dual write**: if the graph write succeeds but the app crashes before notifying an external index worker, the graph and that external index diverge. Writing the outbox item inside the graph transaction ensures either both graph state and notification exist, or neither does. Neo4j's native full-text/vector indexes are maintained from graph properties by the DBMS; they do not need application code to manually write the index. A worker can check their visibility/freshness. An outbox does not promise exactly-once delivery; consumers still need stable IDs and idempotent upserts.

## 3. Proposed full ingestion flow

### Stage A — receive, preserve, and register

1. Authenticate the caller and establish the authorized `scope_id` before any memory search or write.
2. Require a client-supplied idempotency key, or have a trusted API gateway persist and return its generated key before acknowledging receipt. Allocate `ingest_request_id`, `source_item_id`, `processing_run_id`, and stable child-unit IDs before any retryable transaction. The client must retain the request key across retries; a server-generated ID that the client never received cannot deduplicate a retry after a lost response.
3. Preserve the original input as an immutable `SourceItem`. For large/non-text content, write it to the external source/blob store under a content-addressed or otherwise immutable key, verify size and digest, then retain the reference. This write is outside Neo4j and cannot participate in Neo4j's ACID transaction.
4. In a short **intake transaction**, check the caller-bound request key, scope, and request fingerprint (source digest, media type, provenance, and relevant metadata). For an existing matching key, return its current durable intake state without scheduling duplicate work; for a different request or scope, reject the request. Otherwise create the `SourceItem` metadata and `IntakeReceipt` in `RECEIVED` state with source reference/digest, scope, and stable IDs. Reserve the processing-run ID in the receipt, but create the separate `ProcessingRun` only when a processor claims the work. If this commit fails, retry idempotently. If later processing fails, the durable receipt and source remain available for retry and status reporting.
5. Record request metadata and the received time once, outside the retry callback; pass stable timestamps and digests into any retry.

### Stage B — interpret and prepare outside Neo4j

1. A recoverable processor claims a `RECEIVED` or due `RETRYABLE` intake receipt with a renewable lease and increasing fencing generation, then moves the receipt to `PROCESSING` and creates the actual `ProcessingRun` attempt using its reserved ID. A lease sweeper finds receipts left pending after a worker/process crash. If a worker loses its lease while an LLM call is in flight, it must discard its prepared result; the final transaction checks the current fencing generation so a stale worker cannot commit.
2. Route the input to the parser/extractor selected for its input type under P-05/P-06. Perform LLM calls, entity resolution, evidence alignment, validation, grader checks, and any embedding generation outside the database transaction.
3. Produce a deterministic, validated write package containing source IDs, the expected source digest, typed record payloads and their P-04c schema versions, accepted entity/relationship proposals, provenance/evidence links, applicable history links, directory-card facts, and required index operations.
4. Reject or quarantine invalid/unresolved proposals according to the already approved policy. Do not let raw LLM output directly execute Cypher or create arbitrary labels/relationship types. If extraction produces no acceptable facts, record a terminal `COMPLETE_EMPTY` result with the source preserved; do not retry it indefinitely as though it were a transient fault.

### Stage C — atomic Neo4j commit

1. Open one short managed write transaction for the bounded unit. The transaction should:
   - look up the `ingest_request_id` and enforce its idempotency rules;
   - confirm the intake receipt exists and its scope/source digest match the prepared output;
   - `MERGE` accepted records/entities and evidence/history links using stable application IDs;
   - create approved meaningful semantic projections and directory entry changes;
   - write an outbox/reconciliation event for required post-commit work, keyed by stable event ID and record version; do not create manual index-write jobs for native Neo4j indexes maintained by the DBMS;
   - verify the current lease/fencing generation and expected processing state so a stale worker cannot commit;
   - mark the ingestion unit committed and the parent processing run complete only after expected units and integrity checks reconcile, then return its durable result.
2. Do not call an LLM, parser, blob store, vector index, web service, grader, email service, or filesystem inside this callback. Do not generate random IDs, increment counters, or read wall-clock time inside retryable logic if that would change the result on retry.
3. If any database statement fails, let the transaction roll back and propagate a classified failure. Retry only transient errors under a bounded retry policy. Validation/constraint errors, schema mismatches, invalid source references, and scope violations are not blindly retried.

### Stage D — asynchronous indexing and reconciliation

1. Neo4j native full-text/vector indexes update from committed indexed properties. Check readiness/freshness where required; direct graph/lexical routes remain available while a native vector entry becomes searchable.
2. For external index adapters or deferred embedding generation, a worker claims eligible outbox events using a lease/claim operation with a unique event ID. Multiple workers may run, but only one should own a given lease at a time; leases expire so crashed-worker events can be retried.
3. The worker applies an idempotent external index upsert keyed by `(scope_id, record_id, record_version, index_version)`. Older events must not overwrite a newer indexed version.
4. Acknowledge the outbox event only after the external operation succeeds and its result is confirmed. Reconcile outbox/index metadata against canonical graph versions; retry transient failures and quarantine poison items without deleting their durable event. Support replay and full index rebuild.
5. Until an index is ready, exact-ID and approved graph/lexical retrieval remain available; semantic retrieval may be incomplete. Expose index freshness/lag in diagnostics.

## 4. Idempotency contract

### 4.1 Request identity and deduplication

The idempotency key identifies a **write request**, not an assertion that two equal pieces of text are the same real-world event.

- A client retry reuses the original `ingest_request_id` and all prepared IDs.
- If the same key and same canonical write-package digest are already committed, return the original success result; do not create another record, history edge, or outbox task.
- If the same key is reused with a different digest or scope, reject it as an idempotency conflict and require a new request ID.
- Identical text arriving as separate messages is not globally collapsed solely by content hash. Duplicate/near-duplicate memory detection is a separate semantic decision under P-06.
- A failed transaction leaves no partial graph write. If the client cannot tell whether commit succeeded (for example, connection loss at the response boundary), it must query/retry using the same request ID and compare the durable result.
- If that same request key is received while its `IntakeReceipt` is `RECEIVED`, `PROCESSING`, or `RETRYABLE`, return the recorded intake state and do not start a second worker for it. An explicit reprocessing request uses a new receipt/request identity and a new `processing_run_id` linked to the retained source.

### 4.2 Stable IDs and Cypher behavior

- Generate stable node/event IDs before the retryable callback; use app-generated IDs and uniqueness constraints already approved in P-04b.
- Prefer `MERGE` on stable IDs and deterministic property assignments. Avoid `CREATE` for retry-sensitive graph items unless protected by a uniqueness constraint and conflict handling.
- Do not implement counters as `SET n.count = n.count + 1` in a retried callback unless an independent idempotency guard makes the increment happen once.
- A same-ID, different-content conflict must not silently overwrite an accepted record. Create a new version linked through `UPDATES`/`EXTENDS` when semantically appropriate, or reject for review.
- Distinguish retryable Neo4j transient errors from permanent errors; use bounded retries/backoff and report exhausted retries with the request ID for recovery.

### 4.3 Intake status, processing attempts, and recovery

Use an explicit status on the durable `IntakeReceipt`, rather than inferring progress from missing nodes. A parser/extractor `ProcessingRun` represents an actual processing attempt, so it does not exist in `RECEIVED` before a worker starts:

```text
RECEIVED → PROCESSING → COMPLETE
                    ↘ RETRYABLE → PROCESSING
                    ↘ REJECTED / COMPLETE_EMPTY / FAILED_FINAL
```

- `RECEIVED`: durable source reference and request receipt are registered; processing has not started.
- `PROCESSING`: a worker owns a renewable lease and fencing generation.
- `RETRYABLE`: transient provider/network/rate-limit failure; retain error class and next-attempt time.
- `COMPLETE`: all expected accepted units committed and verified.
- `COMPLETE_EMPTY`: source was processed successfully, but no memory record passed admission; source remains available.
- `REJECTED`: validation/grader policy rejected the proposed write; preserve source and reason, but do not treat it as an accepted fact.
- `FAILED_FINAL`: no automatic retry remains; preserve source and diagnostics for an explicit retry/reprocess decision.

The receipt's processing-run ID is reserved at intake so a lost response can be reconciled; M6/M10 create and persist the actual versioned `ProcessingRun` when processing begins. The validated package is materialized in one transaction; `MATERIALIZING` can be a transient in-process phase but is not a persisted state. The processor must periodically scan and reclaim expired leases/pending receipts. Use a bounded retry schedule with jitter, a maximum age/attempt policy, and visible metrics for the oldest pending item. Database time or a single authoritative lease clock should drive expiration to avoid inconsistent host clocks. A human or supervisor can explicitly create a new receipt/run for a terminal/rejected source without overwriting the previous attempt.

## 5. Atomic unit sizing and large inputs

Neo4j retains transaction modifications in memory; very large write transactions should be divided into smaller transactions. [Neo4j transaction management](https://neo4j.com/docs/operations-manual/current/database-internals/transaction-management/)

Use these rules:

- A normal conversation message or bounded document is one atomic ingestion unit.
- Large documents, repositories, long transcripts, or batch imports use deterministic child units (for example, fixed source ranges/chunks), each with a stable ID and a manifest of expected records.
- Record child states such as `PENDING`, `COMMITTED`, `FAILED_RETRYABLE`, `FAILED_FINAL`; record a parent run state such as `IN_PROGRESS`, `COMPLETE`, `PARTIAL_WITH_ERRORS`, or `FAILED`. Child runs use the same request-id, lease/fencing, and recovery rules as ordinary units.
- Mark a parent processing run complete only after child-unit outcomes, source references, expected record counts, and directory changes are transactionally verified, and the required outbox intents are durably present. Track external/native index readiness separately: index lag must not make canonical graph ingestion appear incomplete.
- Retrieval's default eligibility is accepted/committed records from a complete run. If the service later chooses to expose partial records, it must label completeness explicitly and evaluation must measure the consequences.
- Keep each transaction small enough to stay below configured timeout/memory limits. Calibrate the threshold from the P-04g measurements; do not claim a universal fixed chunk size now.

## 6. External source/blob handling

Neo4j and the source/blob store do not share a single ACID transaction. Follow **blob first, graph reference second**:

1. Write the immutable source object, then verify that it can be read back and its expected digest/size match.
2. Commit the graph intake receipt (`SourceItem` and `IntakeReceipt` in `RECEIVED`, with the processing-run ID reserved) with the source key/digest before interpretation starts. Create the separate `ProcessingRun` when processing starts. After extraction and validation, commit derived memory records and semantic graph changes in the separate atomic materialization transaction.
3. If intake commit fails, keep the object for a grace period and reconcile by request/source ID. Do not delete it immediately based on a timeout or error response because the intake commit outcome may be uncertain.
4. Garbage collection may delete only objects proven unreferenced after a safety delay and a fresh graph/reference scan. It must not race with active ingestion or backup assembly.
5. Backups record a database snapshot identifier/cutoff plus the source/blob manifest; P-04e defines the full cross-store backup/restore procedure.

## 7. Outbox record and worker design

The outbox is operational state, not a semantic memory fact. It must not change the meaning of the user's graph.

Suggested event fields: `event_id`, `scope_id`, `record_id`, `record_version`, `operation` (currently primarily index/upsert), `index_kind`, `index_version`, `created_at`, `status`, `attempt_count`, `available_at`, `lease_owner`, `lease_expires_at`, `last_error_code`, and a compact payload/reference. Avoid copying large source text into the outbox; workers fetch the canonical record by ID/version after verifying scope.

Use application-generated IDs and Community-compatible uniqueness constraints. Claiming a task, applying the index update, and acknowledging it cannot form one atomic transaction across Neo4j and an external index. Therefore the contract is at-least-once delivery with idempotent consumer behavior, not exactly-once. Stable event IDs, monotonically checked record/index versions, leases, bounded retries, poison-item quarantine, replay, and reconciliation provide recovery. Neo4j native index structures are managed by Neo4j; do not add a worker that manually writes internal index state.

For an unchanged record, do not create a new index event unless its content or indexed fields changed. For a memory update, the newer record version supersedes the older version only according to the existing temporal/history policy; stale worker events must not move an index pointer backward. Delete/forget events must use the separate P-09 lifecycle policy and are not authorized by this proposal.

The prototype can poll Neo4j for pending outbox nodes. No message broker is selected. If future throughput makes polling inefficient, CDC/broker technology can replace the relay while retaining the event IDs, payload contract, idempotent consumers, and canonical graph source of truth.

## 8. Foreseeable failures and mitigations

### Integration supplement: P-06.3 identity corrections

P-06.3 already requires provenance-preserving correction, version fences, consistent reads while dependent views refresh, idempotent recovery, and source-linked directory/index/cache/summary updates. The P-04d adapter must make that recovery durable:

1. A committed correction receives one stable correction/event ID and emits outbox work for every affected derived view: semantic projections, lexical/vector index entries, graph-directory cards, cache dependencies, and background summaries.
2. The correction transaction also increments the affected cache dependency generations (or a broader graph generation if the impact set is uncertain) in the same Neo4j transaction as the authoritative identity/projection changes. This prevents a cache entry from remaining servable while the asynchronous worker is behind.
3. Consumers use the correction ID plus target object/version as an idempotency key, reject stale generations, and record per-view completion or quarantine state. Replaying an event must not undo a later correction or reactivate the wrong entity mapping.
4. Until all required dependent views have crossed the correction's version fence, retrieval must either read a consistent authoritative graph state or conservatively miss the affected cache/index and use the safe source-backed path. A failed or incomplete impact manifest remains unresolved; it must not be reported as a completed correction.
5. Small local repairs may use the bounded atomic transaction already specified. A repair that exceeds that bound must stage a versioned replacement/projection and publish it through an explicit cutover; readers must not observe a partially remapped identity set.

This supplement does not change P-06.3's approved correction policy or P-04d's transaction/outbox design. It defines the adapter handoff between them. External index delivery remains at-least-once and idempotent.

| Failure | Prevention/detection | Recovery/fallback | Residual risk |
|---|---|---|---|
| Parser/LLM/grader fails before database write | Perform all external/model work before transaction; processing-run state and error classification | Retry preprocessing or retain source as unprocessed; do not write guessed facts | Source is retained but not yet usable as typed memory |
| Database transaction fails after some statements | Put the complete bounded graph mutation in one ACID transaction; no split Cypher commits for ordinary unit | Roll back and retry only if classified transient; inspect same request ID | External blob may remain orphaned; reconciler handles it |
| Process crashes after the intake receipt commits but before parsing is queued | Durable `RECEIVED` state; background scanner recovers pending/expired receipts; intake status is queryable | Reclaim with a new lease/fencing generation and resume; cap retries and surface old pending receipts | A provider outage can leave sources pending for an extended period |
| Same request arrives while an earlier attempt is still processing | Same request key/digest returns the existing run state; atomic claim/lease prevents duplicate processors | Resume existing run; only an explicit reprocess creates a new run/key | Concurrent clients may see `PROCESSING` rather than an immediate answer |
| A slow worker returns after its lease expired and another worker reclaimed the run | Renewable lease plus monotonic fencing generation; final materialization checks current generation | Reject stale result; newer owner continues; preserve stale output only as diagnostic, not accepted memory | Long LLM latency can waste compute before lease loss is detected |
| Retryable and permanent processing failures are confused | Error taxonomy: transient timeout/rate limit/temporary DB error vs invalid schema/policy rejection/permanent provider error; bounded backoff and max age | Retry only transient failures; mark rejected/terminal states and allow reviewed reprocess | Provider errors can be misclassified and delay recovery |
| Empty or grader-rejected extraction is retried endlessly or mistaken for accepted memory | Explicit `COMPLETE_EMPTY` and `REJECTED` terminal outcomes; source retained and reason recorded | New run only when an explicit reprocessing decision is made | A good fact may be omitted if extraction/admission was wrong; P-05/P-06 evaluation catches quality issues |
| Driver retries callback and creates duplicate nodes/edges | Stable pre-generated IDs, uniqueness constraints, `MERGE`, deterministic assignments, idempotency guard | Replay with same request key; duplicate audit and repair if invariant violated | A future developer could add a side effect or unstable ID inside callback |
| Callback retries and calls an external service twice | Architecture rule: callback does only Neo4j operations; lint/code review and fault-injection test | Remove side effect; use outbox or a separate idempotent worker | Misplaced external call can still have happened before detection |
| Client loses response after commit and retries with a new ID | Persist/reuse request ID; expose status lookup; document client retry contract | Search by original ID; if client lost it, reconcile by source digest/time/scope without automatic duplicate deletion | Clients that fail to preserve request IDs can create duplicate submissions |
| Same idempotency key is reused with a different source or scope | Store digest and scope with request; compare before returning prior result | Reject with conflict; create new key only for a genuinely new request | Client bug can cause confusing user-visible conflicts |
| Equal text in two different chats is incorrectly treated as duplicate | Do not globally dedupe by content hash; keep request identity distinct from semantic dedupe | P-06 duplicate analysis can propose links without discarding sources | Duplicate memories can still accumulate until semantic policy is tested |
| Database commit succeeds but app crashes before response | Client retries same key; transaction outcome/readback query by key | Return previously committed result without writing again | Temporary uncertainty until database can be queried |
| Some source/blob objects are written but graph transaction never commits | Immutable content-addressed object, orphan registry/grace period, reference reconciliation | Retry same request or clean only after proven unreferenced | Orphan storage consumes space until cleanup |
| Graph transaction commits but blob was missing/corrupt | Verify blob digest/readability before graph commit; store digest and media type | Fail before commit; repair blob then retry | Blob store could lose data after verification; backups and audits mitigate |
| Large input creates excessive one-transaction memory/timeout | Stable bounded child units; monitor transaction size/time; set driver/server timeouts | Resume from committed child units; retry failed unit idempotently | Parent may remain partial for a long time |
| Parent marked complete while a child failed or was omitted | Expected-child manifest and final reconciliation; explicit parent state machine | Reopen/fix run; mark incomplete; replay missing children | Bug in manifest generation may misstate expected coverage |
| Parent ingestion remains “incomplete” only because an external index is delayed | Separate canonical ingestion status from index/outbox status; materialization completion requires durable outbox intent, not downstream index completion | Keep graph/lexical retrieval available; replay indexing independently; report index lag separately | Semantic retrieval remains delayed while canonical memory is already committed |
| Partial run becomes visible as a complete source | Retrieval filters by committed/eligible status and parent completion; tests query in-flight runs | Mark source incomplete and exclude or label partial | User might briefly see partial data if eligibility logic is incorrect |
| Concurrent updates to same source/record conflict | Stable source versions; optimistic version check; explicit `UPDATES`/`EXTENDS`; uniqueness constraints | Reject stale update or rebase against latest version; do not overwrite history | True semantic conflict requires P-06/user policy |
| Concurrent transactions contend on a popular entity/directory node or deadlock | Bound write size; write touched IDs in deterministic order where practical; use driver retry only for transient/deadlock errors; monitor lock waits | Retry with bounded backoff; if repeatedly hot, serialize updates for that key or redesign the write batch | A high-degree shared node can limit write throughput |
| Entity-link proposal changes between preparation and commit | Include expected entity/version and revalidate relevant IDs/status in transaction; ambiguous match remains unresolved | Abort and re-run linking against current graph | Entity resolution can change after the preparation snapshot |
| Scope/tenant ID omitted from one write or outbox event | Require scope on every object/event; transaction derives from authenticated request context; cross-scope invariant tests | Roll back or quarantine; audit affected scope; repair with provenance | Community permissions do not provide fine-grained DB-level tenant isolation |
| Directory update is omitted while records commit | Directory mutations belong in same transaction; routing invariant checks | Repair directory from canonical records; replay idempotently | Directory summary can be stale if model-generated; keep it clearly derived/versioned |
| Identity correction commits but one derived view remains on an older mapping | Persist correction ID and per-view work in the outbox; apply monotonic generation checks to every consumer | Keep affected reads on a consistent graph/source path or miss stale derived data; replay/reconcile the incomplete view; expose repair as incomplete until its required views pass the fence | Broad or incomplete impact sets may require conservative graph-local invalidation and slower retrieval |
| Outbox event is omitted or duplicated | Create event in same transaction; stable event ID with uniqueness; reconcile changed-record versions to outbox/index state | Generate missing event or discard duplicate safely by ID/version | Reconciliation may be delayed, so index freshness is eventual |
| Worker crashes before external index update | Lease expires; retry pending event | Reclaim and apply | Index freshness is delayed |
| Worker crashes after index update but before acknowledgment | Idempotent upsert; stable event ID; record/index version check | Retry safely; then acknowledge | Duplicate work/cost may occur, but content should not duplicate |
| Two workers process one event concurrently | Atomic lease claim with owner/expiry and compare-and-set status; test under concurrency | Stop duplicate owner; replay with idempotent upsert | Lease-clock skew or incorrect claim query can cause duplicate work |
| Older event arrives after a newer record version | Enforce monotonic version check before changing active index pointer | Ignore stale event; reconcile active index to current canonical record | External index may temporarily contain stale data if it lacks version-aware upsert |
| Poison event repeatedly fails | Bounded attempts, categorized error, visible quarantine/dead-letter state; monitor oldest age | Repair transformer/index, replay after correction, or leave quarantined and expose lexical fallback | Some records remain absent from semantic index until repaired |
| Index service unavailable or rate-limited | Outbox queue, backoff/jitter, lag alert, rate limits; database remains source of truth | Continue graph writes within configured queue/storage bounds; exact/lexical fallback; replay when service returns | Growing queue consumes storage and semantic recall degrades |
| Outbox grows without bound | Monitor event count/age; acknowledge only after success; compact/archive completed operational events after retention rules | Pause nonessential indexing or drain/rebuild; retain unprocessed events | Storage pressure can eventually affect ingestion if not capacity-managed |
| Index change applies but result is not actually searchable yet | Verify indexed version/visibility before acknowledgment where provider permits; P-04f readiness check | Retry/reconcile; retain event until visible | Eventual consistency can delay visibility despite successful API response |
| Worker writes cross-scope item to index | Carry scope in event; verify authoritative record scope before indexing; per-scope filters and isolation tests | Remove unauthorized index entry and audit | External index configuration may have weaker isolation than graph database |
| User asks immediately about newly committed record before index catches up | Return commit result; use direct graph/lexical path or read-your-write route; communicate freshness state | Query authoritative graph until index catches up | Semantic retrieval recall may lag briefly |
| Outbox acknowledgement deletes useful recovery evidence | Keep acknowledged event/version history or audit summary for a configured retention; rebuild from canonical records | Reconstruct notification from canonical record/version inventory | Retention decision may increase storage; P-04g measures it |
| Deletion/forget lifecycle is mixed into normal upsert | Outbox operation allow-list; deletion events require P-09 authorization/policy | Stop event, restore/reconcile according to P-09 | A bug in lifecycle authorization could cause data loss |
| Neo4j shuts down with active transactions/worker lease | Graceful worker stop, bounded transactions, lease expiry | Resume unacknowledged work after restart | A forced shutdown may delay recovery |
| Credentials/source text leak into logs | Log request/record/event IDs and classified codes, not raw source or model payload; protect logs | Restrict/rotate logs and assess exposure | Diagnostic detail is reduced; secure trace IDs remain necessary |

The plan addresses predictable P-04d failures, not every possible outage or software defect. P-04e owns the cross-system backup/restore guarantees; P-04f owns exact index semantics/capacity; P-05/P-06 own parsing, extraction, entity resolution, and admission correctness; P-09 owns deletion/forget policy; P-07 owns retrieval's use of partial/index-stale data.

## 9. Verification plan required before implementation is considered complete

This is a proposal, not a test run. Implementation must include deterministic failure-injection checks for:

1. Fail each Neo4j write statement in turn and assert no partial unit is visible.
2. Trigger a retryable transient failure and assert one source, one record set, one history set, and one outbox set exist.
3. Re-submit the same key/digest and assert the same result; submit same key/different digest and assert conflict.
4. Simulate connection loss at commit/response boundary and recover by the same request key.
5. Fail after blob write but before graph commit; ensure blob is retained and safely reconciled.
6. Crash after intake registration but before scheduling/processing; confirm the pending-run scanner recovers it.
7. Send the same request while it is pending and verify it returns the same run instead of launching a duplicate worker.
8. Expire a worker lease during a slow parser/LLM call and verify a stale worker's fencing generation cannot materialize.
9. Run concurrent identical submissions and concurrent outbox workers; assert stable counts and one effective index state.
10. Crash workers before external indexing and after indexing-before-ack; assert safe retry.
11. Send an older event after a newer event; verify index state never moves backward.
12. Force poison events, index outage, rate limit, and queue buildup; verify alerts, fallback, quarantine, and recovery.
13. Ingest a large multi-unit source, fail a child, and verify parent status and retrieval eligibility until all expected units reconcile.
14. Attempt cross-scope writes/indexing and ensure they are rejected before commit.
15. Confirm no network/model/blob/index call executes inside the Neo4j managed transaction callback.

## 10. Decisions requested from you

Please review P-04d only:

1. Approve **durable source/intake registration before model/parser work**, followed by one atomic Neo4j materialization transaction per bounded accepted unit. That materialization includes typed records, entities/semantic links, `UPDATES`/`EXTENDS`, directory changes, processing outcome, and any required outbox/reconciliation record.
2. Approve **all parsing, LLM/grader calls, blob-store calls, embedding-provider calls, and external indexing outside database transaction callbacks**, with blob-first/graph-reference-second handling and orphan reconciliation. Neo4j native indexes are maintained by Neo4j from graph properties; do not manually write them through a worker.
3. Approve the **request-ID idempotency contract**, including same-key/same-digest replay as a no-op return, same-key/different-digest conflict, and no global content-hash deduplication.
4. Approve **at-least-once outbox processing for external/deferred work**, with idempotent, version-aware workers, retry/lease/quarantine/reconciliation, and no Kafka/CDC dependency for the prototype.
5. Approve **stable child units and parent-run completeness** for oversized inputs, with retrieval excluding incomplete parent runs by default.

P-04d is approved and recorded in the decision log. P-04e is included in the approved integrated P-04 package; it is not a pending approval step. Implementation, outbox/recovery checks, and fault-injection verification remain. No database or external index is changed by this design-status correction.

## 11. Research-paper and GitHub review: what transfers and what does not

### Research papers/reports

| Work | What it contributes here | Limits for our design |
|---|---|---|
| **Architecting Safe Eventually Consistent Systems** (Fraunhofer report/dissertation) | Explains the outbox as storing an event in the same local transaction as domain changes, then relaying asynchronously; discusses stable command IDs for idempotency. | Its review explicitly says it did not find empirical studies directly evaluating the efficacy of safe-eventual-consistency engineering methods. Treat it as design context, not proof of better latency or reliability for our workload. [Full text](https://publica-rest.fraunhofer.de/server/api/core/bitstreams/bf00bcda-4046-4ea9-a027-ebf0d2a5e43c/content) |
| **Development of a methodology for the implementation of transactions in distributed systems with microservice architecture** (Glybovets et al., *Problems in Programming*, 2024, pp. 64–76) | Presents a Transactional Outbox implementation using a Spring starter and message queue; supports separating local database commit from asynchronous event delivery. | Its stack and service-to-service use case differ from a Python/Neo4j memory service; it does not compare polling vs CDC for Neo4j or test memory-retrieval quality. [Article](https://pp.isofts.kiev.ua/ojs1/article/view/608) |
| **Outbox Pattern for Reliable Distributed Systems** (Pratinav & Mishra, 2025) | Discusses outbox variants, idempotent consumers, deduplication, polling/CDC, and performance considerations. | This is a recent practitioner-oriented paper; its venue's standing and evidence quality have not been independently established here. Use it as a checklist, not as decisive evidence or a journal-quality benchmark. [Paper](https://iscsitr.com/index.php/ISCSITR-IJCC/article/view/ISCSITR-IJCC_2025_06_06_002/ISCSITR-IJCC_2025_06_06_002) |

**Research conclusion:** direct academic performance evidence for the outbox pattern is limited. The strongest concrete guidance for this decision comes from Neo4j's transaction/driver documentation and maintained implementations; our own fault-injection and load tests must establish whether the proposed choices work for this architecture.

### GitHub implementations inspected

| Repository/code | Observed design | What we take / do not take |
|---|---|---|
| **Debezium examples — Outbox** | Relational outbox row written by a service; CDC streams it through Kafka; consumer excludes duplicates by comparing event IDs with successfully consumed IDs. [Example](https://github.com/debezium/debezium-examples/tree/main/outbox) [Event Router](https://github.com/debezium/debezium/blob/main/documentation/modules/ROOT/pages/transformations/outbox-event-router.adoc) | Take stable event IDs, durable publication intent, and duplicate-safe consumers. Do not add Kafka/CDC to the prototype; poll the Neo4j outbox and keep the adapter replaceable. The example is not a Neo4j implementation. |
| **Graphiti — Neo4j driver** | Provides an explicit transaction context manager that commits after the block and rolls back on exceptions. [Source](https://github.com/getzep/graphiti/blob/main/graphiti_core/driver/neo4j_driver.py) | Confirms a practical graph-memory implementation groups graph operations into explicit transaction boundaries. It does not by itself provide our durable intake state, request idempotency, or outbox contract. |
| **Graphiti — MCP episode queue** | The inspected queue is an in-process `asyncio.Queue`, processed sequentially per group; tasks are acknowledged in memory after execution. [Source](https://github.com/getzep/graphiti/blob/main/mcp_server/src/services/queue_service.py) | This can serialize local tasks but is not a durable recovery queue across process loss, so it is not sufficient for our production-suitable intake/retry state. Keep durable pending/lease state in Neo4j. |
| **Graphiti — reported bulk ingestion issues** | Public issues report slow bulk ingestion in one configuration and duplicate identical edges in a bulk path. [Latency report](https://github.com/getzep/graphiti/issues/1262) [Duplicate-edge report](https://github.com/getzep/graphiti/issues/1872) | These reports are examples, not general performance evidence. They reinforce that (a) LLM/extraction cost should be measured separately from DB commit cost, and (b) request-id deduplication does not solve semantic duplicate-claim/edge resolution; that remains P-06. |

These sources refine our proposal without copying a complete architecture: preserve the source before asynchronous work; use Neo4j ACID for each bounded accepted graph update; keep retries deterministic; and treat outbox delivery as at least once. No inspected paper or repository demonstrates that this exact memory-ingestion design is universally best.

## 12. Research and implementation references

- Neo4j, **Python Driver — Transactions** (managed transaction callbacks, retries, idempotency, external side effects): https://neo4j.com/docs/python-manual/current/transactions/
- Neo4j, **Python Driver — Query execution** (retryable error behavior): https://neo4j.com/docs/python-manual/current/query-simple/
- Neo4j, **Operations Manual — ACID transaction behavior**: https://neo4j.com/docs/operations-manual/current/database-internals/
- Neo4j, **Operations Manual — transaction memory and batching**: https://neo4j.com/docs/operations-manual/current/database-internals/transaction-management/
- Neo4j, **Cypher Manual — constraints** (uniqueness constraints as integrity enforcement): https://neo4j.com/docs/cypher-manual/current/schema/constraints/create-constraints/
- Neo4j, **Vector index behavior** (updates in transaction not visible through vector index until later): https://neo4j.com/docs/cypher-manual/current/indexes/search-indexes/vector-indexes/
- Debezium, **Outbox Event Router** (outbox event structure and routing precedent): https://debezium.io/documentation/reference/stable/transformations/outbox-event-router.html
- AWS Prescriptive Guidance, **Transactional outbox pattern** (dual-write problem and same-transaction notification): https://docs.aws.amazon.com/prescriptive-guidance/latest/cloud-design-patterns/transactional-outbox.html
- Martin Fowler / Chris Richardson, **Transactional Outbox pattern** (pattern tradeoffs and polling relay): https://microservices.io/patterns/data/transactional-outbox.html
