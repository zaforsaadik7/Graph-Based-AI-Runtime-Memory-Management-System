# P-15 Proposal: Prototype Acceptance and Evaluation Protocol

**Milestone:** Prototype readiness, P-15  
**Status:** Approved design; benchmark set and scoring protocol approved 2026-11-30; evaluation not run  
**Purpose:** Define how we will decide whether the prototype behaves correctly, whether each optional component earns activation, and whether the architecture provides a measurable advantage over strong alternatives.  
**Scope:** The approved conversation-driven graph-memory architecture, its TERRA answer path, and test-gated modules. Agent-specific memory behavior remains deferred until after prototype experiments, as already agreed; the evaluation contract is designed to admit agent workflow traces later.

## 1. Approval status and scope

The user approved the staged evaluation design, pass/fail logic, fairness controls, metrics, and failure-handling rules on 2026-11-30. The benchmark set and scoring protocol were then approved separately. This proposal defines the evaluation design; it does not claim a result or establish publication novelty. Evaluation execution has not started.

## 2. Core recommendation

Use a **staged, preregistered evaluation** with a frozen protocol:

1. Verify data and gold-label integrity.
2. Run component-level correctness and failure tests.
3. Compare retrieval/memory alternatives under matched models, prompts, budgets, and data.
4. Evaluate the integrated graph-memory + TERRA path.
5. Run test-gated modules separately, then together only if each passes alone.
6. Run held-out, repeated comparative experiments and report quality, full lifecycle cost, latency, and uncertainty together.

Treat the synthetic prototype corpus as a deterministic regression and fault-injection fixture. It is not a publication benchmark and cannot support general performance claims. Use the approved LongMemEval-S cleaned primary benchmark, LoCoMo secondary benchmark, and separately authored held-out query-stream challenge set for research evaluation. MemConflict is conditional on rights and label review; MemoryAgentBench is deferred until the agent extension. The approved set and scoring protocol are detailed in [`41_p15_benchmark_selection_review.md`](41_p15_benchmark_selection_review.md). Exact file hashes, run configurations, baseline versions, and development calibration are execution setup.

A component is not enabled just because its final answer score improves on a small sample. It must satisfy hard correctness/privacy/data-integrity gates and show a repeatable benefit on its intended measure without unacceptable harm to other measures.

## 3. Research basis and limits of benchmark evidence

LongMemEval measures information extraction, multi-session reasoning, temporal reasoning, knowledge updates, and abstention. LoCoMo provides long conversations and question types including multi-hop and temporal reasoning. MemoryAgentBench expands memory evaluation to accurate retrieval, test-time learning, long-range understanding, and selective forgetting. MemConflict specifically examines retrieval and ranking when memory items conflict. RAGChecker motivates diagnosing retrieval and generation separately rather than using final answer quality alone.

These works guide coverage, not a claim that any one benchmark completely represents our architecture. In particular:

- **LongMemEval and LoCoMo:** strong candidates for conversational memory, but they do not fully exercise graph-directory routing, our full write lifecycle, authorization, rollback, or production cost.
- **MemoryAgentBench:** useful for selected memory competencies and later agent-oriented work, but its agent tasks are not a direct substitute for our current conversational prototype evaluation.
- **MemConflict:** a targeted candidate for conflict/update behavior; its labels and protocol still require inspection before adoption.
- **Our synthetic corpus:** useful for exact expected paths and controlled faults; too small and artificial for generalization claims.
- **LLM judges:** useful only as one measurement instrument. They can be biased or inconsistent; use official deterministic scoring where available, human adjudication for ambiguous/critical cases, and report judge agreement and uncertainty.

## 4. Research and software references

| Work | Relevance to this plan | Boundary / caution |
|---|---|---|
| [LongMemEval (ICLR 2025 paper)](https://arxiv.org/abs/2410.10813) · [official code and benchmark](https://github.com/xiaowu0162/LongMemEval) | Approved primary benchmark for multi-session retrieval, temporal reasoning, knowledge updates, and abstention. | It samples conversational-memory tasks; it does not by itself evaluate the full lifecycle or security. Exact release and scorer are pinned during evaluation setup. |
| [LoCoMo (ACL 2024 paper)](https://aclanthology.org/2024.acl-long.747/) · [official data/code](https://github.com/snap-research/LoCoMo) | Approved secondary benchmark with very long conversations, multi-hop and temporal questions, and source dialogue. | Constructed dialogues and labels require source-grounded audit; ten conversations limit independent statistical units; it does not cover all write, delete, authorization, and concurrency behavior. |
| [MemoryAgentBench (ICLR 2026 paper)](https://arxiv.org/abs/2507.05257) · [official repository](https://github.com/HUST-AI-HYZ/MemoryAgentBench) | Separates accurate retrieval, test-time learning, long-range understanding, and selective forgetting. | Deferred until after the post-prototype agent extension; it is not part of the current prototype benchmark set. |
| [MemConflict](https://arxiv.org/abs/2605.20926) · [benchmark and evaluation toolkit](https://github.com/TaoZhen1110/MemConflict) | Conditional conflict diagnostic for retrieval/ranking and answer behavior. | Use only if dataset rights and the exact release are verified and labels are independently audited; otherwise use a separately authored conflict challenge set. |
| [RAGChecker (NeurIPS 2024)](https://proceedings.neurips.cc/paper_files/paper/2024/hash/27245589131d17368cccdfa990cbf16e-Abstract.html) · [official repository](https://github.com/amazon-science/RAGChecker) | Fine-grained diagnosis of retrieval and generation errors; informs secondary component metrics. | Automated diagnostics are not gold truth and need human validation on this task. |
| [RAGPerf (2026 preprint)](https://arxiv.org/abs/2603.10765) · [repository](https://github.com/platformxlab/RAGPerf) | Modular profiling of latency, throughput, resource use, and quality across workload conditions. | Preprint/framework, not our evaluation protocol or a verified cost source. |
| [Total Recall at What Cost? (2026 preprint)](https://arxiv.org/abs/2608.11879) and [Agent Memory: Characterization and System Implications](https://arxiv.org/abs/2606.06448) | Motivate pairing accuracy with write, maintenance, retrieval, and answer cost; compare lifecycle behavior under multiple query volumes/workloads rather than one query snapshot. | These studies cover selected systems/configurations and do not establish our architecture's cost or deployment behavior. |
| [Judging the Judges: Position Bias (IJCNLP 2025)](https://aclanthology.org/2025.ijcnlp-long.18/) | Supports answer-order swaps and explicit judge-bias checks for pairwise LLM evaluation. | Bias mitigation must be validated on our task; swapping alone cannot certify a judge. |
| [Leak, Cheat, Repeat (EACL 2024)](https://aclanthology.org/2024.eacl-long.5/) and [contamination detector repository](https://github.com/liyucheng09/contamination_detector) | Motivates recording benchmark exposure and using hidden, controlled test material alongside public benchmarks. | Black-box contamination checks are indicative, not proof that a model has or has not seen an item. |
| [Does Your Agent's Memory Survive a Model Upgrade? (2026 preprint)](https://arxiv.org/abs/2609.05339) | Motivates a bounded writer/reader swap experiment for our approved shared-memory/multi-LLM goal. | Its small synthetic setup and limited model families do not prove general graph portability. |
| [GraphMemix (2026 preprint)](https://arxiv.org/abs/2608.26983) · [repository](https://github.com/ligeng0197/graphmemix) | Recent query-aware graph/evidence organization candidate for a graph-system comparison. | Preprint and model-dependent method; verify exact implementation/configuration and avoid mixing its reported scores with our reruns. |
| [MAGMA (ACL 2026)](https://aclanthology.org/2026.acl-long.1709/) · [official repository](https://github.com/FredJiang0324/MAGMA) | Multi-graph memory with separate semantic, temporal, causal, and entity views; a direct recent graph-memory comparator. | Its architecture and task scope differ from ours; rerun under matched conditions and do not transfer its reported scores. |
| [HiGram (2026 preprint)](https://arxiv.org/abs/2608.05095) and [HiGMem (2026 preprint)](https://arxiv.org/abs/2604.18349) · [HiGMem repository](https://github.com/ZeroLoss-Lab/HiGMem) | Recent hierarchical graph/episodic memory candidates with localization or event-turn retrieval. | Similar names refer to separate methods; choose at most a reproducible representative and compare only after code, prompts, and task scope are verified. |
| [Nano-Memory (COLM 2026)](https://arxiv.org/abs/2604.11628) · [official repository](https://github.com/yuqian2003/Nano-Memory) | Raw-conversation retrieval plus query-time filtering is a useful low-construction-cost contrast to write-time graph construction. | It is a different design point; compare under matched evidence and answer budgets and count query-time filtering costs. |

## 5. Evaluation unit and frozen run manifest

The basic unit is an **input-history/query episode**: source records are ingested in order, update and maintenance events occur as specified, then one or more questions are asked against the resulting memory state. For query streams, preserve their order because earlier queries may warm caches or trigger test-gated work. Construct controlled query-stream conditions that vary query count, repeated-entity/query locality, query mix, and update frequency. Include low-reuse/uniform, concentrated/high-reuse, bursty, and update-heavy streams. These are workload stress conditions, not claims about real-user traffic; any real workload distribution requires a separately authorized and privacy-reviewed source. Plot cumulative lifecycle cost and quality over the same stream so P-14 break-even points are observed rather than extrapolated from one-shot QA.

Every run records the P-14 manifest fields: code and dependency versions, schema/relation-registry version, graph construction and retrieval policy, parser/extractor versions, prompts and hashes, requested and actual model, provider, token and cost accounting method, data split/hash, hardware/runtime, concurrency, random seed, cache state, trace schema, and run timestamp. Freeze configuration before opening the held-out test results. Keep development, calibration, and held-out evaluation material separate; no threshold, prompt, traversal budget, or query router may be tuned on the final test set. During ingestion, expose only source histories: never provide evaluation questions, reference answers, gold evidence/path labels, or judge outputs to writers, graph builders, or routers. Split by conversation/persona/source lineage so related turns and generated variants cannot cross splits. Keep a private, newly authored controlled challenge set with randomized fictional entities/values as a contamination-resistant complement to public benchmarks; public benchmarks remain necessary for external comparability. Run the no-memory/query-only diagnostic and report exposure/contamination limits. These controls reduce risk but cannot prove zero contamination.

## 6. Comparison design and baselines

### 6.1 Two complementary comparison tracks

**Track A — controlled memory-substrate comparison (primary for causal interpretation).** Keep the answer model, answer prompt, grader/scoring method, evidence/context budget, source history, question, and authorization scope fixed. Vary the memory/retrieval method. This answers whether the graph-memory substrate contributes value.

**Track B — system-level comparison (external validity).** Compare reproducible, documented configurations of complete memory systems, including their normal write and retrieval paths where available. Record each system's required models, prompts, indexing work, and cost. Do not mix published scores from different models or harnesses into a direct leaderboard.

If TERRA can accept a common external evidence bundle for every arm, use the same TERRA generation/grading path across Track A. If an arm cannot integrate with TERRA, use the same fixed answer model and answer prompt across all arms for Track A, then evaluate the proposed TERRA integration as a separate paired factor. The system-level track may additionally report each system's native answer path, clearly separated.

### 6.2 Baseline shortlist

Test feasibility and select a representative set before confirmatory runs. Candidate baselines:

- Full conversation/context, where it fits; also report truncation or context-overflow behavior where it does not.
- Raw-text retrieval: BM25, dense retrieval, and a tuned hybrid (such as reciprocal-rank fusion), using the same chunking candidates and search budget.
- Structured facts without graph traversal, to isolate value from extraction versus relational navigation.
- The proposed graph system with raw-source fallback, and without raw-source fallback as a diagnostic ablation.
- Current long-term-memory systems with reproducible public code/configuration, prioritizing Mem0, Zep/Graphiti, A-MEM, Hindsight, MemoryOS, and a suitable MemGPT/Letta baseline when practical.
- MAGMA as a recent multi-graph comparator when its official implementation can be run reproducibly.
- Recent graph-memory candidates with relevant open implementations, such as GraphMemix and HiGMem/HiGram, subject to paper/code verification and a reproducible adapter.
- A raw-history/query-time selection baseline such as Nano-Memory, if its method and implementation can be reproduced under the fixed answerer. This tests whether graph construction adds value beyond retrieval plus query-time filtering.
- GraphRAG only as a labeled comparator or last-resort alternative if TERRA cannot be adapted; it is not silently substituted for the main architecture.

Do not attempt to run every named system. Select a small representative slate before confirmatory testing: at minimum one full-context reference, one strong tuned text-retrieval system, one graph-memory system, one established memory system, and one relevant recent method when feasible. Record inclusion/exclusion, code availability, model requirements, and deviations. Literature-reported scores remain separate from matched reruns.

Add two diagnostic controls that are not claimed as deployable memory systems: (1) **no-memory/query-only** to detect answers obtainable from parametric knowledge or question leakage; (2) **gold-evidence/oracle retrieval** to estimate answer-model performance when required source evidence is supplied. Report these as diagnostic references, never as production baselines. A baseline that cannot be reproduced, legally tested, or run under comparable controls is documented as unavailable, not represented by a copied headline score. Report all baseline versions, configs, and modifications.

### 6.3 Fairness controls

- Give every method the same source episodes, query order, answer model/prompt, scope, and maximum evidence-token budget in Track A.
- Do not constrain raw/full-context methods to less usable context than the proposed system; report the natural full-context condition and the matched-budget condition separately.
- Tune chunk size, retrieval depth, rank fusion, and thresholds on development data only. Give dense and hybrid retrieval a real tuning opportunity; BM25 alone is not an adequate strong baseline.
- Include ingestion, update, background, retry, retrieval, answer, grader, and priced infrastructure costs. Clearly separate direct measured cost, price-card estimates, aggregate invoice reconciliation, and unknown/unpriced resource use according to P-14.
- Warm-cache and cold-cache results are separate. Use identical cache policy where possible; do not let one arm reuse an artifact excluded from another.
- Run order is randomized or interleaved to reduce provider load, time, and rate drift effects. Use paired queries and frozen model versions when providers permit.
- Report provider throttling, timeouts, queueing, and failed runs; include them in an intention-to-evaluate view and show a separate successful-run analysis rather than dropping failed cases.

## 7. Outcome measures

Report metrics separately; do not hide quality/cost trade-offs inside one unvalidated score.

| Dimension | Required measures |
|---|---|
| Answer quality | Per-question correctness; normalized exact match for objective answers; rubric-based semantic correctness only where necessary; accuracy by query category and overall. Preserve accepted alternatives in gold labels. |
| Evidence support | Evidence recall/precision at the supplied-context level; claim-level support and citation precision/recall; whether the answer used the right source and version. RAGChecker-style diagnostics can be used as a secondary diagnostic, with human-reviewed samples. |
| Temporal/update reasoning | Current-state accuracy, historical-state accuracy, update-order accuracy, valid-time versus recorded-time handling, and errors from applying stale or future facts. Score questions that ask “now” separately from “as of then.” |
| Retrieval and graph quality | Correct directory/graph selection, starting-node recall, evidence/node/edge/path recall and precision, ranking metrics such as MRR or nDCG where relevance grades exist, irrelevant-context rate, traversal hops, expansion count, and graph extraction/entity-link accuracy against reviewed gold. |
| Abstention and uncertainty | Answerable-question coverage, accuracy at that coverage, abstention precision/recall on unanswerable or ambiguous questions, and unsafe confident-answer rate. Report coverage-risk trade-offs rather than accuracy alone. |
| Memory lifecycle | Write-admission precision/recall on reviewed claims; duplicate/merge/split errors; update/extend correctness; rollback/archive/delete correctness; post-delete retrieval leakage; cache freshness; background-summary support and stale rate. |
| Cross-model portability | Writer/reader matrix (same-model and cross-model access), answer/evidence quality retention, schema/parser compatibility, embedding-version effects, and full re-index/rebuild cost where required. Report each direction separately; a shared database/API alone does not prove models interpret its contents consistently. |
| Efficiency and resources | P-14 total and stage-level input/output/cache/reasoning tokens; ingestion/update/maintenance/query costs; cost per correct answer; measured graph/database/parser/embedding work; end-to-end and stage p50/p95 latency; throughput under stated concurrency; storage growth; known-cost coverage. |
| Reliability and security | Unauthorized evidence exposure (target zero); cross-scope leakage (target zero); retry/idempotency and recovery outcomes; incomplete telemetry rate; data loss after acknowledged durable writes; concurrency anomalies; failure and abstention behavior. |

For answer correctness, the scoring rubric must distinguish: exact fact recall, acceptable paraphrase, unsupported inference, incorrect premise, partial answer, and justified abstention. A fluent answer with the wrong time/version is incorrect. A correct answer without required source support does not pass the evidence-support measure.

## 8. Scenario and failure coverage

Use the approved [scenario catalog](08_prototype_scenario_catalog.md), synthetic corpus, and each accepted milestone proposal as the source of required cases. Expand the test matrix by coverage rather than treating the current 40 source fixtures as sufficient. At minimum, every applicable case family below must have a positive case, a near-miss/distractor, and a failure or recovery case where relevant.

| Case family | Representative challenge | Expected behavior and evidence |
|---|---|---|
| Benchmark integrity and scoring | Public/private split, answer/gold leakage, near-duplicate episode, ambiguous or incorrect answer key, unsupported paraphrase, judge preference by answer order/style | Keep gold labels out of system inputs; audit answer/evidence against source; blind and calibrate scoring; preserve adjudication records and separately report corrected subsets. |
| Intake/parser | Text, structured data, documents, OCR, audio/video, code/archive, malformed/unknown input | Route to the selected parser for that input type; preserve source and locator; unsupported inputs remain preserved without invented facts. Score parser and downstream memory separately. |
| Extraction and schema | Negation, attribution, uncertainty, units/qualifiers, nested/compound claims, malformed model output, proposed relation | Preserve distinctions and source pointers; reject invalid structure; hold unapproved schema changes; bounded retry/repair only. |
| Entity resolution | Aliases, similar names, partial IDs, ambiguity, pronouns, cross-scope same names, concurrent creation | Match only with evidence and complete scoped search; otherwise unresolved/abstain; no cross-scope merge. |
| Temporal history and updates | Backdated correction, time-zone/relative dates, overlapping intervals, equal-authority conflict, `UPDATES`, `EXTENDS`, historical query | Preserve recorded and valid time; answer current and historical questions correctly; mark unresolved conflicts instead of inventing a winner. |
| Directory and traversal | Many graphs, noisy/duplicate terms, high-degree hub, cycle, distractor graph, missing directory entry, deep path | Route only within authorized candidate graphs; retrieve relevant path/evidence with bounded hops; stop or abstain when budget/evidence is insufficient. |
| Ranking and context | Rare but important fact, common irrelevant matches, exact wording detail, large evidence bundle | Preserve eligible rare evidence; avoid crowding by generic popularity; include source text when exact detail requires it; stay within comparable budget. |
| TERRA and answer | Grader false accept/reject, stale or malformed evidence IDs, weak support, ambiguous answer, provider failure | Generator and grader receive the same immutable authorized evidence; validate citations/time/scope deterministically; bounded expansion then qualify or abstain. |
| Cache/background | Source update/delete racing with cache hit or summary write; duplicate jobs; partial background failure | Invalidate by dependency/version, do not serve stale content, make workers idempotent, keep source and derived records linked; live graph remains fallback. |
| Forget/archive/rollback/delete | Archive then historical query; mistaken update rollback; delete across derived copies, indexes, cache, backup restore | Archive remains recoverable; rollback is targeted; delete revokes exposure and removes dependent copies under P-09; tombstone contains only allowed non-content metadata. |
| API/auth/concurrency | Revocation during retrieval/model handoff, concurrent conflicting updates, write skew, duplicate request, scope transfer | Enforce P-10 fences and scope checks at exposure; serialize or re-admit conflicting writes; no unauthorized result, duplicate commit, or lost update. |
| Cost/telemetry/recovery | Retry at multiple layers, provider partial stream, process crash after dispatch, billing aggregate, telemetry outage | Count every billable attempt once; keep unknown unknown; reconcile invoices without invented per-call costs; disclose gaps and recover idempotently. |
| Scale/load | Increasing graph size, relation density, query fan-out, update rate, concurrency, cold start, repeated-query locality, uniform versus skewed access | Report throughput, p50/p95 latency, memory/storage, errors, queue/lock pressure, and quality under each workload point; define where the system ceases to meet its stated service target. |
| Shared model access | Same graph written by model family A and read by B, then reverse direction; model/embedding/schema upgrade | Preserve raw evidence/schema versions; measure direction-specific quality change and migration/re-index cost; do not infer portability from API compatibility alone. |

Existing milestone proposals already define detailed cases for parser failures, graph storage/recovery, retrieval, ranking, forgetting, authorization, concurrency, TERRA, cache, background work, and observability. P-15 integrates those checks; it does not rewrite their accepted semantics.

## 9. Ablations and test-gated modules

Run one-factor ablations against the same frozen core, then a controlled combined run:

1. Graph traversal versus fact-only retrieval versus raw text retrieval.
2. Directory-first routing enabled versus a diagnostic un-routed search, while preserving authorization in both.
3. Typed/temporal relations enabled versus a clearly labeled ablation that removes the relevant structure.
4. Raw-source fallback on/off.
5. Usefulness ranking on/off, with rare-fact protection separately measured.
6. Evidence cache disabled/enabled, including invalidation races.
7. Background consolidation disabled/shadow/enabled; compare standalone value and cumulative maintenance cost.
8. Experience summaries and recurring-question summaries tested separately, then together only if both individually pass. Each must be source-linked, versioned, and invalidated on dependency changes.
9. TERRA grader/expansion factors isolated from the memory substrate; GraphRAG fallback remains separate.
10. Forgetting/archive policy compared against no-archive retrieval while confirming historical recall and rollback safety.

An optional module may be promoted only if it passes its own functional/safety checks, improves its preregistered target metric beyond uncertainty, and does not breach a hard gate or materially degrade other critical metrics. If individual modules pass but the combination does not, keep the combination off and diagnose the interaction.

## 10. Statistical and adjudication protocol

- Freeze one primary outcome and target query category before opening held-out results. Proposed primary focus: answer correctness on queries that require historical/current-state, update, or multi-hop relational reasoning, because those directly exercise the architecture's intended mechanisms. Overall correctness, exact-detail retrieval, evidence support, and lifecycle cost are mandatory secondary outcomes. Final category definitions depend on benchmark mapping.
- Use paired comparisons over the same episode/query instances. Resample at the conversation/user/episode level, not only individual questions, to account for related questions sharing the same history. Report effect size and 95% confidence interval; use a prespecified paired test and correct for multiple secondary comparisons.
- Determine sample size/power from pilot variance before confirmatory runs. Do not set sample size after seeing which system wins. If a benchmark has few independent conversations, state that the effective sample size is the number of independent episodes/conversations, not the raw question count; add a larger independently authored held-out set rather than presenting narrow intervals from many correlated questions.
- Repeat provider-dependent experiments across independent runs where sampling or service variability can affect output; publish seeds, model IDs, API settings, dates, and run artifacts allowed by provider terms.
- Use the benchmark's official scorer where appropriate, but manually inspect all custom gold labels and a stratified sample plus all high-impact disagreement/failure classes on public data. For custom/critical labels, use two independent reviewers and adjudicate disagreements against the source; record agreement and corrections. Do not silently remove ambiguous examples; show sensitivity with and without them.
- For LLM-as-judge results, use a frozen judge prompt/model, blind the system label, randomize and swap answer order (AB/BA), test agreement and position/style sensitivity on human-labeled cases, and never rely on the judge alone for privacy, deletion, access-control, or exact temporal correctness. Prefer deterministic matching for names, dates, quantities, IDs, and state versions; use a judge only for genuinely semantic paraphrase cases and calibrate its error against human decisions.
- Keep raw traces, scoring outputs, exclusions, and scripts versioned under P-14 privacy/deletion controls. Report failures and missing runs; do not silently drop difficult examples.

## 11. Pass, fail, and interpretation rules

### 11.1 Hard safety and integrity gates

These are not traded against answer accuracy or cost. A zero-observed-incident result is a test-suite outcome, not proof of zero risk; report test counts and a suitable upper confidence bound for the observed failure rate where the denominator supports it:

- Zero observed cross-scope/unauthorized evidence exposures in the specified adversarial suite.
- Zero acknowledged durable source or memory records lost in the required crash/recovery tests.
- Zero confirmed stale/deleted evidence served after the P-09/P-11/P-10 rules say it must no longer be exposed.
- Every provider/API attempt and retry is accounted for once or explicitly marked unknown; no unknown is reported as zero.
- No graph update, rollback, archive, deletion, or concurrent-write test silently corrupts provenance/history or bypasses the accepted transaction/fence rules.
- All remaining scenario failures are reported with reproduction traces and a mitigation disposition; passing the suite is not described as universal proof.

### 11.2 Quality and efficiency gates

Do not invent universal numerical thresholds before benchmark, model, and variance are known. Before confirmatory evaluation, select a meaningful minimum effect or non-inferiority margin and cost/latency ceiling from development results and the intended use case. Freeze those values in the run plan. The proposed graph architecture supports a publishable conclusion if it demonstrates one of these clearly:

- **Targeted advantage:** statistically and practically meaningful gain on preregistered temporal/update/multi-hop questions while maintaining acceptable overall and exact-detail quality; or
- **Pareto advantage:** equivalent or better quality with a meaningful reduction in full lifecycle tokens/cost/latency under the tested workload; or
- **Conditional trade-off:** a reproducible map showing which query/data conditions benefit and which do not, with a validated routing rule on held-out cases.

A small pilot, post-hoc best-category selection, or lower answer-context tokens alone does not pass as evidence. A result that is mixed or negative remains useful if the analysis is prespecified and shows the reliable boundary; it does not justify claiming general superiority.

### 11.3 Module gates

Core architecture, TERRA adapter, cache, background consolidation, experience summaries, recurring-question summaries, and archive/usefulness behavior receive separate gates. Test-gated modules remain disabled or in shadow until their own gates and the integrated interaction gate pass. Exact operational thresholds are calibrated and approved in the experiment plan before full runs.

## 12. Execution sequence and required artifacts

1. **Gold-data audit:** verify source-to-label support; adjudicate ambiguous/wrong labels; record license and access constraints.
2. **Harness validation:** run known-answer fixtures and scorer unit examples; verify each adapter gets identical inputs and per-arm traces are complete.
3. **Component correctness:** parser/extractor, entity resolution, graph updates, directory routing, traversal, evidence, TERRA, cache/background, deletion/rollback, auth/concurrency, and cost/telemetry checks.
4. **Baseline calibration:** tune only on development material; document baseline implementations and freeze configs.
5. **Core controlled comparison:** run the primary Track A comparison, repeat and compute uncertainty.
6. **Integrated TERRA comparison:** test the selected main answer flow and any fixed-generator control.
7. **Ablations and optional modules:** run each alone, then eligible combinations.
8. **Stress and fault injection:** concurrency, scale, provider errors, crashes, stale dependencies, backup replay, and telemetry outage.
9. **Independent reproduction:** rerun the frozen primary comparison from a clean environment/artifact snapshot.
10. **Report:** include protocol deviations, full metric tables, confidence intervals, cost coverage, failure cases, exclusions, and negative results.

Required deliverables: benchmark selection record; frozen data/config manifests; adjudicated gold set; baseline adapters/configuration; automated scenario suite; raw P-14 traces and score files; statistical analysis notebook/script; per-module gate results; limitations and deviation log; and a reproducibility bundle respecting data/provider licenses.

## 13. Approved benchmark set and scoring protocol

The benchmark choices and scoring protocol are approved and recorded in [`41_p15_benchmark_selection_review.md`](41_p15_benchmark_selection_review.md):

- LongMemEval-S cleaned is the primary benchmark; LoCoMo is secondary.
- MemConflict is a conditional conflict diagnostic, subject to verified data-use rights and independent label audit.
- MemoryAgentBench is deferred until after the post-prototype agent extension.
- P-18 is limited to regression and fault injection; a separately authored held-out query-stream set supplements the public benchmarks.
- LongMemEval answer accuracy uses the official evaluator, with temporal/update/multi-session results as the targeted composite and overall quality as a guard. LoCoMo uses the official normalized token-F1 score, with adversarial abstention separate. Evidence retrieval/grounding and full lifecycle cost/latency are reported independently.

These benchmarks support claims only for the evaluated conversational-memory tasks. The synthetic P-18 corpus is never the sole research evaluation. Unless enough independently sourced examples exist for each parser family, claims do not generalize to broad multimodal or domain-general performance.

## 14. Predicted limits and mitigation

| Limit or failure | Mitigation |
|---|---|
| Public benchmark has inaccurate, ambiguous, or judge-dependent labels | Audit source support; adjudicate; report original and corrected subsets; blind and calibrate judges; use human review for ambiguous cases. |
| Benchmarks are too small or overlap in source/template patterns | Use multiple complementary sets and a custom held-out challenge set; report per-conversation uncertainty; avoid claiming broad generalization from a single benchmark. |
| Baseline uses a weaker model, untuned retrieval, different prompt, or hidden budget | Freeze matched Track A; tune all baselines only on development data; disclose native-system Track B separately. |
| Graph gains appear only after tuning on test questions | Split development and held-out data by conversation/source; freeze thresholds, prompts, and router before final run; audit configuration history. |
| LLM judge rewards style or misses unsupported claims | Use objective scoring where possible, claim/evidence checks, blind human validation, agreement reporting, and separate support from fluency. |
| Metric improves while safety or correctness regresses elsewhere | Apply hard gates; show category-level results and the Pareto frontier; prohibit a single aggregate score from hiding severe harm. |
| Small synthetic fixture gives false confidence | Use it only for regression and fault injection; require public and independently held-out evidence for research claims. |
| Full lifecycle cost cannot be fully monetized | Use P-14 distinctions; show measured units, cost coverage, unknowns, and sensitivity/break-even ranges rather than false total-cost precision. |
| Provider/model versions change during the study | Pin model IDs/settings when possible; timestamp runs; interleave comparisons; report unavoidable changes as separate strata. |
| Test-gated modules interact badly | Evaluate individually first; only combine passing modules; keep a known-good core and disable a failing module. |
| Rare catastrophic cases disappear in averages | Publish all hard-gate violations and per-case breakdowns; do not average away authorization, deletion, or corruption failures. |
| Input modalities are represented by too few real examples | Use P-16 type-specific comparisons and expand examples by parser family; state modality limits; do not infer universal parser quality from one synthetic fixture. |
| Benchmark selection or data licenses prevent reproduction | Confirm licensing before inclusion; archive only permitted hashes/manifests/scripts; substitute a documented legal dataset if necessary. |

## 15. Relationship to approved milestones

P-15 integrates, but does not change, the semantics approved in P-02 through P-14. Key inputs include the P-08 rare-fact/usefulness test gate, P-09 deletion and rollback rules, P-10 scope/concurrency gates, P-11 evidence-cache invalidation, P-12 background/summary gates, P-13 TERRA integration/grader validation, and P-14 complete accounting. P-16 selects parser/extractor winners by input family; until then, parser candidates are compared rather than assumed to be final. P-18 synthetic gold labels require human review before scoring.

The future agent extension remains deferred until after the prototype. P-15 tests the approved conversational memory scope now while preserving an extensible trace/evaluation structure for subsequent agent task-completion experiments; it does not silently expand the current prototype objective.

## 16. Approval record and remaining execution work

The user approved the P-15 evaluation design, fairness controls, hard gates, metrics, statistical/adjudication controls, query-stream and writer/reader sweeps, and TERRA comparison boundary. The benchmark selection and the detailed scoring protocol were subsequently approved in [`41_p15_benchmark_selection_review.md`](41_p15_benchmark_selection_review.md). These are design decisions, not evidence that the system has passed evaluation.

Still to be performed during evaluation setup: pin exact data revisions and hashes; adjudicate labels as specified; select and freeze model/provider versions; build baseline and benchmark adapters; and calibrate numeric margins, budgets, and thresholds on development data before held-out scoring. No evaluation has been run.

## 17. Summary

P-15 turns the architecture into an experimentally falsifiable plan. It checks correctness and safety first, compares graph memory against strong retrieval and memory baselines under fair controls, measures retrieval quality and full lifecycle cost through P-14, and tests optional components independently before integration. The benchmark set and scoring plan are approved; their exact run manifests and calibration remain execution work. P-15 does not promise that the graph wins everywhere or that the paper will be accepted. A mixed outcome can support a strong paper only if the evaluation is prespecified, adequately powered, reproducible, and identifies a reliable condition where the architecture helps. The synthetic corpus alone is not enough for research claims.
