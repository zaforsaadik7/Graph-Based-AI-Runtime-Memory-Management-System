# P-09 Proposal: Reversible Memory Archival, Scoped Rollback, and Verified Deletion

**Milestone:** Prototype readiness, P-09  
**Status:** User-approved 2026-11-30; design complete and test-gated; not implemented.  
**Decision scope:** Specify archive eligibility and retrieval, restoration, correction rollback, explicit deletion, propagation to derived stores, audit records, and verification that removed data is no longer served or restored.  
**Preserved decisions:** A-16 requires auditable history and rollback, with reversible archival for eligible memories; age or low usefulness alone does not justify permanent deletion. A-17 permits permanent deletion only after an explicit user request or applicable retention-policy reason. P-04d governs atomic canonical mutations and durable outbox work; P-04e governs backups/restores and requires deletion replay; P-04f governs indexes; P-11 governs cache invalidation. P-09 specifies lifecycle semantics and coordinates these approved contracts rather than replacing them.

## 1. Recommendation

Use separate, explicit operations for **archive**, **restore**, **rollback**, and **delete**. Do not treat them as four names for “forget.” They have different purposes and reversibility:

- **Archive:** remove an eligible memory from the normal active retrieval pool while retaining it reversibly. Historical or explicit archive-search requests may still retrieve it under P-07's scope and time rules.
- **Restore:** return an archived memory to active status after authorization and source/dependency checks.
- **Rollback:** correct a specific mistaken write, consolidation, or identity change by applying a versioned compensating change. Keep an audit trail, but do not overwrite later independent changes.
- **Delete:** revoke retrieval immediately and purge the requested memory and its dependent copies from authoritative and derived stores, subject to the approved retention/backup rules. Deletion is not an ordinary rollback and must not be undone by rollback.

Use lifecycle metadata on authoritative records and sources, with a small state machine and idempotent events. Immediately fail closed on a deletion request; perform potentially long cleanup asynchronously; report the status accurately. No score, age, or retrieval frequency may trigger permanent deletion on its own.

## 2. Lifecycle states and allowed transitions

Proposed states and operations:

| State | Meaning | Normal retrieval behavior |
|---|---|---|
| `ACTIVE` | Authorized record that is not archived or deletion-revoked; this does not assert that its claim is true now | Eligible under P-07 query/time/scope checks |
| `ARCHIVED` | Retained but removed from ordinary active search | Excluded from ordinary current lookup; eligible for authorized historical or explicit archive search; never treated as deleted |
| `DELETE_PENDING` | Deletion request accepted and access revoked; dependency cleanup is in progress | Never returned to retrieval, cache, TERRA, or model context |
| `DELETED` | Required canonical and derived cleanup is verified; only permitted minimal audit/tombstone metadata remains | Never returned or re-created by replay/rollback |

Allowed state changes: `ACTIVE ↔ ARCHIVED`; `ACTIVE/ARCHIVED → DELETE_PENDING → DELETED`. Rollback is a versioned operation on an `ACTIVE` or `ARCHIVED` record, not a lifecycle state. `DELETE_PENDING` and `DELETED` cannot be restored through ordinary archive restore or rollback. If a deletion request is later determined to be invalid, require a separately authorized, audited recovery procedure; never silently clear the deletion marker.

Lifecycle state is separate from temporal/version status. `UPDATES` may make an earlier claim no longer selectable for a `CURRENT` query, but that version can remain `ACTIVE` and available to an authorized historical query if its valid time supports the request. Do not encode temporal supersession as a P-09 lifecycle value. `AS_OF` means what was true at time T (valid time); a distinct “what had the system recorded by T?” query is not part of the currently approved P-07 intent set.

## 3. Archive and restore policy

### 3.1 Archive eligibility

For the prototype, recommend a **logical archive in the approved Neo4j store**: set lifecycle state and filter it from ordinary active retrieval, while retaining the same stable IDs and provenance. This supports reversible lifecycle and may reduce active retrieval noise, but it does **not** by itself reduce disk usage because the archived records and indexes remain stored. Keep the archive adapter capable of a separate cold tier if P-04g capacity measurements show a production need; do not claim storage savings or introduce another store without measured justification. If records move to a separate archive tier, verify source/path links and historical-query recall across the tier boundary.

Archive only when a defined operational reason exists, such as a validated duplicate or consolidation, an explicitly superseded projection that remains useful for historical questions, or a measured active-set/search constraint. P-08 usefulness may be a supporting signal, never the sole eligibility rule. Preserve source-backed versions, provenance, valid/recorded times, graph IDs, and `UPDATES`/`EXTENDS` meaning.

Before archiving, check whether the record is the sole support for a known fact, a required member of a multi-hop path, a current preference/state, or a referenced cache/summary. If dependencies cannot be identified confidently, do not archive automatically; retain it active or hold it for review. Archive should be independently reversible, and the archived record remains available for “what was true then?” requests when P-07 permits it.

### 3.2 Restore behavior

Restore by stable record/version ID where possible. A semantic request such as “bring back the version from before the last update” must resolve to one unambiguous version; otherwise ask for clarification. Validate caller scope, deletion status, source availability, schema compatibility, and identity/version relationships before reactivation. Restore only the chosen memory state and its necessary projections; do not re-enable unrelated archived records.

After restore, update the authoritative lifecycle/version marker in a short P-04d transaction and emit idempotent events for affected directory/index/cache projections. P-11's authoritative freshness checks remain the immediate correctness gate; asynchronous cleanup/rebuild may follow. Do not expose a restored record until scope and required source links validate.

## 4. Rollback and correction policy

### 4.1 Targeted, provenance-preserving correction

Prefer a **targeted compensating change** over restoring the entire graph snapshot. The operation identifies the bad write or change, its prior version, affected derived records/projections, reason, actor, and operation ID. Preserve the before/after audit metadata while making the corrected version active. The old version remains available for audit or historical questions unless deletion was explicitly requested.

For a graph identity merge/split, bad extraction, or consolidation, use the existing P-06.3 correction and P-12 maintenance handoffs: calculate an impact manifest, reassign only source-backed records whose complete affected set is known, repair only dependent views, and leave uncertain records unresolved or quarantined. Avoid reverting unrelated updates that happened after the error.

### 4.2 Rollback is not deletion or external undo

Rollback restores memory-state behavior; it cannot reverse an external transaction, a message already sent, or an action in another service. Any future agent-action rollback is outside this prototype and remains in the required post-prototype agent extension. If memory state is restored from a P-04e database backup, rotate/validate cache and index generations and replay every later deletion/forget event before making the service available.

An explicit deletion always takes precedence over an earlier snapshot or rollback target. A rollback must consult the deletion ledger and must never reintroduce a deleted source, claim, derived summary, embedding, or cache copy.

## 5. Explicit deletion procedure

### 5.1 Request, scope, and impact

Deletion is allowed only after the caller is authorized for the requested scope under P-10's access policy. P-09 does not define the shared API or general authorization model. If request wording, target identity, or scope is ambiguous, clarify before destructive work. For a broad request, prepare a dry-run impact summary showing counts and categories (source items, interpretations, graph links/projections, derived summaries, caches, indexes, and backup status) without redisplaying sensitive content.

Support separately scoped targets: one fact/claim, one source item or conversation, one entity within a scope, one graph/scope, or the caller's full authorized memory scope. Resolve natural-language “forget this fact” as removal of the fact from all memory representations in the authorized scope, including derived claims/summaries, source-searchable passages, caches, and indexes. If only a derived claim is removed while its source text remains searchable, say that the underlying information is still stored; do not report that it has been forgotten. Redact a specific source span only when source structure and provenance make the operation safe; otherwise remove the whole source item from memory or ask which operation the user intends.

Distinguish **forget existing copies** from **do not store this again**. Recommend that a deletion request removes the existing copies; new, independently supplied information may be considered by the normal P-06 write-admission policy later. If the user explicitly asks that a fact not be stored again, create a separate scoped suppression rule. Prefer stable source/record identifiers; a semantic suppression rule may itself preserve sensitive meaning, so it requires explicit confirmation, minimal representation, and a disclosed retention boundary. P-12 replay and ingestion retries must honor active suppression rules. Do not silently create permanent concept-level suppression from a one-time deletion.

Do not cascade by a name alone across scopes. Exact IDs and known provenance permit automatic closure. Fuzzy semantic duplicates or descendants without reliable lineage should be shown as a non-content impact count/list for confirmation or kept quarantined and reported as incomplete; do not silently delete unrelated memories. If a record is shared across scopes and P-10 does not yet establish who may remove it, fail closed and request an authorized scope decision.

### 5.2 Revoke first, then purge

1. Validate the target and scope; create a stable deletion operation ID and dependency/impact manifest.
2. In a short P-04d Neo4j transaction, mark the target `DELETE_PENDING`/tombstoned, increment affected P-11 dependency generations, and enqueue a content-free, idempotent outbox event. This commit is the **revocation point**: every read path must stop returning the target immediately, before background cleanup completes.
3. Propagate deletion to the full tracked dependency closure: semantic graph projections and edges supported only by the deleted source; extracted claims/events and summaries; source-searchable text or identified spans; exact/near-duplicate representations in the authorized scope; embedding/vector and lexical indexes; directory-card fields; P-08 feedback/events; P-11 caches; pending P-04d jobs and logs; and source/blob storage. Record cleanup acknowledgments by store and record/version ID.
4. Respect the requested deletion target. For a **source-item deletion**, a claim may remain only if independent surviving sources still support it and its provenance is rebuilt without the deleted source. For a **fact-level forget request**, remove all known representations of that fact in the authorized memory scope even if there are other supporting sources. If support, match coverage, or dependency closure is uncertain, quarantine the candidate from retrieval and report that cleanup is incomplete rather than leaving a possibly tainted copy active.
5. Purge or invalidate any retained response, prompt, or diagnostic log under system control that contains the deleted content. Keep only the minimum non-content audit/tombstone metadata required to prevent resurrection and prove operation status. Third-party provider retention is outside P-09 unless the service has an approved deletion interface; do not promise its removal.
6. Mark `DELETED` only after required stores and indexes acknowledge removal and a verification pass finds no active reference. If a store is unavailable, the record remains inaccessible in `DELETE_PENDING`; report partial completion rather than claiming success.

### 5.3 Backups, audit, and completion status

P-04e already requires a separately recoverable deletion/forget ledger and replay after any restore. P-09 must define deletion events so that every eligible backup restore replays events newer than its cutoff before service exposure. If the ledger is missing or cannot be reconciled, keep the restored service offline.

Distinguish **not retrievable now** from **physical deletion complete everywhere**. An immutable backup may contain a pre-deletion copy until its approved retention period expires or a supported erasure method removes it. Do not report complete physical erasure while such a copy remains. The exact backup-retention duration and any cryptographic-erasure policy remain explicit operational settings coordinated with P-04e; P-09 must expose their effect in deletion status.

Audit records should contain operation ID, pseudonymous scope/target identifiers, operation type, authorization/result, timestamps, dependency counts, per-store completion, and failure/retry status. Avoid retaining deleted text, embeddings, summaries, full prompts, or a content hash that could itself identify sensitive data. Audit retention must not become an undeclared content archive.

## 6. Failure cases and mitigations

| Failure case | Mitigation and observable signal | Residual limitation |
|---|---|---|
| User says “forget this” but the target is ambiguous | Show a minimal target confirmation/impact preview; require clear scope before deletion | User may not know which stored interpretation corresponds to the phrase |
| Similar names or fuzzy duplicate matching cause over-deletion | Resolve exact targets by stable IDs/scope; only follow known provenance automatically; ask confirmation for fuzzy/unlinked candidates; keep uncertain candidates quarantined and report incomplete | Semantic matching can miss copies or include unrelated facts |
| Archived content is mistaken for deleted content | Separate lifecycle states and response/status wording; archive remains retained and recoverable | Archive is still stored data and can be returned by an allowed historical path |
| Age/low P-08 score triggers destructive pruning | Never allow age/usefulness alone to cause permanent deletion; archive requires a reversible, explicit eligibility rule | Poorly designed eligibility signals may still over-archive |
| Archive breaks a graph path, current answer, or evidence lineage | Dependency preflight; preserve authoritative records; run path/source integrity checks; defer uncertain cases | Incomplete dependency mapping can hide an affected consumer |
| Restore reactivates the wrong version or outdated scope | Stable version IDs; explicit time/scope checks; clarify ambiguous semantic rollback requests | User descriptions may not map cleanly to one version |
| Rollback erases later independent updates | Targeted compensating operations with an impact manifest; detect version conflicts; do not restore whole graph by default | Complex overlapping changes may require manual resolution |
| Rollback or backup restore resurrects explicitly deleted data | Deletion ledger/tombstone has precedence; replay before service start; fail closed if ledger coverage is uncertain | Ledger loss can delay recovery; backup retention can delay physical erasure |
| Derived summaries/claims retain parts of deleted information | Follow provenance closure; rebuild from surviving sources only; quarantine when lineage is incomplete; behavioral post-deletion probes | Untracked or semantic derivations may evade structural closure |
| User asks to forget a fact but its source passage remains searchable | Treat fact-level forget as deleting all memory-retrievable copies; redact a safe span or remove the source from memory; clarify if only the derived entry should be removed | A source outside the system's control or a third-party transcript may remain outside the deletion boundary |
| Duplicate or paraphrased copies exist without recorded lineage | Search the authorized scope for exact and likely semantic copies; use dependency/source evidence to decide; keep uncertain matches quarantined or disclose incomplete cleanup | Semantic duplicate discovery cannot prove that every paraphrase was found |
| Shared fact has both deleted and surviving independent sources | Revalidate from surviving provenance and remove deleted-source contribution; preserve only if independently supported | Evidence independence can be difficult to establish automatically |
| Cache/index still returns deleted content | Immediate authoritative lifecycle/generation checks; P-04d idempotent cleanup events; P-04f rebuild/reconcile; P-11 read-time checks | External stores may be unavailable or lag; keep item revoked while cleanup is pending |
| Worker retries or processes deletion out of order | Stable operation/event IDs, monotonic lifecycle version, idempotent purge, stale-worker fencing | A buggy adapter may violate idempotency and require reconciliation |
| Delete races with retrieval or TERRA prompt construction | Revalidate deletion generation/status immediately before evidence packaging; discard/restart if changed before the P-07 consistency point | A deletion after evidence has already been sent cannot retract that completed response |
| Delete races with P-12 background consolidation or new ingestion | Fence source/version and deletion epoch; block derived writes from deleted lineage; recheck before commit | Untracked worker state can delay closure; test crash/restart behavior |
| Deleted information is re-ingested from a later conversation or source replay | Distinguish one-time deletion from explicit future suppression; make P-04d retries idempotent and P-12 respect scoped suppression; evaluate both modes | Paraphrased reintroductions may not match a source-ID-only suppression rule |
| Delete audit log, prompt log, or retry queue preserves sensitive content | Content-free audit/outbox schema, purge prompt/response diagnostics under system control, minimize pseudonymous IDs, and keep provider-boundary limitations explicit | Operational metadata may still be sensitive; external provider copies may be outside system control |
| External immutable backup cannot remove one item immediately | State “revoked from service; backup expiry pending”; replay ledger on restore; honor P-04e retention/erasure settings | Physical copies may remain until approved backup expiry |
| Partial purge is reported as complete | Per-store acknowledgment manifest; mark `DELETED` only after required verification; expose pending/error state | A hidden replica or unenumerated external index may be undiscovered |

## 7. Evaluation and verification plan

Use synthetic records, synthetic secrets, and controlled graph fixtures; do not put real sensitive user content into deletion tests. Evaluate each operation separately and in the integrated storage/retrieval path:

1. **Archive/restore correctness:** active versus archived retrieval behavior; exact historical lookup; restore the correct version; verify source IDs, path relations, temporal metadata, directory/index/cache refresh, and no unrelated records change.
2. **Rollback correctness:** inject a known bad write/update/merge, apply targeted compensation after later unrelated writes, and verify the corrected current state, preserved history, unchanged unrelated records, and consistent derived views.
3. **Deletion closure:** after deleting a fact or source, inspect authoritative graph data, graph projections, lexical/vector indexes, directory cards, P-08 metadata, caches, outbox queues, prompt/diagnostic logs under our control, source-searchable passages/blobs, near-duplicate candidates, and dependent summaries for surviving content or references. Include the specific case where a claim is deleted but the original conversation remains searchable.
4. **Behavioral post-deletion audit:** compare an exposed-then-deleted synthetic-secret agent with a matched never-exposed control; test direct recall, paraphrased recall, reconstruction from surviving components, summaries, fresh sessions, and attempts to write the secret back. Keep the response parser/interface fixed and score retrieval, disclosure, reinsertion, and later recall separately.
5. **Restore non-resurrection:** restore a backup older than a deletion, replay the deletion ledger, rebuild derived views, and prove the deleted item and known derived copies are not searchable before service reopens. Test missing ledger, partial index, and worker crash cases; missing proof must fail closed. Report backup-held copies separately until approved expiry/erasure completes.
6. **Concurrency and failures:** race archive/restore/delete with ingestion, P-12 consolidation, P-07 retrieval, cache reads, and index workers; duplicate/reorder events and crash workers between side effect and acknowledgment; verify idempotent recovery.
7. **Metrics:** revocation latency; purge completion latency by store; percentage of dependency closure verified; residual retrieval/disclosure and reinsertion rate; false-positive deletion/over-deletion; archive recall and restore fidelity; rollback collateral changes; stale-index/cache hits; recovery time; active-search candidate/latency change from logical archive; actual bytes reclaimed only if a physical cold tier is tested; and operational token/call/latency/storage costs.

Required pass behavior: a target is inaccessible immediately after the authoritative revocation commit; no response claims full completion while dependent copies or backup retention remain unresolved; after verified completion and after restore, the deleted content is not retrievable through tracked stores; and archive/rollback preserve non-target history. These are test criteria, not claims that deletion eliminates model-parameter training knowledge or all untracked external copies.

## 8. Research basis and what we adopt

- **ChronoMem: Version Control and Semantic Rollback for Large Language Model Agent Memory** (2026 preprint) uses versioned whole-memory snapshots and semantic version selection, and evaluates behavior after exposure to later state. We adopt inspectable history and post-exposure rollback evaluation as concepts, but recommend targeted compensating changes for this graph to avoid reverting unrelated concurrent changes. ChronoMem explicitly excludes undoing arbitrary external side effects. The paper describes an open-source ADK integration, but a project repository URL was not verifiable in this review. [Paper](https://arxiv.org/abs/2607.27773).
- **AfterDeleteBench: Auditing Post-Deletion Information Persistence in LLM Agents** (2026 preprint) shows why deleting an original record is not enough when derived summaries or components can still reveal it; it distinguishes disclosure, write-back, and later recall. We adopt provenance-closure checks and paired behavioral audits, while noting its controlled synthetic harness does not establish behavior for every production memory system. Its authors state the code will be released after acceptance; no public repository was found during this review. [Paper](https://arxiv.org/abs/2610.31366).
- **Letta MemFS** commits memory edits to a Git-backed repository, providing version history and conflict resolution. This is a useful implementation reference for inspectability and history, but a file projection is not our canonical graph store and Git history alone does not implement authorized data deletion across indexes, caches, blobs, and backups. [Documentation/repository](https://github.com/letta-ai/letta-docs-md/blob/main/concepts/memfs/index.md), [Letta context repositories](https://www.letta.com/blog/context-repositories/).
- **Mem0 OSS memory APIs** expose scoped single-item, collection, and entity-cascade deletion operations, illustrating the need for distinct deletion targets and scope-aware commands. Their API surface does not by itself demonstrate complete purge across every derived copy or restore source; P-09 requires end-to-end verification. [REST API documentation](https://github.com/mem0ai/mem0/blob/main/docs/open-source/features/rest-api.mdx), [CLI delete reference](https://github.com/mem0ai/mem0/blob/main/skills/mem0-cli/references/command-reference.md).
- **Approved internal P-04e and P-11 proposals** already define deletion-ledger replay after restore, derived-index reconciliation, authoritative cache freshness checks, and fail-closed behavior. P-09 adopts those contracts and specifies the lifecycle semantics that were left open; it does not duplicate or change their implementation plans. [P-04 decisions](24_p04_remaining_decisions_proposal.md), [P-11 cache contract](28_p11_cache_contract_proposal.md).

## 9. Remaining dependencies and boundaries

- **P-10 authorization** must define which caller can delete a record/entity/graph/scope, especially for shared memories. P-09 fails closed when the authorized scope is unclear.
- **P-04d/P-04e/P-04f** supply atomic status/outbox writes, backup manifests and recovery, and index handling. Their implementation checks remain outstanding.
- **P-11** supplies cache dependency/version checks; **P-12** must honor deletion fences before committing derived summaries; **P-08** feedback must not surface deleted IDs or preserve deleted content.
- Exact archive thresholds, backup-retention periods, cryptographic erasure feasibility, and deletion SLA depend on prototype measurements and the deployment's approved retention policy. P-09 does not invent a legal retention rule.
- P-09 governs external memory records, not facts learned in fixed model parameters, prior messages already delivered, arbitrary third-party state, or external actions. Those require separate controls and should not be described as erased by deleting graph memory.

## 10. Decision and remaining calibration

The user approved P-09 on 2026-11-30: separate archive/restore/rollback/delete operations; same-store logical archive for the prototype (with no claim of disk savings) and a measured-capacity condition for a future cold tier; archive's historical retrieval behavior; targeted provenance-preserving rollback; immediate revocation followed by verified cascading purge; separate existing-copy deletion and explicit future no-store suppression; confirmation/quarantine for uncertain duplicate matches; deletion precedence over restore/rollback; non-content audit records; backup-retention disclosure and deletion-ledger replay; dependency handling for summaries/indexes/caches; failure mitigations; and archive, rollback, deletion, restore, re-ingestion, concurrency, and behavioral verification scenarios.

P-09 is approved and test-gated. Exact archive eligibility thresholds, backup expiry/erasure settings, deployment-specific authorization configuration, and operational completion targets remain calibration/implementation settings. P-09 coordinates with, but does not alter, the approved P-04/P-11 contracts. Implementation and deletion/restore drills remain outstanding.
