# P-11 Proposal: Versioned, Evidence-Bound Recurring-Query Cache

**Milestone:** Prototype readiness, P-11  
**Status:** User approved 2026-11-30; implementation and calibration checks remain.  
**Decision scope:** Define what the optional recurring-query cache stores, how a query may reuse it safely, how memory changes invalidate it, and how to test its value.  
**Preserved decisions:** P-02 directory-first routing and authorized scope filtering; cache is checked only after graph selection; cache entries retain source IDs, versions, and scope; relevant changes make affected entries stale; TTL is a backup, not the primary invalidation mechanism; a miss, stale entry, disabled cache, or cache failure goes to live graph retrieval; test the cache independently and in the full architecture before enabling it.  
**Not in scope:** replacing graph retrieval, caching final model answers, changing P-07 traversal policy, changing P-08 usefulness ranking, or changing P-09 archival/deletion policy.

## 1. Recommendation

Use the cache as a **versioned, source-linked evidence cache**. It may reuse the concise evidence package previously prepared for a recurring question, but it does not serve a stored final answer. The current query still goes through the LLM response-generation and TERRA grader stages. Query-time `DERIVES` reasoning is performed again from the evidence and is not stored as a direct fact.

The safe operating rule is:

> Reuse cached evidence only when the caller is authorized for the same scope, the current directory selects a compatible graph set, the cached query has the same meaning and time intent, all evidence and dependency versions are still valid, and the evidence still covers the query. If any check is uncertain or unavailable, treat the entry as a miss and run live graph retrieval.

The cache is optional. It must not be a source of truth, a substitute for the graph directory, or a way to bypass provenance, temporal selection, current permissions, answer generation, or grading.

## 2. Query flow

1. Authenticate the caller and establish the current authorized scope.
2. Parse the query's entities/IDs, requested relation, answer type, time intent, and explicit filters.
3. Search the graph dictionary/directory and select candidate graphs using the approved P-02 policy.
4. Build a cache identity from the current scope, selected graphs, query intent/time constraints, and retrieval-policy version.
5. Look for exact or semantically similar cache candidates **only within that scope and graph set**.
6. Validate the candidate's query intent, evidence coverage, source/record versions, dependency generations, current access, and temporal fit.
7. On a valid hit, read the authoritative source-linked records and prepare current evidence. Continue through TERRA-integrated answer generation and the grader.
8. On a miss, uncertain match, stale dependency, permission failure, cache/index outage, or validation error, run the normal live graph retrieval and traversal path. Do not return a cached answer or silently skip evidence retrieval.
9. After a successful live retrieval, optionally store the evidence package only if it passed the existing retrieval/evidence checks and cache admission rules.

The cache does not avoid graph-directory routing. The current directory result is part of the cache-match decision, so an old cache cannot route around a newly created or newly selected graph. Treat a parse with unresolved pronouns, ambiguous dates, uncertain entity anchors, or uncertain scope as cache-ineligible; the live retriever can still use the broader safe query policy.

## 3. Cache record contract

Each cache entry is a derived, disposable record with at least:

- Stable `cache_entry_id`, status (`ACTIVE`, `STALE`, `BUILDING`, `QUARANTINED`, or `EXPIRED`), created/updated time, and optional backup TTL.
- Authorized `scope_id` and the exact selected `graph_id` set, with directory/routing generation observed when the entry was built.
- A query signature containing normalized intent, entity/identifier anchors, requested relationship or answer type, negation/quantifier/comparison/aggregation requirements, temporal intent or `as_of` interval, explicit filters, locale/time zone where relevant, and query-normalizer version.
- Evidence references: stable source IDs and digests, memory-record IDs and versions, relevant semantic-edge/projection IDs or paths, source locators, and the recorded time/valid-time needed for historical answers.
- Dependency keys and their generation values, including relevant entity/topic/relation/time partitions and a conservative graph-level fallback dependency.
- Retrieval, schema, evidence-preparation, and embedding/ranker policy versions that can change which evidence is selected.
- A digest of the compact evidence package and a trace to the original records. Do not make the cache copy authoritative or the only place where evidence exists.
- Invalidation event IDs/reasons and per-view refresh status for diagnosis and idempotent replay.

Prefer storing references plus a compact derived representation. At hit time, re-check access and fetch the currently authorized source-backed records. If a required source cannot be read or verified, the cache entry is unusable. This reduces the chance that a copied excerpt remains visible after a permission or deletion change.

### 3.1 Cache identity and semantic matching

The identity must include the authorized scope, selected graph IDs, query intent, relevant entity/ID anchors, relation/answer type, time intent, explicit filters, and retrieval-policy fingerprint. Include changes to the query parser/normalizer and retrieval schema when they could change what the query means or what evidence would be selected. Include the TERRA retrieval/query-planning configuration version if it changes graph selection or the evidence-request plan; the answer-generation model alone need not invalidate an evidence-only cache.

Semantic similarity may find candidate cache entries, but similarity alone is not permission to reuse them. Require compatible entities, intent, time constraints, relation and filters, then apply a calibrated similarity/evidence-coverage gate. A question about “current” information must not match a historical “as of” question merely because the wording is close. Numeric thresholds remain an evaluation/calibration decision under P-15; the implementation must fail to live retrieval when scores are missing, borderline, or out of calibration.

Because the cache holds evidence rather than an answer, the response model and generation prompt need not be part of the identity unless the evidence-preparation output itself depends on them. If a future implementation caches final answers, that would be a different design requiring a separate review; it is not authorized by this proposal.

## 4. Freshness and invalidation contract

Invalidation has two layers: **immediate correctness checks** on every cache hit, and **asynchronous cleanup/reconciliation** through the P-04d outbox. Correctness must not depend on an invalidation worker having already run. For the selected Neo4j prototype, the memory mutation and the affected dependency-generation increment must be committed in the same bounded Neo4j transaction. The corresponding outbox event is committed there too. An external cache may not be used as the authoritative generation store unless the write path supplies an equivalent pre-visibility invalidation barrier; otherwise use conservative graph-level generation checks stored with the authoritative graph.

### 4.1 Dependency generations

At build time, record the generation of each dependency key. Candidate keys include graph, entity, topic, relation family, and relevant valid-time interval. An accepted memory mutation updates the affected dependency generation in the same authoritative Neo4j transaction as the memory change. If complete selective impact keys cannot be derived, increment a broader graph/scope generation in that transaction. A hit compares the recorded generation with the current authoritative generation.

The source mutation also writes an idempotent P-04d outbox event in its transaction. The worker marks affected cache entries stale and updates derived cache/search metadata. Duplicate delivery is harmless. The worker may optimize cleanup; it is not the correctness gate.

For a change whose impact cannot be determined confidently, bump the containing graph/scope fallback generation and invalidate that broader cache subset. This may reduce hit rate, but protects correctness. Selective invalidation is permitted only when the affected dependency keys are known and complete. That preserves the scenario-catalog goal of not invalidating unrelated entries when independence can be established safely.

### 4.2 Changes that invalidate or constrain reuse

An entry must be invalidated, or rejected at read time, when a dependency changes through:

- New, updated, extended, retracted, archived, or deleted memory records.
- Source correction, redaction, source-version change, parser/schema/projection change that can alter evidence.
- Entity merge/split or P-06.3 identity correction, including changed aliases or entity mappings.
- Directory-card changes that change the selected graph set or routing eligibility.
- Scope, authorization, retention, or source-readability changes.
- Index or retrieval-policy generation changes that can alter evidence selection.
- A temporal change that affects the query's requested interval/current-state interpretation.

For a precisely scoped historical query, a later event may be provably outside its `as_of` interval. Preserve that entry only when the time bounds and update semantics prove it cannot affect the answer; otherwise invalidate conservatively. A current-state query is invalidated when a relevant change can alter current state.

### 4.3 Read race, restore, and recovery boundary

1. A cache hit must read the current directory result, dependency generations, record versions/status, and required evidence references under one bounded read operation where possible. Because Neo4j's default isolation is read-committed, do not assume that simply using one transaction makes all reads a serializable snapshot. Capture the relevant generations before loading evidence and recheck them immediately before accepting the cache hit. If any generation, record status, authorization version, or directory selection changed during the read, discard the candidate and use live retrieval. Define the final successful validation as the query's memory-consistency point; changes committed after that point may be reflected in the next query.
2. If validation reads fail, time out, return incomplete metadata, or cannot establish the consistency point, the cache candidate is a miss. Do not use a “last known good” generation value to serve cached content.
3. After database restore, point-in-time rollback, generation reset, or cache-format migration, disable cache serving until graph/index/source consistency checks pass. Clear/rebuild the cache or rotate a durable cache/store epoch that cannot be rolled back with the database. This prevents an external entry from appearing current merely because restored generation numbers happen to match older values.
4. Restore and recovery continue to follow P-04e. Cache rehydration is derived-work replay, not a reason to restore cache entries independently from their authoritative graph/source state.

### 4.4 Negative and incomplete results

For the prototype, **do not cache an empty-result/“no such memory” answer**. Absence has no returned source ID, and a new record could make the old answer wrong. If later experiments justify negative caching, it must depend on a versioned, complete search boundary (authorized scope, selected graphs, time/filter bounds, and relevant directory/dependency generations) and be invalidated on any change that could add a matching memory.

Do not cache partial traversal, incomplete index, unresolved routing, or interrupted retrieval as a successful evidence package. It may be retained as diagnostics, clearly marked non-servable.

## 5. Concurrency and failure behavior

| Failure or difficult case | Prevention/detection | Required behavior / recovery | Residual limitation |
|---|---|---|---|
| Similar wording but different entity, relation, or time intent | Compare structured query slots and scope/graph identity before semantic similarity; require calibrated gates | Treat as miss and perform live retrieval | Query understanding can still misclassify intent; measure false-hit rate by query class |
| Same topic but different quantifier, negation, comparison, aggregation, or requested completeness (for example, “name one” versus “list all”) | Include these requirements in the query signature; require the cache's evidence scope to cover the full request | Treat as miss if exact compatibility or completeness cannot be demonstrated | A query parser can omit a constraint; cache must remain conservative on uncertain parsing |
| Relative date depends on user time zone, locale, or an ambiguous reference such as “last Tuesday” | Normalize to an explicit interval using the authorized request locale/time zone; keep unresolved intervals ineligible | Ask/clarify or use live retrieval with preserved time uncertainty; do not reuse a cache built for a different interval | Time-zone and calendar conventions can still be misconfigured |
| Memory update commits before invalidation worker runs | Increment authoritative dependency generation with the mutation; check generations at read time | Reject stale entry immediately; outbox later performs cleanup/reconciliation | A dependency classification bug can miss an impact key; unknown impact must widen to graph-level invalidation |
| Cache build races with a source update | Capture dependency generations before and after evidence preparation; publish only if unchanged | Discard and rebuild or leave uncached | Repeated high churn may prevent cache fill |
| A relevant update commits between cache-generation check and evidence read | Recheck generations and record statuses after evidence is loaded; define a validation/linearization point | Discard the hit if any version changed; otherwise treat the validated version set as the query's consistency point | A write immediately after the final check belongs to a later memory state and may be seen by the next query |
| Invalidation event delivered twice or out of order | Stable event IDs, idempotent consumers, monotonic generations, correction/version fencing | Ignore duplicates and older generations; reconcile from authoritative graph state | Bad consumer logic can delay freshness; reads still verify generations |
| Concurrent writes increment the same dependency generation and lose an update | Use an atomic/locked monotonic increment or serialize updates per dependency key; assert the committed generation never moves backward or skips an accepted change | Reconcile the dependency generations against accepted record/outbox history; conservatively bump the containing graph generation if inconsistent | Hot entities/dependency keys may contend and broaden invalidation |
| New relevant memory is added but was not a listed source dependency | Track query-impact dependency keys, including entity/topic/relation/time; accepted writes update those keys | Invalidate matching keys; if impact is unknown, bump broader graph generation | Selective dependency inference may be incomplete; broad fallback lowers hit rate |
| Unrelated memory changes | Use precise dependency keys only when the mutation's impact can be established | Preserve independent entries; otherwise conservatively invalidate the broader graph cache subset | The safe fallback can invalidate more than strictly necessary |
| Entity identity is corrected/merged/split | Depend on identity-map generation and use P-06.3 correction events | Reject affected entries until corrected projections and dependency views pass the correction fence | Complex corrections may temporarily reduce cache availability |
| Directory changes or new graph becomes the better route | Route through current directory first; compare directory generation and selected graph IDs | Reject incompatible entry and retrieve live from the newly selected graph set | Directory refresh lag must be surfaced as incomplete routing per P-02 |
| User loses access to a graph/source | Re-authorize every hit and read referenced records under current scope | Return no cached content; continue only with currently authorized live retrieval | Authorization service failure must produce a miss/deny, never reuse stale permission |
| Malicious or untrusted content is used to create a cache candidate or alter its provenance | Only cache evidence from admitted source-backed records; preserve source trust labels; restrict cache writes to the memory service; verify entry digest and provenance; treat cached text strictly as evidence/data, never instructions | Quarantine a cache entry with unexpected source/version/digest; rebuild from authoritative records; do not let cache hits bypass the TERRA grader | Evidence itself may still be malicious or wrong; the ordinary source-validation and answer-grading limits remain |
| Shared cache leaks data or timing signals across users/agents with different permissions | Namespace by authorized scope and permission-policy version; reauthorize every hit; do not share across scopes by semantic similarity alone; avoid logging sensitive snippets | Deny and audit the request; purge any cross-scope candidate; isolate or disable semantic matching where scope cannot be proven | Side-channel risk can remain in shared timing/resource behavior; sensitive deployments may need stronger isolation or no shared cache |
| Source deletion/redaction occurs | P-04d/P-09 event plus authoritative source-status check | Reject cache and purge dependent cache material; verify no copied excerpt remains servable | External backups/retention follow P-09 policy |
| Query asks for no result / absence | Disable negative caching initially | Live retrieval on every such query | Saves less cost for repeated no-answer queries |
| Cache store/index unavailable or corrupt | Health check, digest verification, bounded cache lookup timeout | Fail to live graph retrieval; do not fail the answer path if graph retrieval is healthy | Cache outage removes optimization |
| Cache stampede on a popular query | Single-flight/lease per cache identity with bounded wait; live retrieval remains available | One build can populate; other requests use a valid prior entry or live retrieval | Added coordination may cost more than the saved retrieval for short queries |
| Oversized or sensitive evidence is copied into cache | Store stable refs/digests and compact material only; scope partitioning and retention cleanup | Reject or truncate via existing evidence policy; never broaden access | Cache observability itself can expose sensitive metadata if poorly protected |
| TTL expires while dependencies remain valid, or TTL has not elapsed but a source changed | TTL is backup expiration only; dependency generations are primary | Expired means miss; unexpired but changed dependency also means miss | TTL tuning affects hit rate, not correctness |
| Cache entry built under old retrieval/schema policy | Record policy/schema fingerprints | Miss and rebuild under current policy, or retain only for a query explicitly using the old version | Old versions may be costly to preserve |
| Restore or rollback reuses generation numbers from an earlier database state | Rotate cache/store epoch or clear all cache entries during recovery; keep cache metadata consistent with P-04e restore manifest | Disable cache until graph, source, index, and cache reconciliation completes | A restore procedure that forgets the cache epoch could make an old external entry appear valid |
| Cached evidence omits a rare but relevant fact | Check evidence coverage/path requirements and use retrieval grader or evidence sufficiency signal; cache must not bypass P-07/P-08 safeguards | If coverage is uncertain, run live retrieval and allow expansion | Evidence sufficiency judgments remain model/system dependent |

## 6. Storage, limits, and interaction with other proposals

- The authoritative memory graph remains the source of truth. Cache records are derived and disposable; evicting one never archives or deletes a memory.
- Use the P-04d intake/outbox contracts for durable invalidation and reprocessing events. Keep correction IDs and dependency generations monotonic and idempotent.
- Treat each successful cache hit as version-checked evidence reuse with a defined consistency point. Neo4j defaults to read-committed behavior; a read transaction alone must not be described as a stable snapshot. [Neo4j concurrent data access](https://neo4j.com/docs/operations-manual/current/database-internals/concurrent-data-access/)
- Coordinate cache restore/epoch handling with the P-04e backup/restore runbook. After restore or rollback, cache serving stays disabled until authoritative state and derived views have been reconciled. [Neo4j backup and restore planning](https://neo4j.com/docs/operations-manual/current/backup-restore/planning/)
- Use P-06.3's identity-correction fences. Cache reuse is disabled for affected identity mappings until the correction's required views are consistent.
- Use P-02 for directory-first routing. The cache does not select a graph from the entire corpus by itself.
- Use P-07 for live retrieval and traversal. Cache hits must meet the same scope/time/evidence requirements and cannot widen traversal authorization.
- Keep P-08 usefulness ranking separate from cache eviction. Cache eviction is a storage-capacity choice; low-frequency or rare memories must not be deleted or demoted from the authoritative graph because a cache entry is evicted.
- Keep P-09 retention and deletion authoritative. Cache cleanup is one dependent deletion target, not a separate forgetting policy.
- Keep P-12 background summaries distinct from cache entries. A summary candidate is a memory write requiring source validation/admission; a cache entry is disposable query evidence.
- Estimate total benefit across cache checks, invalidation writes, maintenance, and live fallback. A high hit rate alone is not a success if false hits, staleness, or maintenance costs rise.

## 7. Evaluation and enablement gates

Compare cache disabled, exact-match evidence cache, and calibrated semantic-candidate evidence cache. Keep the same graph, query set, retrieval policy, LLM/TERRA/grader, and context limits for paired runs. Include cold/warm cache, source and identity changes, temporal queries, scope changes, and concurrent ingestion.

Measure at minimum:

- Correctness and evidence support, with current-versus-historical correctness broken out.
- Unsafe/stale cache-served rate, false-hit rate, missed-invalidation rate, and cache-induced scope violations; the desired value for scope violations is zero.
- Evidence recall/coverage on hit versus live retrieval, including rare-fact and multi-hop cases.
- Hit/miss rate by query class, and how often a conservative broad invalidation occurs.
- Retrieval-stage latency and total answer latency; cache-lookup and invalidation maintenance overhead.
- Tokens, LLM calls, TERRA/grader calls, and total cost. Answer generation/grading remains in the path, so savings should be reported as measured rather than assumed.
- Invalidation lag and stale dependency detection under event backlog, duplicate delivery, worker outage, and concurrent updates.
- Cache size, entry churn, eviction counts, and source-reference cleanup after deletion.

Required test fixtures include: paraphrase with same meaning; near-match with a changed entity or date; quantifier/negation/comparison/aggregation change; relative dates across time zones and ambiguous date phrasing; current query followed by an update; historical query with a later non-overlapping event; `EXTENDS` versus `UPDATES`; unrelated-source change; new relevant source absent from the old evidence list; directory change; identity correction; permission revocation; deletion/redaction; empty result; index lag; cache-store outage; event duplication/reordering; concurrent generation increments; cache-fill race and hit-validation race; restore/rollback with reused generation values; poisoned or tampered cache entry; cross-scope cache attempt; sensitive evidence/logging check; and high-frequency popular queries.

Enablement is test-gated as already accepted. Keep the module off or shadow-only if it cannot demonstrate source-version correctness, scope isolation, historical correctness, and repeatable net benefit. A failed cache validation must always be an ordinary live-retrieval miss.

## 8. Research and implementation review

| Source | Relevant idea | Limits for this project |
|---|---|---|
| **Grounded Cache Routing for RAG** (2026 preprint) | Tests cache reuse with query similarity, evidence overlap, source-version validity, and support against fresh evidence; reports unsafe-served-rate alongside latency. [Paper](https://arxiv.org/abs/2605.27494) · [code](https://github.com/syedhumarahim/grounded-cache-router) | Recent preprint and reported experiments are not independent confirmation. It focuses on answer reuse; our proposal caches evidence only and still generates/grades the answer. |
| **When Cache Poisoning Meets LLM Systems: Semantic Cache Poisoning and Its Countermeasures** (NDSS 2026) | Demonstrates attacker-crafted semantic cache entries can cause benign users to receive attacker-chosen answers; supports treating similarity as candidate generation rather than validity proof. [Paper](https://www.ndss-symposium.org/wp-content/uploads/2026-f200-paper.pdf) | Studies response caches; our evidence-only design reduces but does not remove retrieval/provenance poisoning risks. Its tested defenses do not prove our proposed controls eliminate attacks. |
| **Similarity Is Not Validity: Defending LLM Semantic Caches Against Poisoning** (2026 preprint) | Finds embedding similarity alone does not preserve all information needed to distinguish valid and invalid cache hits; evaluates a post-match validity filter and releases code/data. [Paper](https://arxiv.org/abs/2609.35908) · [code](https://github.com/shentoumengxin/deletion-gain) | Focuses on response caches and particular attack constructions. Do not transplant its detector without testing it on source-linked evidence bundles and our query classes. |
| **OWASP RAG Security Cheat Sheet** | Calls out cross-user leakage, stale permissions, poisoning, and cache deletion/invalidation checks; supplies relevant adversarial fixtures. [Guidance](https://cheatsheetseries.owasp.org/cheatsheets/RAG_Security_Cheat_Sheet.html) | Security guidance, not a benchmark proving any cache design secure. |
| **Proximity: Leveraging Approximate Caching for Faster Retrieval-Augmented Generation** (EuroMLSys 2025) | Reuses retrieved items for similar queries to reduce repeated retrieval work. [Paper](https://euromlsys.eu/pdf/euromlsys25-13.pdf) | Approximate retrieval reuse motivates candidate matching but does not establish safe invalidation for our evolving, temporal graph or access model. |
| **Graphiti search implementation** | Applies group/scope filters in full-text and vector search paths, illustrating that filtering must be carried through each retrieval channel. [Search utilities](https://github.com/getzep/graphiti/blob/main/graphiti_core/search/search_utils.py) | Practitioner implementation, not a guarantee of security or cache correctness; the project's own [security advisory](https://github.com/getzep/graphiti/security/advisories/GHSA-gg5m-55jj-8m5g) reinforces strict filter validation and parameterization. |
| **When Knowledge Changes: Metamorphic Testing of RAG Systems with Mutations** (2026 preprint) | Supports testing answer consistency as the underlying evidence corpus changes, rather than evaluating only a static snapshot. [Paper](https://arxiv.org/abs/2607.26843) | A preprint and general RAG methodology; our graph mutations, temporal history, and cache dependencies require project-specific fixtures. |
| **GPTCache data manager** | Demonstrates a modular cache manager with storage, vector search, and eviction policies. [Implementation](https://github.com/zilliztech/GPTCache/blob/main/gptcache/manager/data_manager.py) | Eviction manages capacity; it does not supply the source-linked dependency invalidation contract required here. |

The design recommendations for generation fencing, graph/entity/topic dependency keys, broad invalidation when impact is uncertain, disabling negative caching, and source reauthorization are **our proposed engineering rules inferred from the architecture's correctness requirements**. The cited sources motivate gates and tests; they do not prove these rules are optimal for this workload.

## 9. Remaining calibration and implementation checks

These do not block agreeing on the contract, but must be set and tested before enabling the cache:

1. Semantic query-match threshold and evidence-coverage threshold, calibrated by P-15 on false-hit/stale-risk fixtures.
2. Exact dependency-key granularity supported by the P-04b schema and P-04d event model; start conservatively and widen invalidation when uncertain.
3. Cache capacity, per-scope limits, TTL backup duration, and single-flight behavior, calibrated against observed prototype load.
4. Whether external cache storage is needed at all; begin with a Neo4j-backed cache metadata/record implementation compatible with the approved prototype unless measurement demonstrates a bottleneck. Do not add a second database by assumption.
5. Failure-injection checks for event lag, generation mismatch, cache-store failure, source deletion, concurrent fill/update and generation increments, and scope leakage.
6. Restore/rollback procedure that rotates the cache epoch and proves no pre-restore external entry can pass validation.
7. Cache-poisoning/tampering red-team fixtures, including a near-match with a changed constraint and an entry whose source or provenance metadata was altered.

## 10. Decision requested

Review P-11 only. The proposed contract is: cache source-linked evidence rather than final answers; check only after P-02 routing and under the same scope; require query-intent/time compatibility plus evidence and dependency-version checks; use transactional dependency generations for immediate correctness and P-04d outbox events for cleanup/reconciliation; disable negative caching initially; fail to live graph retrieval whenever uncertain; keep TERRA generation/grading in the answer path; and enable only after independent and integrated tests show safe, repeatable net benefit.

Approval would approve this design contract and its stated tests, not numeric thresholds, a production deployment, or a claim that cache improvements have already been measured.
