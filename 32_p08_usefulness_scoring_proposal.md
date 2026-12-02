# P-08 Proposal: Evidence-Gated Usefulness Ranking with Rare-Memory Protection

**Milestone:** Prototype readiness, P-08  
**Status:** User-approved 2026-11-30; design complete and test-gated; not implemented.  
**Decision scope:** Specify how retrieval experience may adjust the ranking of otherwise eligible memory evidence, while protecting rare but potentially important memories from being crowded out.  
**Preserved decisions:** P-07 scope, time, evidence, path, and authorization requirements remain primary. Usefulness changes retrieval priority only; it does not change whether a claim is true, current, supported, linked, archived, or deleted. It does not physically reorder the graph. Permanent forgetting and retention are P-09.

## 1. Recommendation

Add a **versioned usefulness signal as a bounded secondary ranking feature** after P-07 has applied scope/time checks and found query-relevant, source-backed candidates. Start with a transparent, reproducible baseline. Evaluate post-answer evidence attribution and under-exposure exploration as optional improvements before enabling them.

Usefulness should answer a narrow question: *When candidates are already relevant and eligible for this query, which evidence has helped answer similar requests before, and which candidates have not had a fair chance to be considered?*

Do not let a historical usefulness score override an exact identifier, required query facet, valid-time condition, source evidence, or P-07 path. New memories begin with a neutral prior. Historical facts do not lose priority merely because they are old. A memory with no exposure history should not be treated as useless.

## 2. Position in the architecture

P-08 operates inside the P-07 retrieval path:

1. P-07 authenticates and filters by scope, routes through the graph directory, finds candidates, checks query/time fit, and constructs the eligible evidence set.
2. P-08 may adjust the order of those eligible candidates using versioned, query-class-aware usefulness and uncertainty/exposure signals. A single global usefulness score must not stand in for value across all query types.
3. P-08 ranks evidence bundles/paths as units where a multi-hop answer requires linked records together; it must not break a P-07-supported path by independently demoting one required edge or claim.
4. P-07 still checks coverage for every requested facet, preserves source/path provenance, applies context limits, and sends evidence to TERRA.
5. After generation and grading, P-08 may record a qualified retrieval outcome for future ranking, but only if the TERRA integration can identify which source evidence supported which answer claim. That per-claim attribution contract must be verified under P-13; an overall pass/fail grade alone does not justify crediting individual memories.

P-08 must not remove candidates required for evidence coverage. If P-07 marks a candidate as necessary to answer a facet or preserve a multi-hop path, P-08 cannot demote it below the evidence-coverage floor. Cache behavior remains P-11; memory archive and deletion remain P-09; background maintenance remains P-12.

## 3. What “useful” means and what may be measured

Keep separate signal fields instead of immediately collapsing everything into one unexplained score:

| Signal | Meaning | Proposed use |
|---|---|---|
| Query/evidence fit | P-07's match to the current query, time, required facet, and supporting source/path | Primary eligibility and ranking basis; P-08 cannot override it |
| Verified support history | Whether a retrieved record was cited or attributed as supporting an answer that passed TERRA's support/time grade | Candidate post-use usefulness signal; update only when the grade and attribution are sufficiently reliable |
| Query-class context | The coarse P-07 query class and, where supported, record family (for example, historical fact, current preference, multi-hop path) | Keep utility query-conditioned; if there is too little evidence in a class, back off toward a neutral prior rather than treating another class's score as equivalent |
| Exposure count | How often a memory version was considered or actually included in answer context | Detect under-exposed candidates; exposure alone is not a positive usefulness label |
| Retrieval outcome | Whether evidence was retrieved, selected, cited, graded as supporting, or followed by correction/abstention | Store as distinct events; do not conflate these different outcomes |
| User feedback | Explicit correction or confirmation, when available and attributable to a specific evidence item | Optional high-value evaluation signal; sparse, noisy, and not required for the core baseline |
| Memory version/type | Stable record ID, version, record family, valid-time range, and provenance lineage | Scope feedback to the evidence version that earned it; prevent credit leaking across changed facts |

Answer text overlap by itself is weak evidence of usefulness. It can miss paraphrase, numerical, short, or multi-hop evidence, and a confident but unsupported answer can create misleading feedback. TERRA's grader is also an imperfect judge. Accordingly, use source/citation linkage and a passed support/time assessment as the initial feedback gate; hold ambiguous, failed, abstained, or grader-unavailable outcomes without increasing usefulness.

## 4. Ranking policy

Compare these stages in order:

1. **P-07 baseline:** exact/lexical/semantic candidate discovery and the selected rank-fusion/path policy, with no P-08 feature.
2. **Bounded usefulness rerank:** among P-07-eligible candidates, use calibrated evidence-fit rank plus a small, capped, query-class-aware usefulness contribution. Keep components visible in logs. The utility feature may break close ties; it may not rescue a candidate that fails scope, time, identity, source, or query-facet checks.
3. **Evidence-bundle preservation:** select path/evidence bundles needed for coverage before applying token-budget trimming; keep required path components together. Compare with item-wise ranking only as an ablation, never as a production choice if it breaks supported paths.
4. **Under-exposure experiment:** add a capped exploration bonus for eligible candidates with little reliable exposure history. Compare against the bounded usefulness rerank and the P-07 baseline.
5. **Optional LLM reranker baseline:** measure a budgeted query-conditioned LLM relevance scorer separately. Do not assume it is worth its added cost or that its score should become persistent usefulness.

Do not set final weights, thresholds, exploration strength, top-k, or exposure rules by intuition. Select them on development data, freeze them, then evaluate on held-out sequential queries. Preserve a cold-start path where all usefulness values are neutral and P-07 behaves unchanged.

## 5. Updating usefulness after a query

Proposed feedback procedure:

1. Record the P-07 eligible candidate pool, ranking/selection position, context-budget cutoff, memory versions, evidence bundles/paths, and which items entered the evidence package. Avoid retaining full query/answer text unless independently required and authorized.
2. Record which source passages were cited or machine-attributed to which answer claims; record the overall TERRA grade separately. P-13 must verify a structured attribution interface before P-08 can perform automatic per-memory learning.
3. Accept positive usefulness credit only when source-backed per-claim attribution is available and TERRA passes the relevant support/time checks. A retrieval hit, inclusion in context, or overall answer pass alone earns no credit.
4. Do not treat “retrieved but not cited,” “not selected,” “not in the candidate pool,” or “not asked about” as negative usefulness labels. Apply negative updates only for an explicitly attributable, reliable irrelevance or user correction signal; an answer correction must not automatically mark every retrieved record as bad evidence.
5. If attribution is uncertain, evidence conflicts, the answer abstains, the grader fails, or service output is malformed, do not update utility. Preserve only permitted minimal diagnostics.
6. Apply small, bounded updates with per-record-version, query-class, scope, exposure, and scoring-policy/version metadata. Prevent one query, one source, or repeated answers from making a memory permanently dominant.
7. New or materially changed versions start neutral unless a verified provenance-preserving operation explicitly transfers a limited prior. Keep the full event/change history auditable and reversible. P-08 does not alter source text or P-09 lifecycle state.

The first implementation candidate should be a deterministic, confidence-gated update. A MEMOIR-style UCB/exploration update is a test candidate, not an automatic adoption. The paper reports benefits on repeated queries over shared LoCoMo stores, but identifies cold-start limits, feedback error risk, and dataset-scale limits. Single-query benchmark success therefore cannot establish that the feedback loop will help this system.

## 6. Rare-memory protection and safeguards

Use **exposure-aware protection**, not a rule that every rare memory is automatically important:

- Define rarity from low exposure or low query frequency, not from an LLM's unsupported judgment that a fact is important.
- Apply exploration only after P-07 has established scope, time, and minimum query/evidence relevance. This prevents unrelated low-exposure nodes from entering the answer context.
- Keep the exploration pool limited to P-07's eligible candidate set and report candidate-generation recall separately: P-08 cannot rescue a rare memory that P-07 never discovered.
- Compare a small capped exploration bonus with a simple minimum-diversity/coverage quota for eligible candidates. Keep the method that improves rare-fact evidence recall without materially reducing common-query answer quality or increasing cost beyond the agreed budget.
- Give exact IDs, rare names, unusual values, and requested historical versions their P-07 retrieval pathways even if their prior usefulness score is low or absent.
- Do not use global recency decay. A fact may be old yet still be the correct answer to a historical question.
- Keep score updates per evidence version. `UPDATES` does not transfer current-fact credit to an obsolete version automatically; `EXTENDS` does not imply either record is more useful. Historical versions remain searchable when time intent requires them.

## 7. Failure cases and mitigation

| Failure case | Mitigation and observable signal | Residual limitation |
|---|---|---|
| Cold-start store or new memory has no feedback | Neutral prior; preserve P-07 ranking; measure cold-start separately | P-08 cannot improve ranking without experience |
| Popular memories dominate and rare facts disappear | Exposure-aware exploration only among P-07-qualified candidates; rare-ID/history tests; track tail/rare-fact recall | Exploration can add noise if its eligibility floor is weak |
| Retrieval is mistaken for usefulness | Record retrieved, selected, cited, and graded-supported as separate states; only qualified support earns positive credit | Citation and grader attribution can still be wrong |
| Overall TERRA grade cannot attribute support to individual memories | Require a verified per-claim/source attribution adapter under P-13; until then, leave automatic per-item usefulness updates disabled and retain P-07 baseline behavior | A whole-answer grade cannot identify which memory deserves credit |
| Utility learned for one question type harms another | Maintain query-class/record-family-aware statistics with a neutral-prior backoff; evaluate each class and current/historical intent separately | Sparse classes may not have enough observations to learn stable utility |
| Candidate-level ranking breaks a multi-hop evidence chain | Rank and budget complete path/evidence bundles; retain all required supporting links; measure path completeness after context packing | A bundle can consume more context than independent top-ranked items |
| Exposure logs create survivorship or position bias | Record eligible candidates, ranks, cutoffs, and selection events; do not treat unseen candidates as failures; test limited exploration and stratified coverage | Memories outside P-07's generated candidate pool remain unobserved |
| A confident but incorrect answer reinforces irrelevant evidence | Require P-07 source trace and TERRA support/time grade; no credit after failure, ambiguity, or abstention; audit false-positive credit | A grader may confidently misjudge support |
| Repeated queries or one source inflate a score | Bounded per-query updates, source-lineage accounting, exposure normalization, and holdout tests with repeated paraphrases | Coordinated or highly repetitive use can still bias observed utility |
| Recency suppresses historical truths | No general age-based penalty; query time intent and P-07 temporal validity remain decisive | Vague or missing dates remain a P-07 limitation |
| `UPDATES`, `EXTENDS`, merges, or splits transfer stale credit | Version-scoped utility; explicit, auditable transfer only when evidence is preserved; otherwise reset to neutral | Version mappings may be incomplete |
| User feedback is missing, contradictory, or manipulative | Treat feedback as optional; identify its source and confidence; do not let unverified feedback overwrite source truth | Feedback sparsity limits learning |
| LLM/reranker cost or latency erases benefit | Keep deterministic baseline; cap calls; measure retrieval-only and total TERRA cost/latency | Value may vary by model and query distribution |
| Cached answer/score appears to be fresh feedback | P-11 cache hits are not new independent usefulness observations unless an actual answer outcome is graded and attributable | Cache and attribution integration needs testing |
| Scope or privacy leaks through feedback records | Key events by authorized scope and opaque IDs; do not store unnecessary full queries/answers; honor P-09 deletion and retention | Logging policy and access controls are dependencies |
| Score becomes an implied truth/confidence label | Keep utility separate from source confidence, temporal validity, and P-07 relevance; never expose it as factual certainty | Users may still misread internal ranking signals if surfaced carelessly |
| Model, grader, prompt, or scoring-policy changes make old feedback incomparable | Version feedback by model/prompt/policy; revalidate on a held-out slice after changes; quarantine or reset incompatible statistics rather than mixing them silently | Recalibration adds work and may temporarily reduce learned benefit |
| High-value one-off memory remains low-ranked forever | P-07 exact/lexical/semantic pathways and bounded exploration; measure rare-event and one-shot fact slices | Without known future queries, utility cannot predict every one-off need |

## 8. Evaluation plan

Use chronological query streams so no future feedback is visible to earlier queries. Split by conversation/store, not randomly by individual query, to prevent leakage between a memory's earlier and later uses. Include cold-start and repeated-query settings; current and historical questions; multiple query classes and record families; rare/one-off facts; paraphrases; multi-hop evidence paths; and distribution shifts in question mix. Compare with the same graph, P-07 retriever, answer model, TERRA grader, context/token budget, and hardware:

1. P-07 retrieval baseline with no usefulness feature.
2. Generative Agents-style static relevance/recency/importance score as a historical baseline; do not copy its equal-weight settings as defaults.
3. P-07 plus bounded deterministic usefulness reranking.
4. P-07 plus confidence-gated post-answer usefulness attribution.
5. P-07 plus capped exposure-aware exploration (including a MEMOIR-style UCB candidate).
6. Budgeted LLM reranking / EARM-style amortized relevance as an optional comparison, only if its implementation and data assumptions fit the prototype.

Measure: overall and per-query-class answer accuracy; source-backed evidence Recall@k, MRR/nDCG, and required-facet/path coverage after context packing; rare/one-off fact recall and common-fact quality; historical/current accuracy; abstention and false-answer rates; score calibration and feedback precision; cold-start versus repeated-query performance; exposure and position bias; missed-candidate rate from P-07; tokens, model/grader calls, latency, and total cost; and regressions by record family, scope, source lineage, language/modality where represented, and memory age. Report confidence intervals, per-store results, paired ablations, and all thresholds. Version the answer model, grader, prompts, score policy, and corpus split. Do not claim value from an offline ranking metric alone: verify downstream answer quality and evidence support.

MEMOIR's reported LoCoMo result is promising but does not establish general benefit: its paper notes feedback/cold-start limits and that lexical attribution can miss paraphrastic, numerical, or short evidence. EARM reports a different approach that amortizes LLM relevance scores through a causal query-memory matrix; it adds state and has its own model/data/configuration assumptions. Evaluate both as research baselines, not inherited guarantees.

## 9. Research basis and what is adopted

- **Generative Agents: Interactive Simulacra of Human Behavior** (UIST 2023) combines relevance, recency, and LLM-assigned importance for memory retrieval. Adopt as a transparent historical baseline only; do not copy equal weights or let recency erase historical truth. [Paper](https://arxiv.org/abs/2304.03442), [official code](https://github.com/joonspk-research/generative_agents).
- **AMV-L: Lifecycle-Managed Agent Memory for Tail-Latency Control in Long-Running LLM Systems** (2026 preprint) treats utility as a continuously updated resource signal and bounds a tier-aware retrieval working set. Its lifecycle/promotion/eviction scope is broader than P-08. Adopt the idea that value should be measured over use; do not adopt tier eviction here because P-08 only ranks eligible evidence and P-09 owns archive/deletion. No public project repository was located during this review. [Paper](https://arxiv.org/abs/2603.04443).
- **MEMOIR: A Training-Free Memory Lifecycle for Long-Horizon LLM Agents** (2026 preprint) attributes answer support after retrieval, uses a count-based exploration bonus, and checks preservation before consolidation. Adopt these as testable post-use credit and rare/exposure protection candidates. Do not assume its reported LoCoMo gains transfer; it reports cold-start, feedback reliability, and lexical attribution limitations. [Paper](https://arxiv.org/abs/2611.07631), [official code](https://github.com/AnandMayank/MEMOIR).
- **The Retriever Should Remember: Experience-Amortized Reranking for Long-Term Agent Memory** (EARM, 2026 preprint) reuses query-memory relevance observations via causal matrix completion to reduce repeated LLM scoring. Treat as a cost/quality experimental baseline if compatible with our scoped graph records; it is not required for P-08 and does not prove memory usefulness scores should control truth or retention. [Paper](https://arxiv.org/abs/2608.22767), [code](https://github.com/FengQi-HITSZ/earm).

## 10. Decision and remaining calibration

The user approved the P-08 boundary and proposal on 2026-11-30: P-07 eligibility remains primary; usefulness is bounded, version- and query-class-scoped, and secondary; evidence paths are ranked as complete bundles when needed; automatic credit requires per-claim/source attribution plus TERRA support/time grading, which must first be verified under P-13; exposure-aware protection is tested only among eligible candidates; cold-start follows P-07 unchanged; and feedback never changes factual truth, temporal validity, graph structure, or P-09 retention. The proposed baselines, failure mitigations, and evaluation measures are accepted as test-gated.

P-08 is approved and test-gated. Exact formulas, weights, confidence thresholds, minimum-coverage rules, exposure policy, and whether deterministic feedback, UCB, EARM-style reranking, or any usefulness feature improves results remain open until measured. This proposal does not reopen P-07, P-09, P-11, or the deferred agent extension; implementation and measured benefit remain outstanding.
