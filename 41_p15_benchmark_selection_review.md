# P-15 — Public Benchmark Selection Review

**Benchmark set:** Approved by user 2026-11-30  
**Scoring protocol:** Approved by user 2026-11-30  
**Scope:** Benchmark selection for the current conversation-driven memory prototype  
**Parent decision:** P-15 evaluation plan, approved 2026-11-30  
**Canonical architecture:** [`06_main_architecture.md`](06_main_architecture.md)

## 1. Decision state and scoring review

The user approved both the benchmark set and scoring protocol on 2026-11-30. This record preserves those choices; exact run manifests and calibration settings remain execution tasks.

1. **Primary benchmark: LongMemEval-S, using the official cleaned release.** Run all 500 questions under the approved P-15 matched-system protocol. Use LongMemEval-M only as an optional scale stress test if the prototype and available budget can support it.
2. **Secondary benchmark: LoCoMo.** Evaluate answerable questions and unanswerable/adversarial questions separately. Treat the ten conversations—not the roughly 1,986 individual questions—as the main independent sampling units when estimating uncertainty.
3. **Targeted conflict diagnostic: MemConflict, conditional.** Use it only after its data-use rights and exact release are verified and its labels are independently audited. If rights remain unclear, do not download, redistribute, or use its released examples; instead create a separately authored, source-grounded conflict challenge set under P-15.
4. **Do not use MemoryAgentBench as a core benchmark in this prototype.** Keep it as a possible later evaluation when the required post-prototype agent extension is implemented. Its incremental agent-learning and selective-forgetting tasks exceed the currently approved conversational-memory scope.
5. **Keep P-18 synthetic cases for regression and fault injection only.** They do not count as public benchmark evidence or as the sole basis for a research claim.

The public datasets are evaluation workloads; the system remains conversation-driven and domain-general as specified in architecture decision A-01. The remaining review in this document concerns scoring, statistical treatment, evaluator handling, and execution controls.

## 2. Why this combination fits the approved research question

The prototype needs to test whether its memory pipeline can ingest a long interaction history, preserve source-linked facts and their time/update history, route a query through the graph directory, retrieve a selective evidence set, and support a well-grounded answer. The benchmark set should therefore cover long histories, temporal and update questions, multi-session relationships, answer abstention, and a diagnostic view of conflicting candidate memories. No single public dataset measures all of those well while also testing the full system lifecycle.

LongMemEval is the closest primary fit: its authors define information extraction, multi-session reasoning, temporal reasoning, knowledge updates, and abstention, and its histories are designed to be extensible. The official repository identifies a 500-question cleaned release and offers standard S and M history scales. S is the reasonable primary run; M is a higher-cost stress run rather than a prerequisite for the first prototype evaluation. [Paper](https://arxiv.org/abs/2410.10813) · [Official repository](https://github.com/xiaowu0162/LongMemEval) · [Official dataset card](https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned)

LoCoMo adds very long, timestamped, multi-session dialogues and QA/event-summary annotations, including temporal, multi-hop, single-hop, open-domain, and adversarial question categories. It is a useful external check that the result is not peculiar to LongMemEval's task-oriented conversation construction. Its release has only ten conversations, however, so many questions share the same conversation context; statistical analysis must cluster/resample at conversation level and state this limitation. The published dataset is under CC BY-NC 4.0, which permits non-commercial use subject to its terms; confirm that the project's planned use and any redistribution comply, and do not bundle the dataset in our repository. [ACL paper](https://aclanthology.org/2024.acl-long.747/) · [Official repository](https://github.com/snap-research/LoCoMo) · [Dataset license](https://github.com/snap-research/LoCoMo/blob/main/LICENSE.txt)

MemConflict is unusually aligned with the architecture's `UPDATES`/`EXTENDS`, temporal validity, contextual applicability, similar-entity distractors, and evidence-ranking concerns. Its paper distinguishes answer-level evaluation from memory retrieval/ranking diagnostics. But it is a 2026 preprint and the repository currently exposes no license file or clear data license in its README. It also uses LLM-assisted benchmark-construction and scoring stages, which need independent audit. Therefore, this review recommends it as a conditional diagnostic, not as a required headline benchmark or evidence source until rights and label quality are settled. [Preprint](https://arxiv.org/abs/2605.20926) · [Repository](https://github.com/TaoZhen1110/MemConflict)

MemoryAgentBench evaluates accurate retrieval, test-time learning, long-range understanding, and selective forgetting in incremental multi-turn agent settings. This could be valuable after the agent extension, which the decision ledger explicitly defers until after the current prototype. Including it now as a core benchmark would silently broaden the current scope. [Paper](https://arxiv.org/abs/2507.05257) · [Official repository](https://github.com/HUST-AI-HYZ/MemoryAgentBench)

## 3. Candidate comparison

| Candidate | What it contributes | Fit and limitations for this prototype | Proposed role |
|---|---|---|---|
| **LongMemEval-S (cleaned)** | 500 questions; long histories (standard S configuration is about 115K tokens per question); information extraction, multi-session reasoning, updates, temporal reasoning, abstention; official paper, code, scoring and MIT-marked dataset release. | Strongest direct match. Public questions/answers can leak into model or system development, so freeze versions/configs and reserve a separately authored held-out challenge stream. A one-question-per-history benchmark cannot alone establish repeated-query behavior or full lifecycle cost. | **Primary** |
| **LongMemEval-M** | Same benchmark family scaled to approximately 500 sessions / 1.5M tokens per question. | High compute and cost; useful to stress scale after S is stable. Do not make it a gate for initial prototype acceptance. | Optional scale stress test |
| **LoCoMo** | Ten long conversations, around 1,986 QA records in the released file, timestamps, evidence/dialog IDs, event summaries, temporal/multi-hop/open-domain/adversarial categories, and some image references/captions. | Good complementary dialogue style and long-range test. Only ten conversation clusters; the adversarial category is unanswerable and must be scored as abstention, not evidence recall. CC BY-NC 4.0 restricts commercial reuse; verify applicability. Images themselves are not released. | **Secondary** |
| **MemConflict** | Controlled dynamic, static, and conditional conflicts; similar-entity distractors; answer-level plus retrieved-memory/ranking diagnostics. | Highly relevant to update and retrieval evidence behavior, but new preprint; repository currently provides no apparent license, and generated labels/prompts need independent inspection. | Conditional diagnostic only |
| **MemoryAgentBench** | Incremental multi-turn agent tasks spanning retrieval, learning, long-range understanding, and selective forgetting. | Relevant to later agent work, but current architecture/prototype scope is conversational memory; several tasks would measure capabilities not yet implemented. | Deferred to post-prototype agent extension |
| **P-18 synthetic corpus** | Predictable edge cases, regression checks, component/failure injection. | Small and synthetic; useful for finding bugs, not for estimating real-world effectiveness or supporting the paper's main claim. | Regression/fault suite only |

## 4. Approved benchmark protocol; execution settings remain

### 4.1 LongMemEval-S

- Use the cleaned official release, not a mixture of old and cleaned files. Pin the repository commit, dataset revision, file SHA-256, evaluator version, prompts, models, and tokenizer/configuration in the run manifest.
- Run the full 500-question set for the final held-out evaluation. Any prompt, threshold, schema, retrieval, or routing tuning must use separate development material; do not tune to the 500 final answers.
- Report overall and per-question-type performance, abstention, evidence/session retrieval quality, input/retrieved/answer tokens, latency, and P-14 lifecycle cost. Keep the approved matched-model controlled comparison separate from native system comparisons.
- Use LongMemEval-M only as a later scale sweep if resources permit; report its separate configuration and cost rather than combining it into the S score.

### 4.2 LoCoMo

- Pin the official repository revision and dataset SHA-256. Preserve the original annotations and record every adjudication; publish both original-label and corrected-label results where corrections are needed.
- Report categories 1–4 (answerable QA) and category 5 (adversarial/unanswerable) separately. Use category 5 for abstention behavior; do not score it as evidence recall because no supporting evidence is expected.
- Keep retrieval/evidence metrics distinct from answer quality. Where the gold evidence annotation is absent or questionable, exclude only that evidence metric instance with a documented reason; do not silently remove the question from answer accuracy.
- Bootstrap or calculate intervals at the **conversation** level, not by treating all questions as independent observations. With ten conversations, describe uncertainty and generalization conservatively.
- Do not include the CC BY-NC dataset itself in the public project/reproducibility bundle. Provide acquisition instructions, attribution, version/hash and scripts, subject to the license terms.

### 4.3 MemConflict, if cleared

- First record a rights decision for both code and dataset and pin the exact release/commit. If no clear permission is available, stop at paper-level analysis and construct our own separately authored cases.
- Audit each instance's source history, conflict type, gold-valid memory, distractors, query conditions, and scorer output before system evaluation. Keep hand-adjudicated labels and disagreement records.
- Report black-box answer accuracy separately from white-box gold-memory hit/rank and evidence-utilization metrics. Do not merge its metrics into LongMemEval/LoCoMo totals.

### 4.4 Custom query-stream challenge set

The public benchmarks primarily provide fixed histories with benchmark questions; they do not fully test all approved P-15 workloads, such as repeated queries against a growing interaction stream, varied update rates, query locality, writer/reader model swaps, and end-to-end insertion/maintenance cost. Create a separately authored and held-out challenge set with source-grounded multi-turn conversations and query sequences. Do not copy benchmark questions. Freeze its generation rules, seeds, source histories, adjudicated gold facts/evidence, and split before the final run. Keep the P-18 corpus separate as synthetic regression/fault fixtures.

The custom set supplements public benchmarks; it does not replace them. The benchmarks test comparability against prior work, while the custom stream tests architecture behaviors not adequately represented in those benchmarks.

## 5. Approved scoring protocol

The approved benchmark set is fixed in Section 1. This section makes the scoring plan concrete while preserving P-15's distinction between answer quality, evidence retrieval, and total system cost. Do not combine scores from different benchmarks into one headline number.

### 5.1 Primary endpoint and targeted hypothesis

- **Primary benchmark endpoint:** LongMemEval-S overall answer accuracy over all 500 questions, using the official LongMemEval answer-checking prompt and evaluator implementation for the pinned official cleaned release. The official script asks a judge model to make a yes/no correctness decision and reports overall plus question-type accuracy. Its listed GPT-4o evaluator snapshot is `gpt-4o-2024-08-06`; pin the evaluator code and snapshot for a canonical-comparable run where the service remains available. If unavailable, declare a substitute before evaluation, use it for every arm, report that result as a non-canonical judge variant, and retain raw answers for later re-scoring. [Official evaluator](https://github.com/xiaowu0162/LongMemEval/blob/main/src/evaluation/evaluate_qa.py)
- **Primary targeted result:** report the unweighted mean accuracy across LongMemEval `multi-session`, `temporal-reasoning`, and `knowledge-update` question types. These are the architecture's prespecified target conditions. Show all three component scores so the composite cannot conceal a regression in one task.
- **Mandatory quality guard:** report overall accuracy and all remaining question-type scores alongside the targeted result. A targeted gain is not acceptable if it hides a materially harmful overall or category regression. The non-inferiority/regression margin is calibrated on development data and frozen before the final run, as P-15 requires.
- **No score blending:** LoCoMo results remain a separate external replication/check. They are not averaged with LongMemEval because their data construction, answer format, scoring and independent sampling units differ.

### 5.2 Answer scoring by benchmark

| Dataset and subset | Main answer metric | Required breakdown | Scoring rule and caution |
|---|---|---|---|
| LongMemEval-S cleaned, all 500 | Official binary answer accuracy | Each official question type; answerable vs abstention items | Use the official per-type prompt and pinned judge version. The judge is a fallible measurement instrument: store every raw response, record judge/API errors separately, and manually adjudicate a stratified sample plus every disputed case used for the main conclusion. Also report a human-adjudicated sensitivity result for that audited subset. |
| LoCoMo categories 1–4 (answerable) | Official normalized, stemmed token F1 | Multi-hop, temporal, open-domain, single-hop, and conversation | Use the repository's `task_eval/evaluation.py` without silently changing its category mapping or normalization. It scores multi-hop answers by component answers and averages their best matching component F1; category 3 uses the answer text before the semicolon. Token F1 can penalize valid paraphrases or equivalent date formats, so publish the official score and an adjudicated semantic-equivalence check on a stratified sample separately. |
| LoCoMo category 5 (adversarial/unanswerable) | Official refusal correctness, reported separately | Per conversation and as its own category | The official script treats a response containing `no information available` or `not mentioned` as refusal success. This lexical rule is easy to satisfy without truly understanding the question. Preserve the official score for comparison, but also manually audit a sample for inappropriate refusal on answerable questions and unsupported guessing on unanswerable questions. Do not include category 5 in evidence-recall denominators. |
| MemConflict, only if rights/labels clear | Its published answer-accuracy measure | Dynamic, static, conditional conflict types | Keep separate from the primary benchmark. Reproduce its stated scoring, audit LLM-assisted scoring against human labels, and report memory-level measures independently. No headline result until usage rights, release version and labels have passed the review in Section 4.3. |

LoCoMo's official evaluator and data fields are available in the [official repository](https://github.com/snap-research/LoCoMo), including [QA scoring code](https://github.com/snap-research/LoCoMo/blob/main/task_eval/evaluation.py). Its exact official QA metric is F1; do not substitute an LLM judge as the sole metric. Human adjudication is a separate sensitivity audit, not a replacement that makes published baseline numbers incomparable.

### 5.3 Evidence retrieval and grounding scores

Answer correctness alone cannot show whether the graph retrieved the right information, and provenance identifiers alone cannot prove that the retrieved payload supports an answer. Record and report both retrieval coverage and evidence validity.

- **LongMemEval session Recall@5 and Recall@10:** denominator is the set of gold `answer_session_ids`; numerator is the number of those sessions represented by retrieved, unique session evidence among the top 5 or top 10 source units. Also report whether at least one gold session was found and whether all gold sessions were found.
- **LongMemEval turn-level evidence Recall@5 and Recall@10:** use the benchmark's `has_answer` turn labels. Map each returned memory record to its supporting source turn(s); count a turn only when the retrieved content carries the relevant evidence, not merely because a broad source link points to that turn. Report complete-evidence success for questions with multiple gold turns.
- **LoCoMo evidence Recall@5 and Recall@10 plus complete-evidence rate:** compare retrieved content against the QA record's annotated `evidence` dialog IDs. Map graph records and raw-text chunks to the same canonical dialog IDs. Report both partial coverage and the fraction of questions for which all annotated evidence IDs were retrieved. If an annotation has no usable evidence or is adjudicated ambiguous, mark the evidence metric unavailable for that item with a reason; keep it in answer-quality scoring.
- **Same evidence budget:** report retrieval metrics at fixed unique source-unit cutoffs (5 and 10) and at one frozen context-token budget shared by all arms. The token-budget result is the fair comparison when graph records and raw chunks have different sizes. Define the budget on development data, then freeze it.
- **Grounding audit:** on a stratified sample of generated answers, human reviewers check whether each material factual claim is supported by the returned evidence and whether cited/source IDs point to the right spans. Report supported-claim precision, citation/source-span correctness, and unsupported-claim rate. Keep TERRA's own grader output as an additional system signal; it is not the benchmark's ground truth and is not the only answer metric.

These retrieval metrics use the evidence fields the official benchmarks expose: LongMemEval includes evidence session IDs and answer-bearing turns; LoCoMo QA records include dialog-ID evidence where available. [LongMemEval repository/data description](https://github.com/xiaowu0162/LongMemEval) · [LoCoMo dataset description](https://github.com/snap-research/LoCoMo)

### 5.4 Token, cost, latency and lifecycle accounting

Use P-14's approved accounting contract. Report quality and cost together; token reduction alone is not a success criterion.

- **Token totals:** separately report input/output tokens for extraction and graph construction, embeddings/reranking, background consolidation, query retrieval, TERRA generation/grading, retries/fallbacks, and final answer. Give both per-query online tokens and total lifecycle tokens.
- **Dollar/resource cost:** use provider-reported usage and a dated, pinned rate card; separately report local CPU/GPU time, graph storage/index footprint, and unpriced or unknown quantities. Do not mix estimates with provider-reported billable amounts.
- **Cost allocation:** LongMemEval instances each have their own history and question; report the one-time ingestion cost and the query/answer cost separately, then their sum per benchmark instance. For LoCoMo, ingest each conversation once and execute its queries against that memory. Report total ingestion cost per conversation, per-query online cost, and an explicitly labeled amortized cost per query over the released query set. Also show cost as query count varies in the P-15 workload sweep; do not imply amortization for an unobserved usage horizon.
- **Latency:** report ingestion time and p50/p95 query retrieval and end-to-end response latency, plus retries and timeouts. Include warm/cold cache conditions separately.
- **Cost-effectiveness:** plot or tabulate answer/evidence quality against full lifecycle cost and context tokens; report cost per correctly answered query only as a secondary derived measure, with its denominator and uncertainty. Do not declare a cost win if quality or safety gates fail.

### 5.5 Statistical analysis and decision rule

- Use paired comparisons: every system sees the same input histories/questions, same answer model and judge in the controlled track, and the same allowed token/tool budgets.
- For LongMemEval, estimate 95% confidence intervals for paired differences with a question-level paired bootstrap stratified by question type. Also publish raw correct counts and category denominators. Questions are distinct constructed histories in this benchmark; do not generalize beyond its construction solely from this result.
- For LoCoMo, treat the **10 conversations** as clusters. Show per-conversation scores and paired deltas; use a conversation-cluster resampling interval only as a cautious descriptive interval, and disclose that ten clusters provide limited inferential power. Never use a naive question-level interval as though the approximately 1,986 QA records were independent.
- For the held-out query-stream challenge set, resample by independently authored user/history stream, not individual repeated queries. Report per-stream and aggregate results.
- Use the LongMemEval targeted composite in Section 5.1 as the single primary targeted hypothesis. Overall accuracy and safety/integrity gates are mandatory guards. Treat all other category, benchmark, component, and ablation comparisons as secondary; control family-wise error (Holm adjustment) for confirmatory secondary comparisons, and label the remainder exploratory.
- Repeat system runs to measure run-to-run instability where model/provider nondeterminism is present. Preserve per-run output. If the full benchmark cannot be repeated within the approved budget, repeat a preregistered, category-stratified subset and disclose that the full-set result is a single run. P-15's practical effect threshold, non-inferiority margin, and repeat count must be calibrated on development data and frozen before final evaluation; they must not be selected after seeing held-out results.
- **Interpretation rule:** claim support only if the primary targeted improvement is practically meaningful and its paired interval supports a positive effect, while overall quality, evidence grounding, privacy/integrity and cost/safety gates pass. Otherwise report a mixed, neutral, or negative result and specify the conditions where the system helped or regressed.

### 5.6 Evaluator calibration and score-failure handling

- Before final runs, test the exact evaluators on a small, human-labeled calibration set containing correct paraphrases, incomplete answers, wrong entities/numbers/dates, outdated facts, mixed old/current answers, well-grounded abstentions, and unjustified abstentions.
- Preserve official benchmark scoring for comparability. Separately record judge API failures, malformed outputs, retries, and human-adjudicated sensitivity scores; do not silently convert evaluator failure into a system error or drop it from denominators. Apply one predeclared retry policy to all arms.
- Blind human reviewers to system identity. Double-review all disputed calibration items and a stratified evaluation sample; resolve disagreements with a documented adjudication record.
- Keep retrieval scoring, answer scoring, TERRA grading, and human grounding review as separate columns. Agreement between a system's own grader and its answer is not independent validation.

## 6. Evaluation and fairness safeguards

1. **Version and provenance:** Record benchmark name, original citation, source URL, license, git commit or dataset revision, file hashes, exclusions, annotation changes, and evaluator version.
2. **Leakage control:** Treat all public benchmark questions and labels as potentially exposed. Freeze methods before final scoring; use a separately authored challenge set for the non-public confirmation run.
3. **Label review:** Audit source support and temporal interpretation on a stratified sample from every category, then adjudicate every disputed instance used for the main claims. Preserve raw and adjudicated outcomes.
4. **Fair model comparison:** Follow P-15 Track A matched components for isolating the memory substrate; report Track B native configurations separately. Pin reader, writer, grader/judge, prompts, tool limits, and budgets.
5. **Cost completeness:** Measure extraction and graph updates, embeddings/indexing, background consolidation, retrieval, TERRA generation/grading, retries, storage/index maintenance, and cache effects as specified in P-14. Prompt-token reduction alone is not total-cost reduction.
6. **Statistical unit:** Pair systems on the same questions; use paired uncertainty analysis. Cluster by conversation for LoCoMo. Report effect sizes and confidence intervals, not only a headline percentage.
7. **Negative and failed runs:** Record crashes, unsupported data, abstentions, missing evidence, partial provider responses, and exclusions using P-15 denominators. Do not silently drop difficult cases.

## 7. What this selection can and cannot support

When executed as specified, this set can support claims about the evaluated long-term conversational-memory workloads, including temporal/update reasoning, multi-session retrieval, evidence selection, abstention, token/context usage, and measured lifecycle cost. It does **not** by itself establish that the architecture is superior for every domain, all record types, multimodal memory, action-taking agents, or every model. Those claims require additional appropriate datasets and experiments.

The strongest initial paper result would be a replicated, statistically supported advantage or useful quality/cost trade-off in a prespecified workload slice, with no unacceptable regression on overall answer/evidence quality or safety gates. Benchmark approval does not guarantee that the architecture will win or that publication will follow.

## 8. Remaining execution choices after this review

- At implementation start, confirm the institution's planned LoCoMo use and sharing comply with CC BY-NC 4.0; do not redistribute the dataset in our artifact bundle.
- Pursue MemConflict only if a clear data-use license/right is established; otherwise use an independently authored conflict challenge set.
- Select and pin answerer/generator, writer, embedding/reranking and judge versions for the actual run. The exact answerer/provider is not fixed by the benchmark choice; it must be identical across controlled arms and frozen before held-out scoring.
- Calibrate and freeze the shared context-token budget, routing/traversal thresholds, non-inferiority margin, minimum practical effect, and run-repeat plan on development data before the final run.
- At implementation start, pin official dataset revisions and hashes, evaluator commit, prompt files, baseline versions, data splits and configuration manifests; adjudicate any benchmark-label corrections without silently replacing the original labels.
- Decide whether LongMemEval-M is feasible after estimating run cost; it is optional and does not block the approved primary/secondary evaluation.

## 9. Sources reviewed

- Wu et al., **LongMemEval: Benchmarking Chat Assistants on Long-Term Interactive Memory**, ICLR 2025. [Paper](https://arxiv.org/abs/2410.10813) · [Official code](https://github.com/xiaowu0162/LongMemEval) · [Official dataset card](https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned)
- Maharana et al., **Evaluating Very Long-Term Conversational Memory of LLM Agents**, ACL 2024. [ACL paper](https://aclanthology.org/2024.acl-long.747/) · [Official data/code](https://github.com/snap-research/LoCoMo) · [Dataset license](https://github.com/snap-research/LoCoMo/blob/main/LICENSE.txt)
- Tao et al., **MemConflict: Evaluating Long-Term Memory Systems Under Memory Conflicts**, arXiv preprint 2026. [Paper](https://arxiv.org/abs/2605.20926) · [Code/data repository](https://github.com/TaoZhen1110/MemConflict)
- Hu et al., **Evaluating Memory in LLM Agents via Incremental Multi-Turn Interactions**, ICLR 2026. [Paper](https://arxiv.org/abs/2507.05257) · [Official repository](https://github.com/HUST-AI-HYZ/MemoryAgentBench)
- Project protocol: [`40_p15_prototype_acceptance_evaluation_proposal.md`](40_p15_prototype_acceptance_evaluation_proposal.md), especially its benchmark criteria and integrity controls.

