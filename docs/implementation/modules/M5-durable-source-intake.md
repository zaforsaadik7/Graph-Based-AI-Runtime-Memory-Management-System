# M5 — Durable Source Intake

**Status:** Complete after final architecture/research audit and user approval on 2026-12-03.  
**Architecture:** [`06_main_architecture.md`](../../../06_main_architecture.md)  
**Implementation plan:** [`48_prototype_implementation_plan.md`](../../../48_prototype_implementation_plan.md)  
**Related decision:** [`27_p04d_ingestion_transactions_proposal.md`](../../../27_p04d_ingestion_transactions_proposal.md)

## Purpose and boundary

M5 accepts authorized source material and makes it durable before any parser or model work begins. It preserves the original bytes, records provenance and a digest, and creates a durable request receipt that can be returned after a retry or lost response.

M5 implements an internal service and storage adapters. It does not add a public source-upload endpoint, select or run parsers, extract semantic memory, resolve entities, search the graph, write accepted memory records, or integrate TERRA. Those responsibilities remain assigned to M6 and later modules.

## Implemented flow

1. Check the trusted caller's effective access for `MEMORY_WRITE` and the requested scope before reading the supplied stream.
2. Require a bounded, printable idempotency key and declared media type.
3. Stream bytes in 1 MiB chunks into a worker-local staging file, enforce the configured maximum size, and compute SHA-256 while writing. Reject non-byte streams and oversized input; remove incomplete staging files.
4. Publish to a scope-isolated content-addressed store. The local adapter uses atomic no-replace publication and opaque `filecas://` references. The shared AWS S3 adapter uses `If-None-Match: *`, verifies the stored digest and size, and records an opaque `s3cas://` reference. Shared S3 requires bucket versioning to remain enabled so cleanup can target the exact object version it reviewed.
5. Bind the idempotency identity to trusted principal issuer, principal ID, client ID, operation, and the supplied key. Bind the request fingerprint to scope, source digest, media type, provenance, and source metadata. Same key plus same caller and request returns the existing receipt. A changed request or scope conflicts. Another caller has a separate key namespace.
6. Acquire a per-payload `PayloadLifecycleGuard` write lock and perform the source/receipt reads or writes in that same explicit Neo4j transaction. This transaction does not use a retryable managed callback. It serializes shared intake against cleanup across workers. Create `SourceItem` and `IntakeReceipt` together in `RECEIVED`; a parser/extractor `ProcessingRun` is created later when actual processing begins.
7. On a scoped read, require `RECORD_READ`, locate the source metadata within that scope, verify the referenced object's digest, then return the original byte stream.

## Failure handling

- Authorization failure occurs before reading source bytes.
- A changed request reusing an idempotency key returns a conflict and does not create a second receipt.
- Unique constraints enforce one receipt/source identity for concurrent duplicate writes. The losing request reads the committed receipt and verifies that the request and source metadata match. When a uniqueness race occurs during the guarded transaction, the transaction rolls back before the committed receipt is checked.
- Source metadata and receipt are created in the same guard-holding Neo4j transaction. A duplicate-source constraint failure rolls back the attempted receipt too.
- Missing or modified source bytes fail integrity verification; they are never returned as verified content.
- Neo4j and blob storage do not share one transaction. If publication succeeds but the guarded Neo4j transaction fails, an unreferenced object may remain. Planning never deletes. Apply rechecks the reference in the same lock-holding Neo4j transaction used by intake. The local adapter rechecks the exact file identity; the S3 adapter rechecks the manifest's exact version and permanently deletes only that version. Newer S3 object versions are unaffected. Referenced, changed, or missing objects are kept/skipped.
- The local file adapter remains single-host. The AWS S3 adapter provides shared bytes for multiple hosts; their Neo4j transactions serialize same-object intake/cleanup. S3 manifests are portable across workers because the manifest binds to bucket/endpoint/prefix, while local staging entries bind to the worker's staging store and are skipped on a different worker.
- Publication uses a no-replace move with Windows `MOVEFILE_WRITE_THROUGH`; the POSIX path uses atomic hard-link creation followed by removal of the staging name. An unsupported filesystem fails intake rather than replacing an existing object.
- The adapter flushes staged file contents and requests write-through publication on Windows. Tests terminate subprocesses abruptly after staging, after blob publication, and after the Neo4j commit but before a response can be returned. These validate process-crash recovery and replay behavior; they do not simulate physical power loss or prove directory-entry persistence for every filesystem.
- A forced process termination can leave an unfinished `.part` file under `.staging`. The plan command includes it only after obtaining the same cross-process staging lease used by active writers. The manifest records its file identity and SHA-256; apply obtains the lease again and deletes only if both still match. The lease is acquired before a staging file becomes visible, closing the create-versus-cleanup race.

## Contracts and schema

- `IntakeReceipt` is operational state, not a semantic memory node.
- `SourceItem` preserves source identity, scope, declared media type, provenance, digest, metadata and opaque payload reference.
- `ProcessingRun` remains the record of an actual parser/extractor attempt. M5 reserves its stable ID in the receipt but does not fabricate a run before processing starts.
- Neo4j changeset `m5-001-durable-intake-receipts` adds a unique intake ID constraint and a scope/status/received-time index. `m5-002-source-reference-index` adds the range index `source_payload_ref`. `m5-003-payload-lifecycle-guard` adds a unique `PayloadLifecycleGuard.payload_ref` constraint.
- The migration guard requires the M5 constraints, indexes, and all three changesets in the expected ordered history. Postflight verifies expected indexes are online.
- Reconciliation checks the exact `payload_ref` through an indexed match and returns at most one matching source ID. This lets the database stop after the first reference is found.
- Local mode requires `SOURCE_STORE_ROOT` outside the repository. Shared mode sets `SOURCE_STORE_BACKEND=s3`, `SOURCE_STORE_BUCKET`, and worker-local `SOURCE_STORE_STAGING_ROOT`; configure `SOURCE_STORE_S3_PREFIX` as needed. AWS credentials come from the standard SDK credential chain. `SOURCE_STORE_MAX_BYTES` defaults to 100 MiB and the single-request S3 adapter caps it at 5 GiB. The local `.env` remains untracked.

## Verification performed

### Input cases

- Arbitrary binary bytes including NUL and non-UTF-8 values.
- A source larger than one chunk, proving bounded reads across chunks.
- Oversized and text-returning streams.
- Tampered and missing content-addressed objects.
- Same payload and same scope, same payload across scopes, and same payload under different request keys.
- Same idempotency key with changed bytes, scope, or source metadata.
- Same idempotency key with changed declared media type or provenance.
- Replay after stored source metadata is altered independently of its receipt.
- Same key submitted by different principals.
- Unauthorized intake and unauthorized read.
- Repeated concurrent publication of one object and concurrent duplicate intake requests.
- S3 conditional creation uses the pinned Boto3 service model; duplicate-object preconditions are accepted only after a full digest/metadata verification, while conditional-request conflicts are retried a bounded number of times.
- S3 storage rejects buckets without enabled versioning; cleanup manifests capture the object VersionId and apply deletes only to that exact version.
- Two S3 adapter instances with different worker staging roots share one bucket/prefix identity. A manifest can target shared objects across workers, while foreign-worker staging entries are safely skipped.
- A conditional S3 write conflict is retried within the configured bound; after a simulated lost response following Neo4j commit, a real retry returns the original receipt and leaves no staging file.
- S3 cleanup skips a reviewed candidate if the object's ETag or VersionId changes before apply; it does not issue a delete for that stale candidate.
- Two independent Neo4j driver clients contend on the same payload guard; the second remains blocked until the first transaction ends.
- Abrupt child-process exit after staging and after publication leaves only reviewable cleanup candidates. Abrupt exit after the intake transaction commits but before a response is returned leaves a readable source and receipt for retry.
- Neo4j source/receipt transaction failure caused by an existing unique source ID.
- Cleanup plan excludes currently referenced source objects, includes eligible local candidates without relying on timestamps, and never deletes files.
- Applying a reviewed manifest skips objects that became referenced, changed identity, or disappeared after planning.
- Staging cleanup waits for active writers across processes; it deletes only the exact staging file whose size, device/file identity, and SHA-256 match the manifest.
- Manifest parsing rejects unsupported schemas, unknown fields, invalid paths, duplicate candidates, another store's identifier, and excessive candidate counts. Manifest paths are confined to `.cleanup-plans` and existing plans cannot be overwritten.
- Failed database registration leaves a source object available for a later reviewed manifest and apply pass.
- The plan/apply CLI is tested end to end against a temporary source store and local Neo4j; applying without a valid reviewed manifest is not available.

### Expected and observed results

- Exact original bytes round-trip; digest and byte count remain stable.
- Each read request is bounded to 1 MiB; the configured size limit rejects excess bytes and removes staging data.
- A scope cannot use another scope's content reference; changed content fails closed.
- Identical retry for the same caller and request returns the original receipt; changed bytes, scope, media type, provenance or metadata are rejected; a different caller receives an independent identity.
- Replay detects when persisted source metadata no longer produces the request fingerprint stored on its receipt.
- Concurrent identical requests converge on one receipt/source identity.
- A crash after Neo4j commit but before response preserves both source and receipt; reopening the source after the process exits returns the exact original bytes, and an actual retry returns the same receipt.
- S3 delete identity cannot remove a later version of the same content-addressed key; cleanup either removes the reviewed version or safely skips it.
- Failed source/receipt Neo4j transaction leaves no partial receipt.
- Migration checks confirm the local Neo4j version/target and expected ordered history; all M5 changesets applied and postflight found their required structures online.
- The follow-up migration dry run, Liquibase apply and postflight verified `source_payload_ref` is online. The integration test runs `EXPLAIN` for the exact lookup and requires a `NodeIndexSeek` plan operator.
- Reproducible local lookup benchmark: `python scripts/benchmark-source-reference-lookup.py --sizes 100 1000 5000 --lookups 50`. It creates uniquely prefixed disposable `SourceItem` nodes and removes those nodes in `finally`; the benchmark refuses to run unless the expected index is online and the query plan uses an index seek.
- On this Windows host with local Neo4j 5.26.34, the final observed median lookup times were 1.840 ms at 100 records, 1.708 ms at 1,000, and 1.942 ms at 5,000 (50 timed lookups at each size). These local results confirm the path runs and uses the index; they are not a general latency guarantee or evidence about larger or remote deployments.

### Results

- Full suite including live local Neo4j integration after the final audit additions: **184 passed**.
- Ruff lint: passed.
- Ruff formatting check: passed.
- `uv lock --check`: passed after adding the pinned Boto3 dependency.
- Liquibase migration validation, additive M5 changeset `m5-003-payload-lifecycle-guard`, and postflight: passed.
- Migration dry run: passed before application. The live database contained no application nodes before the additive migration.
- Reconciliation CLI plan/apply flow against a temporary source store and local Neo4j: passed. Planning listed one orphan object and one abandoned staging file without deleting either; applying the reviewed manifest removed exactly those files.
- Verification ran on Windows and exercised the Windows no-replace publication branch. The POSIX hard-link fallback was not executed in this Windows environment. S3 behavior was tested with mocked client responses and the pinned AWS SDK model; no live AWS account or bucket was configured.

## Final audit result

The audit compared M5 with the accepted source-intake stages in P-04d, the M5 plan and criteria, the architecture diagram, and the research sources recorded in P-04d. Shared lifecycle coordination uses Neo4j's documented node write locks, held in one explicit transaction across the object operation and the source/receipt or reference check. Object upload/deletion is still outside Neo4j's atomic storage boundary; failed intake leaves an orphan, while a cleanup deletion is bound to the exact reviewed S3 version to prevent a delayed delete from removing a later re-upload. The request-key/fingerprint contract follows the active IETF Internet-Draft, which remains a draft rather than a finalized RFC. Content-addressed write-once/read-many storage also appears in HashFS; that repository is an implementation example, not proof of this prototype's production durability. See [P-04d research notes](../../../27_p04d_ingestion_transactions_proposal.md), [Neo4j concurrent data access and write locks](https://neo4j.com/docs/operations-manual/current/database-internals/concurrent-data-access/), [Neo4j transaction guide](https://neo4j.com/docs/python-manual/current/transactions/), [AWS conditional writes](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html), [AWS object versioning](https://docs.aws.amazon.com/AmazonS3/latest/userguide/Versioning.html), [AWS deletion by version ID](https://docs.aws.amazon.com/AmazonS3/latest/userguide/DeletingObjectVersions.html), [Boto3](https://github.com/boto/boto3), [IETF Idempotency-Key draft](https://datatracker.ietf.org/doc/html/draft-ietf-httpapi-idempotency-key-header-09), [Fault Tolerance via Idempotence (POPL 2013)](https://www.microsoft.com/en-us/research/wp-content/uploads/2016/02/popl38-ramalingam.pdf), [HashFS](https://github.com/dgilland/hashfs), [CrashMonkey](https://github.com/utsaslab/crashmonkey), [CrashMonkey paper](https://www.usenix.org/conference/osdi18/presentation/mohan), [ALICE crash-consistency paper](https://www.usenix.org/conference/osdi14/technical-sessions/presentation/pillai), [Microsoft MoveFileExW documentation](https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-movefileexw), and [Microsoft file caching guidance](https://learn.microsoft.com/en-us/windows/win32/fileio/file-caching).

The final recovery audit found and closed the three M5 gaps that had been left as later work: cross-store blob reconciliation, stale staging cleanup, and no-replace write-through publication on Windows. A follow-up audit found additional error-prevention gaps: a storage error during temporary-file creation could leave its lease held, cleanup needed an explicit safe default, and malformed marker timestamps needed a bounded recovery path. The earlier timestamp-marker implementation was tested, then retired when the clock-safety review found that wall-clock grace periods could expire too early after a forward clock jump, while monotonic values alone could not provide a reliable elapsed-time proof across process restarts and reboots. Timestamp markers and grace-based deletion were removed. The cleanup policy now uses two explicit steps: create a reviewable manifest, then apply only that exact manifest with live reference and file-identity checks under the cross-process locks. No file timestamp or wall-clock interval authorizes deletion. Manifest application is operator-invoked, never automatic at service startup. The source-reference lookup has an additive Neo4j range index; its actual plan is checked as `NodeIndexSeek` and a repeatable local benchmark records median lookup time at increasing fixture sizes. No graph or memory architecture decision changed. A universal power-loss durability guarantee remains unclaimed; the POSIX hard-link fallback was not exercised on this Windows host.

This change follows the limitation identified in Python's [monotonic-clock documentation](https://docs.python.org/3/library/time.html): monotonic values are for differences between calls, not durable timestamps. Windows' [`GetTickCount64`](https://learn.microsoft.com/en-us/windows/win32/api/sysinfoapi/nf-sysinfoapi-gettickcount64) avoids system-clock adjustments but measures uptime and restarts from zero after a reboot. Systems with dedicated bounded-uncertainty time services, such as Spanner's [TrueTime](https://www.usenix.org/system/files/conference/osdi12/osdi12-final-16.pdf), can make time-based lease decisions under explicit clock-error bounds; this local prototype has no such service. The manifest method instead bases deletion on operator review plus fresh authoritative checks under the existing locks. The [Chubby lock-service paper](https://www.usenix.org/conference/osdi-06/chubby-lock-service-loosely-coupled-distributed-systems) is additional design context for using a coordination service rather than ad hoc local clocks for distributed locking; M5 does not implement Chubby or a distributed lease service.

### Remaining limits and mitigations

- Cleanup remains a human-reviewed two-command operation and manifests remain capped at 50,000 candidates; a larger store will need paged review/apply. Shared manifests bind to S3 endpoint, bucket, and prefix. Staging-file candidates are worker-local and a different worker skips them; run cleanup on each worker to clear its local staging directory.
- Neo4j keeps one `PayloadLifecycleGuard` node for each distinct payload reference so intake and cleanup can serialize safely across workers. These guards are intentionally not removed during normal cleanup; deleting one while another worker waits on it could break the shared lock. Guard-node growth and any safe retirement policy need to be measured and designed alongside future source-retention work.
- S3 behavior was verified against mocks and the pinned SDK, not a live AWS bucket. Before relying on shared mode, configure S3 versioning, IAM permissions for bucket-versioning checks plus object put/get/list/head/version-delete operations, and a TLS-protected Neo4j URI; then run the documented integration checks against the target AWS account. S3 version retention can increase storage cost, so define a separate reviewed retention policy for noncurrent versions.
- The configured S3 adapter uses single-request `PutObject` and caps input at 5 GiB. Larger inputs need multipart upload with conditional completion and corresponding crash/reconciliation tests before the limit is raised.
- To prevent cleanup from deleting an object before intake registers it, the Neo4j payload lock remains held while the object uploads and its bytes are read back for verification. Large or slow uploads can therefore hold a database transaction for a long time. Keep the configured intake limit conservative for the deployment and measure lock duration; any future optimization must preserve the same publication-versus-cleanup safety, likely with an explicit pending-object state and recovery rules.
- Verification ran on Windows. The POSIX hard-link branch, remote filesystems, and physical power-loss recovery were not exercised. Abrupt-process tests show how the service recovers from worker termination, not what every filesystem or storage controller persists during power failure. Do not claim a universal power-loss guarantee.

Neo4j's [index configuration guidance](https://neo4j.com/docs/operations-manual/current/performance/index-configuration/) and [index usage documentation](https://neo4j.com/docs/cypher-manual/current/indexes/performance-indexes/using-indexes/) support indexing equality-looked-up properties and inspecting query plans. The M5 verification checks the actual `SourceItem.payload_ref` lookup rather than assuming the index will be selected.

## Files and canonical updates

Implementation: `prototype/src/memory_service/core/source_store.py`, `source_intake.py`, `source_reconciliation.py`, `neo4j_intake.py`, `prototype/scripts/reconcile-source-store.py`, and additions to `contracts.py` and `neo4j_storage.py`.

Verification and migration: unit/integration tests, `prototype/migrations/changelog.xml`, `prototype/scripts/migration_guard.py`, `prototype/scripts/benchmark-source-reference-lookup.py`, and `prototype/.env.example`.

The architecture diagram, P-04b storage layout, P-04d transaction proposal, implementation reference, README, and module plan now consistently distinguish `IntakeReceipt` from a parser `ProcessingRun`.

## Remaining module work

M6 creates actual parser attempts and routes inputs to family-specific parser adapters. M10 owns processing leases/fencing, final atomic memory materialization and outbox work. M11/M12 provide source discovery and source-only retrieval behavior. Later lifecycle work still owns memory-record archival/deletion, backup coordination, and production-grade distributed object storage; those are outside M5's local source-blob reconciliation.
