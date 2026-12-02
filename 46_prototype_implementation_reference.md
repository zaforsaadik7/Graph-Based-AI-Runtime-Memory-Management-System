# Prototype Implementation Reference

**Purpose:** One reviewable handoff describing the architecture and implementation decisions approved to date, the corrections made during the planning audit, the remaining implementation choices, and the order in which the prototype should be built.

**As of:** 2026-12-02 (Asia/Dhaka)  
**Status:** Review copy for the user's approval before prototype coding.  
**Implementation status:** Not started. The planning audit is complete; no implementation or benchmark result is implied by this document.  
**Implementation workflow rules:** [`47_prototype_implementation_working_rules.md`](47_prototype_implementation_working_rules.md)  
**Controlling architecture:** [`06_main_architecture.md`](06_main_architecture.md)  
**Controlling decision history:** [`07_prototype_readiness_decision_log.md`](07_prototype_readiness_decision_log.md)

> This is a consolidated guide, not a replacement for the detailed approved proposals linked throughout. If this guide and a detailed approved proposal appear to differ, use the authority order in Section 2 and record the discrepancy before changing code. This guide is intended to make the decisions easy to inspect in one place; the detailed proposals remain the source for full failure-mode tables, test cases, and technical references.

## 1. What we are building

We are planning a **domain-general, conversation-driven graph memory service for one or more LLMs**. It preserves incoming source material, creates typed memory records when supported, projects meaningful relationships into logical graphs, routes each query through a searchable graph directory, retrieves bounded source-backed evidence, and hands that evidence to TERRA for answer generation and LLM grading.

The system is meant to investigate whether this design improves long-term conversational memory retrieval, evidence quality, context use, and total cost under controlled evaluation. The end-to-end architecture is **not yet implemented or experimentally validated**; M1–M5 are implementation foundations and M6 is next. No performance advantage, novelty claim, or Q1 publication outcome is guaranteed.

Runtime memory is created from conversations and other permitted inputs. A judicial corpus is **not** a runtime dependency. Public datasets are evaluation workloads only. The current prototype is not a full action-taking-agent memory system; the required agent extension is scheduled after the prototype experiments.

## 2. How to read decisions and resolve conflicts

### 2.1 Authority order

1. The latest explicit user instruction, correction, or approval that applies to the choice.
2. The corresponding entry in the decision log, after checking it reflects that instruction.
3. The latest detailed proposal explicitly approved for that component, including approved amendments.
4. The main architecture synthesis, which should reflect the approvals but can lag behind them.
5. Research notes, unapproved proposals, old pilots, diagrams, PDFs, and sample data are supporting context; they do not independently approve a design or establish performance.

When evidence is unclear, record the conflict and stop before making a change that would alter an approved decision. Never silently omit, replace, or downgrade a confirmed component.

### 2.2 Status meanings used here

- **Approved / accepted:** the user approved the design choice. Implementation can still remain.
- **Confirmed:** an explicit constraint to preserve.
- **Test-gated:** included in the design, but disabled or shadow-only until its specified test gates pass.
- **Conditional:** used only if the stated condition is met and, where specified, the user approves it.
- **Open implementation choice:** a technical parameter, provider, version, or threshold that the approved design deliberately leaves for implementation or calibration.
- **Implemented / verified:** code or behavior was actually built and checked. No such status is claimed in this document.

## 3. Complete system flow

The system has four connected flows: source intake and graph construction; query and answer; background/cache maintenance; and offline evaluation. The complete diagrams are in [`06_main_architecture.md`](06_main_architecture.md). This section spells out the same flow in implementation order.

### 3.1 Intake, extraction, graph construction, and lifecycle

1. **Receive an input.** Inputs may include conversation turns, uploads, structured records, tool/API records, and other permitted sources. The runtime is domain-general.
2. **Authenticate and establish scope.** The shared memory service derives caller identity and effective authorized scope from trusted server-side identity. Scope is never trusted from prompt text or a model-generated graph choice.
3. **Preserve and register the original.** Store immutable source bytes or an immutable payload reference, then atomically create the `SourceItem` metadata and a separate operational `IntakeReceipt` in `RECEIVED` before expensive parser/model work. The receipt binds the request key to the trusted caller and request fingerprint and reserves stable source/run IDs. A parser/extractor `ProcessingRun` is created only when that attempt actually starts; it is not the intake receipt.
4. **Classify and route the input.** Detect/confirm the input family using content and safe metadata. Dispatch to the best validated parser/extractor for that family. Candidate tools are compared by family; an ensemble is allowed only when measured gains justify its added cost and complexity.
5. **Record the processing attempt.** A separate processing-run record captures adapter/model and configuration versions, start/end times, state, warnings, output IDs, and source-mapped locators. Reprocessing creates a new run and does not overwrite the source or prior run.
6. **Preserve partial or unsupported input honestly.** A failed, unsupported, corrupt, unsafe-to-process, or uninterpretable source remains source-only or a `GenericRecord` when policy permits. Record exact status and limits. Do not invent facts or semantic graph edges. For example, a zero-page/corrupt PDF is a parse failure, not a successful empty document; unrelated conversation text can still proceed.
7. **Extract candidate interpretations.** An LLM may propose entities, typed facts/claims, events, preferences, goals/plans, relations, qualifiers, and time from parser output with source locators. Extraction is provider-neutral. The extractor does not resolve identity, make final admission decisions, choose authorization scope, create graph edges, or write directly to Neo4j.
8. **Validate schemas and relation proposals.** Use immutable/versioned record schemas and a separately versioned relation registry. Normalize only exact approved aliases. LLM-proposed new predicates do not authorize themselves. Uncertain/new predicates remain pending; no unapproved model string becomes a Cypher label or relationship type. Validate structure, references, source support, scope, time, and registry version.
9. **Resolve entity identity cautiously.** Try stable IDs, then approved aliases, then contextual candidate matching. LLM comparison may help only against source evidence and available context. Merge only when evidence meets the calibrated rule. Otherwise preserve separate mentions, hold for review, or abstain. These checks reduce identity errors; they cannot guarantee none.
10. **Apply write admission.** Decide whether each candidate is worth promoting to semantic memory, should be linked as added evidence to an existing memory, should be held for later resolution, or should remain source-only. A rejected/uncertain candidate does not become an accepted graph fact. Exact thresholds are calibrated under the approved evaluation plan.
11. **Commit accepted memory atomically.** Store source-linked typed records and meaningful semantic projections, preserve version/history links, update the graph directory, and persist required outbox events in the approved transaction boundary.
12. **Maintain the directory and indexes.** Update the graph-directory card/version with accepted mutations. Native Neo4j indexes are maintained by Neo4j; external/deferred indexes are handled through versioned, idempotent outbox consumers and reconciliation.
13. **Record history and usefulness.** Keep source evidence, record versions, and audit history. After retrieval, usefulness feedback may affect future ranking only; it cannot change truth, graph relationships, admission, or retention.
14. **Apply lifecycle separately.** Eligible memories may be archived reversibly. Targeted rollback can restore a previous supported version. Permanent deletion follows explicit request or applicable retention policy and must cover derived copies and indexes. Low use or age alone never means permanent deletion.

### 3.2 Query, directory-first retrieval, TERRA, and answer

1. Authenticate the caller and derive the effective authorized scopes. Fail closed if identity or scope is unclear.
2. Parse the query for entity names/unique identifiers, requested relation or answer type, and current/as-of/historical/interval time intent.
3. **Consult the graph dictionary/directory first**, filtered to the caller's authorized scope. The directory is mandatory and has not been removed or replaced. It stores routing information such as graph/scope IDs, topic label/summary, key entity IDs/names/aliases, relation/topic labels, time coverage, lifecycle state, and version marker.
4. Select one or more candidate logical graphs using explicit identifiers/names, topic/time signals, and lexical/semantic ranking. The current provisional candidate cap is three; if evidence is insufficient, expand in a bounded way or ask for clarification/abstain. Numeric thresholds are calibration choices.
5. Check the optional evidence cache only after authorization and directory selection. A valid cache contains a source/version-linked **evidence package**, not a final answer. Recheck current scope, query/time intent, coverage, dependencies, source versions, and relevant generation markers. Any stale, unavailable, uncertain, disabled, or failed check is a live-retrieval miss. TTL is a backup refresh mechanism, not the primary freshness guarantee.
6. If no valid cache evidence is available, the memory provider searches starting nodes in the selected graph(s) using identifier, lexical, semantic, and approved exact-match signals. It validates candidate scope and graph identity again after index retrieval.
7. Traverse only query-relevant meaningful semantic, `UPDATES`, and `EXTENDS` links. Apply typed edge policies and explicit depth, node, evidence, token, latency, and scope bounds. Optional related-memory retrieval is allowed under these limits. Do not load the whole memory graph into the LLM.
8. Select current or historical records according to valid-time intent while retaining recorded time and previous versions. Ranking may use query fit, path relevance, requested time, source support, and usefulness, while protecting rare candidates. RRF/PPR and similar algorithms are experiment candidates, not fixed winners.
9. Package compact evidence with record/source IDs, dates, relation paths, relevant qualifiers, and expandable original passages. Keep provenance resolvable end to end.
10. The TERRA adapter can request bounded evidence expansion. **The memory provider executes graph/directory retrieval**; TERRA does not bypass it or own graph search.
11. TERRA generates the answer from the supplied, authorized evidence. A query-time inference is marked as derived and retains its supporting evidence; it is not silently stored as an observed fact.
12. TERRA's grader checks source support, citations, and current/historical time fit. There is no separate second contradiction checker in the approved architecture. Deterministic checks also validate citation IDs, scope, record/version freshness, and allowed time behavior as specified by P-13.
13. If evidence is insufficient, request bounded additional retrieval, revise, or abstain. Revalidate authorization before returning a grounded answer with evidence and uncertainty.
14. A subsequent memory-worthy user turn goes back through normal intake, validation, admission, and transaction rules.

**GraphRAG boundary:** GraphRAG is only a last-resort candidate if a scoped TERRA adapter attempt is documented as infeasible. Then compare the fallback and obtain separate approval. It is not automatically substituted or the normal retrieval path.

### 3.3 Background review and recurring-query cache

These are distinct, optional components with independent test gates:

- **P-12 background consolidation:** after committed source/record changes, a non-blocking worker reviews a bounded history range and proposes source-linked summaries/experience observations. It preserves the original records, labels direct content versus multi-record interpretation, validates source versions/scope/time/schema, and routes the candidate through normal entity resolution, admission, and transaction/outbox. It cannot write graph state directly or interrupt the active conversation.
- **P-11 recurring-query evidence cache:** populated only from successful, sufficiently complete live retrieval. It stores evidence packages, not generated answers. Every reuse rechecks authorization, directory choice, question/time intent, dependencies, coverage, and versions; any doubt falls back to live P-07 retrieval. TERRA generation and grading still run after a cache hit.
- Test each module alone against the core, and then test their interaction only if both are proposed for activation. Until the relevant gates pass, keep the module disabled or shadow-only. A summary/cache must obey P-09 deletion, archive, and restoration rules.

### 3.4 Maintenance, deletion, and restoration

- **Archive:** reversible same-store logical archive for the prototype; reduces active retrieval clutter but does not reclaim disk space. Aged or low-use memories are not automatically erased. Cold storage is not selected unless measured capacity needs justify it.
- **Rollback/correction:** targeted, provenance-preserving correction; keep source and old version. Rollback is not a deletion and cannot undo an answer already delivered to an external recipient.
- **Deletion:** authorize the request and determine dependency closure; immediately mark/revoke the target so no read, cache, model handoff, or retry can serve it; then purge source/records/graph projections/directory/index/cache/jobs as required, tracking acknowledgements. Mark fully deleted only after required purge checks pass. If cleanup is incomplete, remain inaccessible and show pending/partial status. Do not fuzzy-delete uncertain matches without review.
- **Backup/restore:** restore into isolation, replay deletion/suppression ledger before serving, reconcile indexes/caches/outbox and authorization state, verify integrity, then expose service. Missing/unreconciled deletion state fails closed. Community prototype uses offline backup/dump and linked source/manifest backups; production-capable online backups and separate protected copies are preserved in the approved recovery design. Recovery targets remain provisional until measured.
- **Future no-store suppression:** separate, explicitly requested policy, not the same as deleting current copies. It must be honored by retries and background jobs and kept minimal. Third-party copies or messages already sent cannot be erased by the memory service.

## 4. Approved record and graph model

### 4.1 Three layers: source, typed interpretation, graph projection

**Layer A — immutable source item.** Every accepted input gets a source envelope before interpretation. Minimum fields: stable `source_id`; required `scope_id`; exactly one of inline `payload` or durable `payload_ref`; `declared_media_type` (`unknown` is valid); service `recorded_at`; provenance/origin; digest plus hash algorithm when bytes can be read; optional extensible source metadata; optional parent/container locator; optional `supersedes_source_id`. Original content remains authoritative evidence. Its digest detects byte changes/identical payloads; it is not a semantic identity test or a Merkle retrieval mechanism.

**Processing run.** Separate run ID for each parser/extractor attempt, linked to source ID. Record tool/model/config versions, start/end times, status (`complete`, `partial`, `failed`, `unsupported`), warnings and produced output IDs. Reprocessing appends a run rather than replacing earlier outputs.

**Layer B — typed memory record.** Zero or more derived records per source. Common wrapper fields: stable `memory_id`; `record_type`; immutable `schema_version`; type-specific versioned `payload`; one or more `source_refs` with precise locators where available; `interpretation_kind` (`direct` or `derived`); `recorded_at`; `valid_time` when relevant or explicitly unknown; `validation_state`; optional extraction confidence; `lifecycle_state`; `scope_id` no broader than source scope. Extraction confidence, factual commitment, evidence support, and validation state are distinct.

**Layer C — semantic graph projection.** Meaningful relation edges expose actual semantics (for example, `FRIEND_OF`, `WORKS_ON`, `USES`). Projections point back to authoritative source-backed memory records. Provenance links supplement, not replace, semantic relations. Use named event roles, typed values/units, and explicit evidence/history links. Do not create semantic edges for unsupported/GenericRecord input. For uncertain entity identity, preserve unresolved mentions rather than forcing a merge.

### 4.2 Typed scope approved for this prototype

- **Semantic support:** `Fact/Claim`, `Event`, `Preference`, and `GoalOrPlan`.
- **Always preserve:** every input the service can safely accept, even when it cannot interpret it, using source-only/`GenericRecord` fallback.
- **Dedicated schemas deferred or gated:** `Procedure`, `ObservationOrExperience`, `ArtifactOrDocument`, and `Summary` are not in the current core typed semantic family scope. The accepted P-12 experience/summary component remains test-gated and must use source-linked candidates and normal admission; this does not silently add all those dedicated schemas to the core.
- **Extensible frame pattern:** typed semantic frames with named-role arguments; add explicit nested-claim, rule/condition, and ordered-sequence patterns where needed. Unknown types can be preserved generically first. This does not promise universal semantic understanding.

### 4.3 Approved Fact/Claim payload details

A `Fact` is a **source-backed claim about a proposition**, not a system guarantee that the proposition is true. The payload includes:

- `proposition`: frame kind, versioned predicate, named-role arguments, typed values, and structured qualifiers.
- `factuality_assessments[]`: one assessment per relevant holder/source with `holder_ref`, degree, polarity, and cue/evidence locator. Nested speakers may express different stances.
- `world_mode`: actual-world, intended, hypothetical, conditional, counterfactual, or unknown when applicable.
- Optional `discourse_act`: assertion, question, request, instruction, proposal, report, etc., so questions/suggestions are not stored as asserted facts or completed events.
- `claim_links[]`: nested-claim relations such as `REPORTS`, `BELIEVES`, `DENIES`, `ASKS_ABOUT` to preserve attribution/scope.
- `qualifiers[]`: typed values marked `extra_detail` or `truth_scope`, preserving original wording and normalized value when available.
- Separate source factuality/commitment (what a holder asserts, doubts, or denies) from extraction confidence/validation (how well the parser interpreted the source).
- Provisional axes are degree (`certain`, `probable`, `possible`, `uncommitted`, `unknown`, `other/unspecified`), polarity (`positive`, `negative`, `underspecified`), and world mode above. Exact controlled-vocabulary mappings are implementation/evaluation calibration, not proof of truth.

### 4.4 Time and memory relation meanings

- **Valid time:** when a fact/event applies in the world; boundaries can be known, approximate, open, or unknown.
- **Recorded time:** when the system learned/stored the record. It is not the same as source creation time or valid time.
- **`UPDATES`:** later supported information changes the selected current state; preserve the old version for “what was true before?” questions.
- **`EXTENDS`:** adds compatible detail while both records remain valid; it does not imply replacement.
- **Stored direction for both links:** prior record → newer record. Append versions at the end of the chronological chain; follow the chain backward for historical retrieval. The M4 mapping validates that both endpoints share the same graph and scope.
- **`DERIVES`:** query-time inference only, clearly labeled with supporting record IDs/evidence; do not persist as direct source fact by default.
- Event order alone does not prove causality. Unknown/uncertain dates remain unknown rather than guessed.
- Lifecycle state (`ACTIVE`, `ARCHIVED`, `DELETE_PENDING`, `DELETED`) is independent of temporal/version status. Historical records may be retrievable if authorized, relevant, and not deleted.

### 4.5 Graph unit and directory (“dictionary”)

One logical graph represents a durable topic/work area inside an authorized memory scope; conversations are source records within it. Graph identity is not a physical Neo4j database. A directory card carries stable graph and scope IDs, topic label/summary, key entity names/aliases/IDs, relation/topic labels, time coverage, lifecycle state, and a monotonic version/update marker. It is a routing index, not authoritative evidence. Recompute/repair it from accepted records if stale. If directory freshness is uncertain or it is unavailable, do not interpret an empty candidate list as “no memory”: do a bounded same-scope fallback/reconciliation or report incomplete routing/clarify/abstain.

## 5. Approved architecture decisions at a glance

| Area | Approved decision | Still open for implementation/calibration |
|---|---|---|
| Runtime scope | Domain-general conversational memory; shared by multiple LLMs through service boundary. | Exact client/app integrations. |
| Runtime vs evaluation data | No judicial or other fixed dataset is needed at runtime. Public benchmarks are evaluation only. | Exact data revisions/hashes and execution manifest. |
| Graph partition | One logical graph per durable topic/work area per authorized scope; many logical graphs in one Neo4j database. | Whether a shared entity is physically duplicated or shared across logical graphs; this is an implementation detail under scope-safe representation. |
| Directory first | Mandatory authorized graph directory before node search; candidate cap three provisionally. | Numerical thresholds, expansion limits and rank weights. |
| Record intake | Immutable source envelope, separate processing runs, common typed wrapper, source evidence, GenericRecord fallback. | Serialization details/field constraints and code implementation. |
| Core record types | Fact/Claim, Event, Preference, GoalOrPlan. | Which deferred semantic family to add after prototype evidence. |
| Extraction/schema | LLM-assisted proposals with local/provider-independent validation; separate schema and relation registries; no direct model graph writes. | Provider/SDK and calibrated thresholds/budgets. |
| Entity resolution | Stable IDs → aliases → context → evidence-checked LLM comparison; uncertain means separate/hold/abstain. | Exact confidence thresholds and candidate-generation indexes. |
| Write admission | Evidence-gated, type-aware admit/link/hold/source-only outcome. | Utility/confidence thresholds and measured trade-offs. |
| Storage | Neo4j Community Edition for prototype; portable adapter boundary. | Exact Neo4j/JDK/driver pinned versions after environment compatibility check. |
| Shared API | Versioned REST/JSON described by OpenAPI; optional thin MCP adapter to same application services. | Framework, endpoint spelling, identity provider, OAuth client configuration, optional MCP protocol version. |
| Authorization | Trusted server-derived identity, default deny, operation-specific effective scopes, explicit revocable grants, authorization at every retrieval/exposure boundary. | Provider-specific identity configuration, deployment secrets/roles, operational timing measures. |
| Concurrency | Read-set/version compare-and-set; shared guards for invariants; acquire relevant Neo4j locks before rereading/checking; stale work must be re-evaluated, not blindly committed. | Concrete lock/guard mapping, transaction code, deadlock retry calibration. |
| Retrieval | Directory-first, scope-aware identifier + lexical + semantic candidate search, bounded typed traversal, time fit, evidence packet. | Exact embedding/model/index choice, rank fusion, hop/node/token/latency budgets and thresholds. |
| TERRA | Adapter for evidence retrieval requests, answer generation, and LLM grading. Memory provider owns graph retrieval. | TERRA adapter implementation, model/provider setup, compatibility demo and measured grader behavior. |
| Fallback | GraphRAG only after documented TERRA adapter infeasibility and separate approval. | Any fallback comparison/decision. |
| Usefulness | Bounded secondary relevance signal after eligibility; preserve evidence paths and rare memories; does not alter facts/retention. | Formula, update signal, exploration method, weights and acceptance thresholds. |
| Archive/delete | Reversible same-store archive; targeted rollback; revoke immediately then verified dependency purge; replay deletion state before restore. | Measured thresholds, backup retention and operations configuration. |
| P-11 / P-12 | Evidence cache and async source-linked consolidation are separate, optional, test-gated modules. | Enablement decisions after individual and integrated tests. |
| Observability | OpenTelemetry-aligned event contract; content-minimal by default; account across full lifecycle. | Backend, exact provider price tables, sampling/retention configuration. |
| Evaluation | P-15 protocol and benchmark set approved. | Execution, annotations adjudication, run manifest, thresholds calibrated as specified. |
| Agent memory | Required post-prototype extension; current prototype remains conversation memory. | Design review after current prototype experiments. |

## 6. Storage, transaction, migration, and recovery requirements

### 6.1 Neo4j Community prototype mapping

- Use the official Windows ZIP distribution, a JDK supported by the pinned Neo4j release, and a foreground console process. Keep access local-only by default.
- Keep Neo4j data, logs, and credentials out of tracked source. Use local ignored secrets and portable external configuration; do not commit machine-specific paths or credentials. Record OS, Neo4j/JDK/driver versions and relevant configuration in the run manifest.
- Do not silently replace Community Edition with Neo4j Desktop's bundled Developer Edition. Desktop may be a client to the approved Community instance only if needed.
- One Community database stores logical graphs with `graph_id` and `scope_id`; no physical database per conversation/topic.
- Stable application-generated IDs and Community-compatible uniqueness constraints. Never use Neo4j internal element IDs as application IDs. The application validates required properties/invariants not enforced by Community constraints.
- Stable record labels include logical graph, directory entry, immutable source item, processing run, authoritative versioned memory record, and entity. Semantic projection edges point to the authoritative record. Keep source/evidence links, named event roles, explicit graph/scope IDs, history links, and versioned canonical JSON text for extensible payloads. Promote nested JSON fields to queryable properties/nodes only through a migration.
- Use parameterized Cypher; validate identifiers, scope, registry types, and filter values. Model/user text cannot be concatenated into Cypher structure.
- Binary/large originals live outside Neo4j behind immutable references; external object store details and exact storage configuration remain implementation selections.

### 6.2 Ingestion transactions and idempotency

- Preserve/register source receipt before parser/model processing. Require or durably return a client idempotency key; allocate stable request/source/run/child IDs before retryable transactions.
- Same request key + same canonical write-package digest returns the durable prior result/no duplicate writes. Same key + different digest or scope is a conflict. No global text-hash deduplication; semantic duplicate handling is a separate P-06 decision.
- Parser, LLM, grader, embedding, blob, and filesystem/network work occurs outside Neo4j transaction callbacks. Prepare a deterministic validated write package first.
- Commit each bounded accepted unit atomically: check request/scope/source digest and lease fencing; merge accepted records/entities/approved relations/evidence/history; update directory; write outbox/reconciliation intent; mark progress. If transaction fails, no partial graph unit is accepted.
- Oversized sources are split into stable child units; track parent/child partial/completion state and resume only failed units safely.
- Use a Neo4j-backed polling outbox for prototype; no message broker selected. Delivery is at-least-once, so workers use stable event IDs, leases/fencing, version-aware idempotent upserts, bounded retries, poison-item quarantine, replay, and reconciliation. Neo4j itself maintains native indexes; do not manually write its internal index state.
- Maintain explicit states for receive/process/partial/retryable/complete-empty/failure. A candidate with no supported facts can finish as `COMPLETE_EMPTY`; it must not be retried forever as if transient.

### 6.3 Schema and database migration

Record-payload `schema_version` and Neo4j database migration version are independent. Keep immutable schema validators for historical records. Additive payload changes remain backward readable. Breaking interpretation creates a new versioned record linked with `UPDATES` or `EXTENDS` as meaning requires; preserve old payload/source. Database migrations are ordered, checksummed, recorded and idempotent. For this single-machine prototype, a maintenance window is acceptable; keep the approved expand/migrate/contract and catch-up direction available if future online migrations are needed. Never rewrite a historical payload in place to claim a different meaning.

### 6.4 Index and backup boundaries

- P-04f approves Neo4j native full-text and vector indexes behind replaceable interfaces; index entity names/aliases and appropriate source-linked text records. Keep directory-first routing and structured scope/status/time checks. Validate index candidates against authoritative records. Maintain generation/freshness metadata and safe exact/lexical/graph fallback while vector results are unavailable.
- The vector-index implementation/embedding provider and exact index settings remain implementation selections; native and external options stay behind an adapter. Coordinate backfill/reconciliation across concurrent updates/deletions and do not serve stale unauthorized candidates.
- P-04e approves offline prototype dumps plus linked source/manifest backup, isolated restore checks, deletion replay, interrupted-run/outbox recovery, stale-worker fencing and index reconciliation. Production-capable protected online backup is part of the approved design direction; exact backup mechanism/settings and retention remain configuration choices.
- P-04g approved load profiles at 1x/10x/100x; balanced, skewed-scope, hub-heavy, long-history, high-churn, mixed-ingestion/maintenance workloads; open- and closed-loop load; quality-qualified goodput, latency/cost, failures, freshness, resource/storage growth and reproducibility. Proposed local retrieval p95 ≤1 second at 10x is a threshold to measure, not a result or production SLA; 100x is diagnostic stress.

## 7. Shared service, access control, and write conflicts

### 7.1 API and caller identity

- Canonical interface: versioned HTTP/JSON API documented with OpenAPI. Optional thin MCP adapter translates tool calls to the same domain operations. Both transports call the same authorization and application services; neither has independent scope policy or raw database access.
- API has domain operations for source submission, evidence retrieval, status, and guarded lifecycle operations; never expose arbitrary Cypher or raw graph writes.
- Remote clients use OAuth 2.1/OIDC-compatible bearer authentication with an external identity provider; the memory API is a resource server. Specific provider, endpoints, client matrix, transport versions and framework are not yet selected.
- Validate identity issuer/audience/client/expiry and operation scopes; derive effective scope server-side. Do not accept scope authority from prompt/tool arguments or forward incoming bearer token to TERRA/LLM/embedding provider. A downstream handoff requires its own approved recipient, data minimization, and authorization check.
- Authorization is checked before directory search and again at records, edges/paths, caches, workers, TERRA/grader/model handoff, export, and response boundaries. Graph links never grant access. Scope-sharing is private by default, explicit, revocable and non-transitive unless specifically authorized. Grant administration/recovery follows P-10.3. Missing identity or unclear permission fails closed.

### 7.2 Concurrent writes and invariant guards

- Prepared writes carry a versioned read set: records/entities/graph-directory/grants and other facts relied upon, plus shared invariants whose violation could result from two distinct writes.
- Protect shared invariants with common guard keys/records even when a transaction does not directly write the guarded business record. Map records to guards; acquire relevant Neo4j locks in deterministic order **before rereading and validating** versions/invariants.
- At commit, compare expected versions and authorization/deletion epochs. If any dependency is stale, discard prepared mutations, re-read the protected facts, and re-run semantic/entity/admission decisions. Do not blindly retry the same LLM-prepared write against changed memory.
- Commit graph changes and outbox intent atomically. Retry only classified transient/deadlock errors within bounded budgets; permanent validation/scope/schema conflicts are not retried unchanged.
- Recheck scope/grant epoch before exposure and at worker/model handoffs. Deletion, rollback, ownership change and background summary jobs participate in the same fences so stale work cannot resurrect or expose data.
- P-10.4's implementation must exercise lost update, write skew, read-dependent invariant violation, hot-key/deadlock, stale worker, revocation, delete/restore and outbox races under adversarial concurrency. Neo4j default isolation behavior is not assumed to supply the complete invariant policy by itself.

## 8. Retrieval and forgetting/lifecycle policy

### 8.1 Retrieval sequence

P-07 is approved and design-complete. Implement the sequence in Section 3.2: scope → directory → graph candidates → start nodes → typed bounded traversal → time/evidence filter → ranking → evidence packet → TERRA. Preserve the directory-first order through vector search, cache, API and all fallbacks. Scope must remain part of each candidate/path, and every index hit is revalidated.

The graph is not physically sorted for usefulness. P-08 adjusts eligible evidence ranking with query-class/version-scoped bounded usefulness, protects rare facts and path bundles, uses neutral cold start, and never treats non-use as negative evidence. Automatic feedback needs P-13-verified source attribution. P-07 eligibility remains primary; usefulness cannot rescue a node the retrieval stage did not find.

### 8.2 What “forget” means here

The architecture does not yet define one neural-gate-like forget switch. It separates:

1. **Retrieval prioritization** (P-08): affects which eligible evidence ranks higher; memory remains stored.
2. **Reversible archive** (P-09): removes eligible items from the active retrieval pool while preserving recoverability; does not reclaim physical disk by itself.
3. **Targeted rollback**: corrects a bad version while keeping provenance and history.
4. **Permanent deletion**: explicit request/retention basis, immediate revocation, verified cleanup through dependency copies, and deletion replay on restore.
5. **Future no-store suppression**: a separate explicit control against re-ingestion, not presumed from deleting old copies.

Age or low usefulness alone is not a permanent deletion reason. Thresholds/retention settings are not claimed as measured.

## 9. Optional modules and their gates

### P-11: evidence cache

Source/version-linked evidence only, after graph-directory routing. Validate scope, intent/time, coverage, dependencies, versions and permission epoch on every reuse. Live P-07 on miss/stale/error. TTL is secondary. TERRA still generates and grades each answer. Test cache quality, stale-result rate, invalidation, deletion, tokens, latency, storage and maintenance cost.

### P-12: background consolidation and experiences

Asynchronous, bounded review of recent committed conversations/source and memories. Preserve originals, link every summary to source IDs/versions/locators, distinguish direct from derived cross-memory interpretation, hold ambiguous/conflicting candidates, and send candidates through schema, entity, evidence, scope/time, admission, and transaction controls. It cannot interrupt foreground interaction or directly rewrite graph memory. Test independently and integrated; disabled/shadow until gates pass.

### Agent memory (required after this prototype)

After current experiments, revisit the design for action-taking agents: task/episode state, observations/actions/outcomes, goals/plans, reusable procedures/skills, and evidence-gated experience learning. Do not widen/restart the current conversation-memory prototype now. This follow-up is mandatory before finalizing broad agent claims. See [`19_post_prototype_agent_extension_plan.md`](19_post_prototype_agent_extension_plan.md).

## 10. TERRA integration contract

TERRA is intended inside the architecture for retrieval requests, answer generation, and LLM-based grading, but has not been adapted or verified yet. The approved boundary is:

- Our memory provider owns authorized graph-directory lookup, node search, traversal, temporal/version selection, evidence provenance and packaging.
- TERRA receives a request-local immutable evidence bundle; may request bounded expansion through the adapter; cannot use its judicial collection as a hidden general-memory source, query-text-only cache across scopes, or direct Neo4j queries.
- TERRA generates an answer grounded in supplied evidence. The grader assesses evidence sufficiency and answer support/time/citation quality. Deterministic checks validate scope/version/citation references; measure grader false accepts/rejects and citation faithfulness.
- Keep the integration provider-injected and test request isolation, prompt-profile regressions, interleaving/stale snapshots, provider privacy, errors/timeouts, and bounded expansion.
- GraphRAG remains the conditional last resort described in Section 3.2. The separate TERRA repository has not been modified as part of the planning/audit work.

See [`38_p13_terra_compatibility_proposal.md`](38_p13_terra_compatibility_proposal.md) for the full compatibility findings and demonstration gate.

## 11. Observability, cost accounting, and evaluation

### 11.1 P-14 observability

Use the approved OpenTelemetry-aligned, version-pinned event contract and correlate request, stage, attempt, run, record, and outbox IDs without logging raw content by default. Capture stage/outcome/error class; provider/model/parser/index version; provider-reported tokens versus estimates; dated rate-card cost and later invoice reconciliation; latency/parallel work; logical retries versus actual transport requests; streaming partials; cache/background work; local CPU/memory/disk/database resources. Account for source parsing, extraction, entity resolution, admission, writes, indexes, background work, retrieval, TERRA generation/grading and response. Keep telemetry in a separate controlled sink, subject to P-10 access and P-09 retention/deletion. No telemetry backend has been selected.

### 11.2 P-15 evaluation

Approved benchmark roles:

- **Primary:** cleaned LongMemEval-S.
- **Secondary:** LoCoMo.
- **Supplement:** separately authored held-out query-stream challenge set.
- **Conditional diagnostic:** MemConflict only after rights and label review.
- **Regression/fault injection:** P-18 synthetic corpus (40 synthetic source cases and 20 queries); not a publication benchmark and labels need adjudication before scoring.
- **Deferred:** MemoryAgentBench after the post-prototype agent extension.

Compare matched systems and controlled baselines: full-context, BM25, dense/hybrid retrieval, Mem0, Zep/Graphiti, A-MEM and other suitable memory systems. Hold answer model/judge/context budget/data split comparable; record versions, configs, hashes and run manifests. Measure answer quality by question type; evidence/source support; extraction, entity/relation and time/current-history correctness; context/token counts; ingestion, update, maintenance, retrieval, answer and grader cost; end-to-end/stage latency; scalability, throughput, failure rates, archive/restore/deletion correctness, cache staleness and cross-model consistency. Run repeated trials, uncertainty estimates, ablations, human adjudication and module-specific gates. Do not compare prompt tokens alone while ignoring ingestion and maintenance cost.

P-15 includes hard safety/integrity gates and separate gates for core, TERRA, cache, background summaries, experience summaries and archive/usefulness behavior. Numeric acceptance thresholds not explicitly set in the approved plan are calibrated and frozen before full evaluation. Report where the approach helps, fails, and what the evidence can support. No evaluation has run under this approved protocol yet.

## 12. Research ideas and attribution map

These works inform specific design elements; they are not claims that our entire architecture is copied from or validated by them. Verify publication status and cite the exact paper/version when writing a paper.

| Design element | Source/influence recorded in the architecture | Boundary of adoption |
|---|---|---|
| Automated extraction and linking | Mem0; A-MEM | Adopted as LLM-assisted candidate extraction/linking with validation; their full architectures are not adopted. |
| Source episodes, temporal graph, valid/recorded time | Zep / Graphiti | Provenance/time-aware inspiration; our schema, directory routing and policy remain our design. |
| Memory links | Supermemory Graph Memory (`UPDATES`, `EXTENDS`, `DERIVES`) | Vocabulary informs links; `DERIVES` is adapted to query-time-only and evidence-linked inference. |
| Graph directory | Team's discussed graph-dictionary design | Mandatory routing component; not attributed to Merkle trees. |
| Usefulness and protection before compression | AMV-L; MEMOIR | Ranking/lifecycle inspiration; thresholds and utility must be tested. Verify MEMOIR publication status before scholarly citation. |
| Selective context / evidence package | MemGPT / Letta | Informs compact evidence and context-management thinking; full paging architecture not adopted. |
| Retrieval, generation, grader | TERRA repository: [zaforsaadik7/TERRA-Temporal-Evolution-and-Reasoning-Trace-RAG](https://github.com/zaforsaadik7/TERRA-Temporal-Evolution-and-Reasoning-Trace-RAG) | Intended adapter/integration; retrieval ownership remains with our memory provider. |
| Conditional fallback | GraphRAG, “From Local to Global” | Last resort after scoped TERRA infeasibility and separate approval only. |
| Fact/Claim semantics | FactBank, MoNTEE, MAVEN-Fact, claim provenance research, Wikibase | Holder-specific factuality, polarity, world mode, nested claims, qualifiers and references inform schema; none guarantee LLM truth. |
| Storage/transaction design | Neo4j docs/driver; Transactional Outbox pattern and Graphiti driver precedent | Implementation precedents, not proof of workload superiority. |
| Evaluation | LongMemEval, LoCoMo, MemConflict (conditional), controlled retrieval/memory baselines | Benchmarks inform evaluation only, not runtime dataset dependency. |

**Explicit exclusions:** Merkle trees are not the graph dictionary or retrieval design; no integrity-proof feature is selected. CrackGraph is from a dropped earlier version and is excluded from current architecture, novelty, and evaluation claims. Historical Pilot 1 tested extracted-fact retrieval, not graph traversal; it is not evidence that this graph architecture works. The old judicial-data/TERRA path is not the runtime memory architecture.

## 13. Audit and maintenance completed

The cross-plan audit is recorded as **Phases 1–6 complete on 2026-12-02** in [`42_cross_plan_audit_register.md`](42_cross_plan_audit_register.md). The user clarified that Phase 4 had been completed before Phase 5 and Phase 6; that chronology is now recorded at audit closure. Phase 5 correction batches and the change log are in [`43_phase5_correction_batch_plan.md`](43_phase5_correction_batch_plan.md) and [`44_phase5_correction_log.md`](44_phase5_correction_log.md); Phase 6's ten consistency checks are in [`45_phase6_consistency_review.md`](45_phase6_consistency_review.md).

The maintenance work included:

- Restored and locked the graph directory/dictionary as the first retrieval-routing step across architecture diagrams and cross-plan summaries.
- Reconciled runtime scope: conversation-driven, domain-general memory; datasets only for evaluation; no judicial runtime corpus.
- Reconciled the memory-provider/TERRA boundary and conditional GraphRAG fallback.
- Reconciled scope/access, graph partition, data/provenance, time and `UPDATES`/`EXTENDS`/query-time `DERIVES`, parser fallback, cache/background gates, lifecycle/restore and benchmark roles.
- Corrected user-approved stale status wording in the scenario catalog and record-design document without deleting design content. The common wrapper, graph projection baseline and Fact/Claim payload are approved; only actual implementation/calibration decisions remain open.
- Closed P-10 status drift in the approved API/grant/concurrency proposals as recorded in the Phase 6 review; no approved policy was reopened.
- Kept the legacy CrackGraph materials under `archive_excluded/legacy_crackgraph/`, outside active architecture. They were excluded, not blended into this design.
- Added/retained `pilot/README.md` to mark historical Pilot 1/1b as non-graph experiments; preserved their report numbers and disclosed provenance limitations rather than rewriting results.
- Kept generated architecture diagrams/PDF and corpus files aligned with the approved architecture; refreshed the audit manifest's approved artifact hashes/sizes. At phase closure, the manifest reconciliation reported all 80 entries present and zero mismatches.
- Completed the final ten cross-document checks. The audit validates planning consistency only; it does not establish implementation correctness, runtime security, benchmark outcomes, or publication novelty.

### Important workspace boundary before implementation

The current workspace still contains a `pilot/` directory with old run logs, result files, cached JSONL outputs and Python bytecode, as well as archived CrackGraph files under `archive_excluded/legacy_crackgraph/`. Those are **not the prototype codebase or data source** and must not be imported, reused, or treated as current evidence. The new prototype must be created in a separate clean location. This document records their presence and exclusion; it does not delete or modify the historical artifacts.

## 14. What is still open (without reopening approved architecture)

These are the genuine implementation/calibration items. A code-level choice should be reversible and recorded; it must not silently alter the accepted semantics.

1. **Project/runtime setup:** choose the app language/framework and exact dependency versions; recheck installed Neo4j/JDK compatibility and obtain the approved supported JDK; configure local paths/ignored secrets and local-only binding. No identity provider or API framework has been approved.
2. **Provider configuration:** select LLM/extraction/embedding/TERRA model providers and versions, endpoints and privacy settings; define transport/request/token/cost limits and bounded retries. P-05's provider-neutral contract and failure policy remain binding.
3. **Exact schema encoding:** turn approved wrappers, payloads, relation registry, IDs, lifecycle values, time precision, source locators, and graph directory into versioned code schemas/migrations without changing their meanings.
4. **Index implementation:** configure the approved Neo4j native full-text/vector indexes behind replaceable interfaces; select embedding model/index dimensions/settings and decide whether any measured external adapter is needed.
5. **Numeric retrieval/admission/usefulness settings:** calibrate graph candidate/rank/hop/expansion/token/latency budgets, write-admission thresholds, usefulness formula and rare-fact exploration. The accepted policies are fixed; numeric values are not.
6. **Identity and API configuration:** choose external OAuth/OIDC provider, client registrations, token audience/scopes, API paths/schemas, optional MCP version and grant-management wiring while preserving P-10 contracts.
7. **TERRA feasibility:** implement the provider-injected adapter and compatibility demonstrator; only consider GraphRAG after the approved infeasibility gate and separate approval.
8. **Maintenance configuration:** choose measured archive threshold, backup/restore settings, retention durations, deletion verification operations, cache capacity/dependency keys, and P-12 triggers. Preserve approved lifecycle semantics.
9. **Gold/run setup:** adjudicate synthetic corpus labels; freeze public data versions/hashes, baseline/model configurations, run manifest, and any numeric acceptance thresholds before full P-15 evaluation.
10. **Verification:** execute specified implementation checks, fault-injection, recovery, adversarial access/concurrency, index reconciliation and performance evaluation. None are claimed complete by planning approval.

Production suitability is the default design objective. Do not create a second “production redesign” for approved parts unless an explicit decision says a part is prototype-only. Neo4j Community Edition is approved for the prototype; production backend/topology is not selected. The API, storage interfaces, schema versioning, outbox, security contracts, restore process and measurement plan should remain portable and production-compatible by default.

## 15. Recommended implementation sequence

This is a build order, not a new architecture approval. Keep changes small and traceable to the approved decision IDs.

1. Create a fresh prototype directory/repository boundary; add a decision-to-code traceability file and a configuration template. Do not import the legacy `pilot/` implementation, cached outputs, or CrackGraph.
2. Confirm/pin the app runtime, supported Neo4j/JDK/driver versions, local-only startup, ignored database/secrets paths, and reproducible run-manifest fields.
3. Define core service interfaces that carry verified caller identity and effective scope, then implement shared IDs, the common source envelope, typed wrapper, schema/registry versioning and validation. Preserve unknown inputs and processing-run provenance.
4. Implement the Neo4j `GraphStore` adapter, constraints/index setup, migrations, source/record/graph-directory mapping, meaningful edge projection and history links.
5. **M5 complete:** durable intake receipt, caller-bound request idempotency, immutable source storage, digest verification, and an atomic Neo4j source/receipt transaction. M5 also includes operator-invoked reconciliation of cross-store orphan blobs and stale staging files, using a first-observed orphan grace period and locks shared with intake. M10 still implements processing leases/fencing, bounded atomic graph commits and Neo4j-backed outbox/reconciliation.
6. Implement parser/extractor adapters behind provider-neutral contracts and family-based routing; compare parser candidates by input family. Do not assume a winner or enable an ensemble without measurements.
7. Implement entity resolution, P-06 identity correction and evidence-gated write admission; keep all model proposals validated and unable to issue graph writes.
8. Implement directory-first, scope-authorized retrieval, start-node search, bounded/time-aware traversal, ranking/evidence packet, and retrieval accounting.
9. Implement canonical API/authentication boundaries and then the TERRA adapter/grading. Keep the optional MCP adapter thin and optional; do not expose raw graph access. Authentication and scope checks must be enforced before any retrieval path is considered complete.
10. Implement archive/rollback/deletion, backup restore/deletion replay, grants and concurrency guards before treating the service as safe for shared use.
11. Add P-14 content-minimal observability and resource accounting across the full lifecycle.
12. Add P-11 and P-12 behind disabled/shadow flags, then evaluate each independently and integrated; activate only after gates pass.
13. Run implementation verification and approved P-15 research evaluation only after corpus labels/configuration/run manifest are frozen. Report negative/mixed findings as well as positive ones.
14. After current prototype experiments, return to the mandatory agent-memory extension, then update the main architecture from evidence before making broad agent-support claims.

## 16. Review checklist for the user

Before implementation starts, this document should let the user check:

- Is the directory/dictionary still explicitly first in retrieval?
- Are all approved record types, source preservation, fact/claim semantics, and time/history links represented?
- Are P-11/P-12 present but separate and test-gated?
- Does the memory provider own graph retrieval while TERRA generates and grades?
- Are authorization, revocation, concurrency and deletion/restore fences present at the right boundaries?
- Are the runtime dataset/judicial-data path and CrackGraph correctly excluded?
- Are historical Pilot 1 results properly described as non-graph evidence?
- Are approved choices distinguished from implementation settings and test results?
- Does the planned build sequence preserve production-compatible designs and the required post-prototype agent work?

If a mismatch is found, correct this handoff and its controlling source document before coding the affected part. Do not use a diagram omission or a stale heading to silently change the architecture.

## 17. Source documents for detailed decisions

- Main architecture and full diagrams: [`06_main_architecture.md`](06_main_architecture.md)
- Decision ledger: [`07_prototype_readiness_decision_log.md`](07_prototype_readiness_decision_log.md)
- Scenarios/input families/corpus: [`08_prototype_scenario_catalog.md`](08_prototype_scenario_catalog.md), [`10_parser_input_inventory.md`](10_parser_input_inventory.md), [`11_prototype_corpus_spec.md`](11_prototype_corpus_spec.md), [`data/prototype_corpus/COVERAGE_AUDIT.md`](data/prototype_corpus/COVERAGE_AUDIT.md)
- Source/typed record/factuality design: [`09_heterogeneous_memory_record_design.md`](09_heterogeneous_memory_record_design.md), [`14_fact_claim_mitigation_review.md`](14_fact_claim_mitigation_review.md), [`15_event_memory_record_proposal.md`](15_event_memory_record_proposal.md), [`16_event_record_mitigation_review.md`](16_event_record_mitigation_review.md), [`17_prototype_record_family_scope.md`](17_prototype_record_family_scope.md), [`18_record_family_scope_mitigation_review.md`](18_record_family_scope_mitigation_review.md)
- Parser/extractor and schema: [`12_parser_extractor_candidate_review.md`](12_parser_extractor_candidate_review.md), [`22_extraction_schema_interface_proposal.md`](22_extraction_schema_interface_proposal.md)
- Storage/transactions/migrations/recovery: [`20_storage_persistence_proposal.md`](20_storage_persistence_proposal.md), [`21_storage_backend_reassessment.md`](21_storage_backend_reassessment.md), [`23_neo4j_prototype_deployment_proposal.md`](23_neo4j_prototype_deployment_proposal.md), [`24_p04_remaining_decisions_proposal.md`](24_p04_remaining_decisions_proposal.md), [`25_neo4j_graph_storage_layout_proposal.md`](25_neo4j_graph_storage_layout_proposal.md), [`26_p04c_schema_migrations_proposal.md`](26_p04c_schema_migrations_proposal.md), [`27_p04d_ingestion_transactions_proposal.md`](27_p04d_ingestion_transactions_proposal.md)
- Admission/retrieval/usefulness/lifecycle/cache/background: [`30_p06_4_write_admission_proposal.md`](30_p06_4_write_admission_proposal.md), [`31_p07_retrieval_traversal_proposal.md`](31_p07_retrieval_traversal_proposal.md), [`32_p08_usefulness_scoring_proposal.md`](32_p08_usefulness_scoring_proposal.md), [`33_p09_archive_rollback_deletion_proposal.md`](33_p09_archive_rollback_deletion_proposal.md), [`28_p11_cache_contract_proposal.md`](28_p11_cache_contract_proposal.md), [`29_p12_background_consolidation_proposal.md`](29_p12_background_consolidation_proposal.md)
- Access/concurrency: [`34_p10_1_caller_identity_scope_proposal.md`](34_p10_1_caller_identity_scope_proposal.md), [`35_p10_2_shared_memory_api_contract_proposal.md`](35_p10_2_shared_memory_api_contract_proposal.md), [`36_p10_3_scope_grant_administration_proposal.md`](36_p10_3_scope_grant_administration_proposal.md), [`37_p10_4_concurrent_write_conflict_policy_proposal.md`](37_p10_4_concurrent_write_conflict_policy_proposal.md)
- TERRA/observability/evaluation/agent follow-up: [`38_p13_terra_compatibility_proposal.md`](38_p13_terra_compatibility_proposal.md), [`39_p14_observability_accounting_proposal.md`](39_p14_observability_accounting_proposal.md), [`40_p15_prototype_acceptance_evaluation_proposal.md`](40_p15_prototype_acceptance_evaluation_proposal.md), [`41_p15_benchmark_selection_review.md`](41_p15_benchmark_selection_review.md), [`19_post_prototype_agent_extension_plan.md`](19_post_prototype_agent_extension_plan.md)
- Audit/corrections: [`42_cross_plan_audit_register.md`](42_cross_plan_audit_register.md), [`43_phase5_correction_batch_plan.md`](43_phase5_correction_batch_plan.md), [`44_phase5_correction_log.md`](44_phase5_correction_log.md), [`45_phase6_consistency_review.md`](45_phase6_consistency_review.md), [`43_audit_file_manifest.csv`](43_audit_file_manifest.csv)

---

**Review gate:** The user reviews this reference first. Prototype implementation begins only after that review and any requested corrections are incorporated.
