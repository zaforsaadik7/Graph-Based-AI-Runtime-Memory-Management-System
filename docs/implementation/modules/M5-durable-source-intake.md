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
- Neo4j and the local file store do not share a transaction. If the blob is published but receipt commit fails, an unreferenced blob may remain. M5 leaves it in place rather than risking deletion after an uncertain commit. A grace period, reference scan, and safe cleanup belong to later reconciliation/lifecycle work.
- The local file adapter is single-host prototype storage. The `SourceStore` protocol allows replacement; this implementation is not a multi-host object store.
- Publication uses hard links and therefore requires a filesystem that supports them. The current tested environment supports the operation; an unsupported filesystem fails the intake before Neo4j registration.
- The adapter flushes staged file contents, but M5 has not tested recovery after sudden host power loss or guaranteed persistence of directory-entry metadata. Durability is verified for application/parser/model failures in the local test environment, not as a power-loss guarantee.
- A forced process termination can leave an unfinished `.part` file under `.staging`. Ordinary exceptions remove partial staging files; there is no automatic stale-file sweeper yet. Later reconciliation should remove only old, inactive staging files after a safety delay.

## Contracts and schema

- `IntakeReceipt` is operational state, not a semantic memory node.
- `SourceItem` preserves source identity, scope, declared media type, provenance, digest, metadata and opaque payload reference.
- `ProcessingRun` remains the record of an actual parser/extractor attempt. M5 reserves its stable ID in the receipt but does not fabricate a run before processing starts.
- Neo4j changeset `m5-001-durable-intake-receipts` adds a unique intake ID constraint and a scope/status/received-time index.
- The migration guard now requires the M5 constraint, index and changeset in the expected ordered history.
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

### Expected and observed results

- Exact original bytes round-trip; digest and byte count remain stable.
- Each read request is bounded to 1 MiB; the configured size limit rejects excess bytes and removes staging data.
- A scope cannot use another scope's content reference; changed content fails closed.
- Identical retry for the same caller and request returns the original receipt; changed bytes, scope, media type, provenance or metadata are rejected; a different caller receives an independent identity.
- Replay detects when persisted source metadata no longer produces the request fingerprint stored on its receipt.
- Concurrent identical requests converge on one receipt/source identity.
- Failed source/receipt Neo4j transaction leaves no partial receipt.
- Migration checks confirm the local Neo4j version/target and expected ordered history; the M5 changeset applied and postflight found its constraint/index online.

### Results

- Full suite including local Neo4j integration after final audit corrections: **151 passed**.
- Ruff lint: passed.
- Ruff formatting check: passed.
- `uv lock --check`: passed; no dependency changes were needed.
- Liquibase migration validation, M5 apply, and postflight: passed.
- Migration dry run: passed before application.

## Final audit result

The audit compared M5 with the accepted source-intake stages in P-04d, the M5 plan and criteria, the architecture diagram, and the research sources recorded in P-04d. The code follows Neo4j guidance that managed transaction callbacks can be retried and must be idempotent: the Neo4j callback contains deterministic database operations only, while filesystem work occurs outside it. The request-key/fingerprint contract follows the active IETF Internet-Draft, which remains a draft rather than a finalized RFC. Content-addressed write-once/read-many storage also appears in HashFS; that repository is an implementation example, not proof of this prototype's production durability. See [P-04d research notes](../../../27_p04d_ingestion_transactions_proposal.md), [Neo4j transaction guide](https://neo4j.com/docs/python-manual/current/transactions/), [IETF Idempotency-Key draft](https://datatracker.ietf.org/doc/html/draft-ietf-httpapi-idempotency-key-header-09), [Fault Tolerance via Idempotence (POPL 2013)](https://www.microsoft.com/en-us/research/wp-content/uploads/2016/02/popl38-ramalingam.pdf), [HashFS](https://github.com/dgilland/hashfs), and [Microsoft hard-link documentation](https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-createhardlinkw).

The audit found two gaps and closed them: media-type/provenance conflicts were fingerprinted but lacked direct tests, and replay verification did not recompute stored source metadata against the receipt fingerprint. Both now have implementation/test coverage. No architecture decision changed. Power-loss durability, stale staging cleanup, and cross-store orphan cleanup remain explicit limits and must be mitigated before a production durability claim.

## Files and canonical updates

Implementation: `prototype/src/memory_service/core/source_store.py`, `source_intake.py`, `neo4j_intake.py`, and additions to `contracts.py` and `neo4j_storage.py`.

Verification and migration: unit/integration tests, `prototype/migrations/changelog.xml`, `prototype/scripts/migration_guard.py`, and `prototype/.env.example`.

The architecture diagram, P-04b storage layout, P-04d transaction proposal, implementation reference, README, and module plan now consistently distinguish `IntakeReceipt` from a parser `ProcessingRun`.

## Remaining module work

M6 creates actual parser attempts and routes inputs to family-specific parser adapters. M10 owns processing leases/fencing, final atomic memory materialization and outbox work. M11/M12 provide source discovery and source-only retrieval behavior. Later lifecycle work must implement safe cross-store orphan reconciliation and deletion. These are recorded boundaries, not completed M5 behavior.
