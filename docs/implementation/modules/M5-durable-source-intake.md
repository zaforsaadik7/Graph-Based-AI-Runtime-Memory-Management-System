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
3. Stream bytes in 1 MiB chunks into a staging file, enforce the configured maximum size, and compute SHA-256 while writing. Reject non-byte streams and oversized input; remove incomplete staging files.
4. Publish to a scope-isolated content-addressed local store. Atomic create-if-absent publication prevents concurrent requests from replacing an existing object. Verify stored size and digest. The stable opaque `filecas://` reference does not expose the local path.
5. Bind the idempotency identity to trusted principal issuer, principal ID, client ID, operation, and the supplied key. Bind the request fingerprint to scope, source digest, media type, provenance, and source metadata. Same key plus same caller and request returns the existing receipt. A changed request or scope conflicts. Another caller has a separate key namespace.
6. In one Neo4j transaction, create the immutable `SourceItem` metadata and operational `IntakeReceipt` in `RECEIVED`. The receipt stores source ID, reserved processing-run ID, scope, fingerprint and timestamps. A parser/extractor `ProcessingRun` is created later when actual processing begins; it is not the intake receipt.
7. On a scoped read, require `RECORD_READ`, locate the source metadata within that scope, verify the referenced object's digest, then return the original byte stream.

## Failure handling

- Authorization failure occurs before reading source bytes.
- A changed request reusing an idempotency key returns a conflict and does not create a second receipt.
- Unique constraints enforce one receipt/source identity for concurrent duplicate writes. The losing request reads the committed receipt and verifies that the request and source metadata match.
- Source metadata and receipt are created in one Neo4j transaction. A duplicate-source constraint failure rolls back the attempted receipt too.
- Missing or modified source bytes fail integrity verification; they are never returned as verified content.
- Neo4j and the local file store do not share a transaction. If the blob is published but receipt commit fails, an unreferenced blob may remain. M5 provides an explicit reconciliation command: it checks the authoritative Neo4j reference while holding the same cross-process object lock used by intake, records when an object is first observed as unreferenced, and deletes only after it remains unreferenced for the full second grace period. Successful intake clears an earlier orphan marker.
- The local file adapter is single-host prototype storage. The `SourceStore` protocol allows replacement; this implementation is not a multi-host object store.
- Publication uses a no-replace move with Windows `MOVEFILE_WRITE_THROUGH`; the POSIX path uses atomic hard-link creation followed by removal of the staging name. An unsupported filesystem fails intake rather than replacing an existing object.
- The adapter flushes staged file contents and requests write-through publication on Windows, but M5 has not tested recovery after sudden host power loss or guaranteed persistence of directory-entry metadata on every filesystem. Durability is verified for application/parser/model failures and tested local concurrency, not as a universal power-loss guarantee.
- A forced process termination can leave an unfinished `.part` file under `.staging`. The explicit reconciliation command removes only staging files older than the configured grace period and only after obtaining the same cross-process staging lease used by active writers. The lease is acquired before a staging file becomes visible, closing the create-versus-cleanup race.

## Contracts and schema

- `IntakeReceipt` is operational state, not a semantic memory node.
- `SourceItem` preserves source identity, scope, declared media type, provenance, digest, metadata and opaque payload reference.
- `ProcessingRun` remains the record of an actual parser/extractor attempt. M5 reserves its stable ID in the receipt but does not fabricate a run before processing starts.
- Neo4j changeset `m5-001-durable-intake-receipts` adds a unique intake ID constraint and a scope/status/received-time index. Additive changeset `m5-002-source-reference-index` adds the range index `source_payload_ref` on `SourceItem.payload_ref`.
- The migration guard requires the M5 constraint, both indexes, and both changesets in the expected ordered history. Postflight verifies expected indexes are online.
- Reconciliation checks the exact `payload_ref` through an indexed match and returns at most one matching source ID. This lets the database stop after the first reference is found.
- `SOURCE_STORE_ROOT` must point outside the repository. `SOURCE_STORE_MAX_BYTES` defaults to 100 MiB. The local `.env` remains untracked.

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
- Neo4j source/receipt transaction failure caused by an existing unique source ID.
- Reconciliation keeps referenced blobs, waits for the object-age and orphan-observation grace periods, and leaves source payloads and orphan markers unchanged in dry-run mode. Dry-run may create lock metadata needed to coordinate safely with active intake.
- Successful intake clears an orphan marker; torn, negative, or non-finite marker timestamps restart the grace period instead of allowing deletion.
- Stale staging cleanup waits for an active writer in a separate process; simulated staging-file creation failure releases its lock.
- The cleanup command previews by default and requires `--apply` for deletion.

### Expected and observed results

- Exact original bytes round-trip; digest and byte count remain stable.
- Each read request is bounded to 1 MiB; the configured size limit rejects excess bytes and removes staging data.
- A scope cannot use another scope's content reference; changed content fails closed.
- Identical retry for the same caller and request returns the original receipt; changed bytes, scope, media type, provenance or metadata are rejected; a different caller receives an independent identity.
- Replay detects when persisted source metadata no longer produces the request fingerprint stored on its receipt.
- Concurrent identical requests converge on one receipt/source identity.
- Failed source/receipt Neo4j transaction leaves no partial receipt.
- Migration checks confirm the local Neo4j version/target and expected ordered history; the M5 changeset applied and postflight found its constraint/index online.
- The follow-up migration dry run, Liquibase apply and postflight verified `source_payload_ref` is online. The integration test runs `EXPLAIN` for the exact lookup and requires a `NodeIndexSeek` plan operator.
- Reproducible local lookup benchmark: `python scripts/benchmark-source-reference-lookup.py --sizes 100 1000 5000 --lookups 50`. It creates uniquely prefixed disposable `SourceItem` nodes and removes those nodes in `finally`; the benchmark refuses to run unless the expected index is online and the query plan uses an index seek.
- On this Windows host with local Neo4j 5.26.34, the final observed median lookup times were 1.840 ms at 100 records, 1.708 ms at 1,000, and 1.942 ms at 5,000 (50 timed lookups at each size). These local results confirm the path runs and uses the index; they are not a general latency guarantee or evidence about larger or remote deployments.

### Results

- Full suite including local Neo4j integration after the indexed lookup work: **163 passed**.
- Ruff lint: passed.
- Ruff formatting check: passed.
- `uv lock --check`: passed; no dependency changes were needed.
- Liquibase migration validation, M5 apply, and postflight: passed.
- Migration dry run: passed before application.
- Reconciliation CLI default invocation and explicit dry run against local Neo4j and an empty temporary source store: passed; both reported zero candidates and made no source-store deletions. Help output confirms deletion requires `--apply`.
- Verification ran on Windows and exercised the Windows no-replace publication branch. The POSIX hard-link fallback was not executed in this Windows environment.

## Final audit result

The audit compared M5 with the accepted source-intake stages in P-04d, the M5 plan and criteria, the architecture diagram, and the research sources recorded in P-04d. The code follows Neo4j guidance that managed transaction callbacks can be retried and must be idempotent: the Neo4j callback contains deterministic database operations only, while filesystem work occurs outside it. The request-key/fingerprint contract follows the active IETF Internet-Draft, which remains a draft rather than a finalized RFC. Content-addressed write-once/read-many storage also appears in HashFS; that repository is an implementation example, not proof of this prototype's production durability. See [P-04d research notes](../../../27_p04d_ingestion_transactions_proposal.md), [Neo4j transaction guide](https://neo4j.com/docs/python-manual/current/transactions/), [IETF Idempotency-Key draft](https://datatracker.ietf.org/doc/html/draft-ietf-httpapi-idempotency-key-header-09), [Fault Tolerance via Idempotence (POPL 2013)](https://www.microsoft.com/en-us/research/wp-content/uploads/2016/02/popl38-ramalingam.pdf), [HashFS](https://github.com/dgilland/hashfs), [Microsoft MoveFileExW documentation](https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-movefileexw), and [Microsoft file caching guidance](https://learn.microsoft.com/en-us/windows/win32/fileio/file-caching).

The final recovery audit found and closed the three M5 gaps that had been left as later work: cross-store blob reconciliation, stale staging cleanup, and no-replace write-through publication on Windows. A follow-up audit found additional error-prevention gaps: a storage error during temporary-file creation could leave its lease held, running the cleanup command without flags could delete eligible files, and malformed marker timestamps needed a bounded recovery path. These are corrected and tested: lock setup releases on failure, the CLI previews by default and requires `--apply` for deletion, and malformed, negative, or non-finite timestamps restart the grace period. A test verifies a separate process cannot clean up a live writer's staging file. Cleanup remains operator-invoked, never automatic at service startup. It requires both the object-age grace and a separate full observation grace after an unreferenced object is first confirmed. Dry run does not alter source payloads or orphan markers, though it may create lock metadata needed to coordinate safely with intake. Intake and cleanup share cross-process locks, and a successful registration clears any old orphan marker. The source-reference lookup now has an additive Neo4j range index; its actual plan is checked as `NodeIndexSeek` and a repeatable local benchmark records median lookup time at increasing fixture sizes. Grace calculations use the host wall clock, so a large system-clock jump can shorten or extend the waiting time; the manual dry-run/apply flow and long default grace are the mitigations in this local prototype. No architecture decision changed. A universal power-loss durability guarantee remains unclaimed; the POSIX hard-link fallback was not exercised on this Windows host.

### Remaining limits and mitigations

- Grace periods use the host wall clock. A large clock jump can shorten or extend the wait. Keep reconciliation manual, inspect the dry-run output, and use a reliable system clock; a stronger distributed time/lease contract belongs with a distributed source-store backend.
- The current verification ran on Windows. The POSIX hard-link publication path and network filesystems were not exercised. Do not treat the local adapter or its file locks as multi-host coordination.
- Windows write-through publication improves the local publication boundary, but sudden power-loss recovery and persistence of every directory entry were not tested. Keep the storage claim limited to tested local behavior until crash/power-loss tests and the target filesystem's guarantees are evaluated.

Neo4j's [index configuration guidance](https://neo4j.com/docs/operations-manual/current/performance/index-configuration/) and [index usage documentation](https://neo4j.com/docs/cypher-manual/current/indexes/performance-indexes/using-indexes/) support indexing equality-looked-up properties and inspecting query plans. The M5 verification checks the actual `SourceItem.payload_ref` lookup rather than assuming the index will be selected.

## Files and canonical updates

Implementation: `prototype/src/memory_service/core/source_store.py`, `source_intake.py`, `source_reconciliation.py`, `neo4j_intake.py`, `prototype/scripts/reconcile-source-store.py`, and additions to `contracts.py` and `neo4j_storage.py`.

Verification and migration: unit/integration tests, `prototype/migrations/changelog.xml`, `prototype/scripts/migration_guard.py`, `prototype/scripts/benchmark-source-reference-lookup.py`, and `prototype/.env.example`.

The architecture diagram, P-04b storage layout, P-04d transaction proposal, implementation reference, README, and module plan now consistently distinguish `IntakeReceipt` from a parser `ProcessingRun`.

## Remaining module work

M6 creates actual parser attempts and routes inputs to family-specific parser adapters. M10 owns processing leases/fencing, final atomic memory materialization and outbox work. M11/M12 provide source discovery and source-only retrieval behavior. Later lifecycle work still owns memory-record archival/deletion, backup coordination, and production-grade distributed object storage; those are outside M5's local source-blob reconciliation.
