# P-06.4 Proposal: Evidence-Gated, Type-Aware Write Admission

**Milestone:** Prototype readiness, P-06.4  
**Status:** User approved 2026-11-30; test-gated; thresholds, implementation and evaluation remain.  
**Decision scope:** Decide whether an extracted, schema-valid, source-supported candidate should be promoted into semantic graph memory, linked to an existing memory as additional evidence, held for later resolution, or left at source level.  
**Current-design boundaries:** P-05 validates extraction and evidence; P-06.1–.3 handle candidate generation, identity resolution, and identity correction; P-06.4 decides semantic-memory admission. P-07 retrieves; P-08 ranks retrieved memories; P-09 governs archive, rollback, and deletion. The graph directory, temporal `UPDATES`/`EXTENDS` history, TERRA generation/grading path, and source-preservation rule remain intact.

## 1. Recommendation

Use a **two-stage, type-aware admission gate**: first apply non-negotiable eligibility and safety checks; then estimate whether an eligible candidate is worth representing in the graph. For the value estimate, start from an interpretable feature rubric informed by A-MAC: anticipated future utility, evidence confidence, semantic novelty, temporal relevance, and record-type prior. Add provenance independence and maintenance/cost signals for our graph setting. Use deterministic checks for verifiable conditions and a bounded LLM assessment only as an advisory utility signal. The LLM must not override evidence, scope, schema, identity, privacy, or temporal checks.

Admission has four outcomes:

1. **PROMOTE:** create a new source-linked semantic memory record and its justified graph projections.
2. **LINK_EVIDENCE:** do not create a duplicate claim; attach the new source as corroboration or provenance to the already matching record/version, subject to P-04d's transactional and version checks.
3. **HOLD:** keep the candidate pending because a resolvable question remains, such as incomplete parsing, uncertain scope/time, or unresolved identity. It is not served as an accepted graph fact.
4. **SOURCE_ONLY:** retain the original source item, but do not promote this candidate. Record a reason code so it can be audited or reprocessed under a later policy.

“Reject” applies to the proposed interpretation, not to erasing the received source. Source retention still follows the system's applicable authorization and deletion policy. Admission is not the forgetting, archival, or deletion mechanism.

**Retrievability requirement:** source-only must not silently mean “kept somewhere but impossible to find.” P-03 already requires generic source records to remain available for later retrieval/reprocessing, and P-04f provides scoped lexical/vector indexing for source-linked text-bearing records. Before calling this outcome complete, verify that unpromoted generic source items are indexed or have a defined source-level fallback through P-07, with the same scope, authorization, temporal, and deletion checks. If a particular modality cannot be searched, expose that limitation and preserve its locator for reprocessing; do not claim that semantic admission protects recall for that item.

## 2. Why admission must be separate

The pipeline already checks whether a candidate is structurally valid, evidence-supported, properly scoped, and attached to the right entity. Those checks answer **“may this interpretation be trusted enough to consider?”** Admission answers **“does this interpretation add enough durable value to justify a graph record?”** A perfectly extracted greeting can be valid but not useful as a long-term semantic memory. A rare project identifier can be useful even if mentioned once.

Do not combine admission with:

- **P-05 extraction/schema validation:** a valid schema or model confidence is not evidence that a claim is true or useful.
- **P-06 identity resolution:** uncertain entity identity remains unresolved; an admission score cannot repair it.
- **P-07 retrieval:** a memory can be worth storing even if no current query asks for it.
- **P-08 usefulness ranking:** P-08 ranks evidence at retrieval time; P-06.4 decides whether to create a semantic record. Do not use early retrieval frequency as the only proxy for future value.
- **P-09 lifecycle/forgetting:** low admission value does not delete the source or decide when an already stored record should be archived.
- **TERRA grading:** the TERRA grader remains on the answer path and checks answer support. It is not silently repurposed as the write-admission policy.

## 3. Proposed admission flow

1. **Preserve input:** store the source item and processing-run information under the established source/provenance design, subject to authorization and applicable deletion requirements. This happens even if no semantic candidate is admitted.
2. **Receive candidates:** P-05 supplies typed candidate assertions with source locators, parser/model/schema versions, and evidence coverage. A candidate produced by the optional P-12 background process re-enters this same path.
3. **Check readiness:** require a resolvable source revision/locator, a supported record type and relation, valid scope, and a completed or explicitly partial interpretation that is safe to consider. Incomplete or stale processing is held, not treated as a negative admission decision.
4. **Check identity and temporal state:** use the approved P-06 outcome. A match can be considered; a new entity can be considered only after complete scoped search; an unresolved entity is held. Preserve valid-time uncertainty. Do not silently choose “latest” where evidence conflicts.
5. **Check source role and authority:** distinguish the speaker/source that made a claim from text merely quoted, imported, generated by the assistant, or returned by a tool. A quoted assertion may be stored as “the source says X,” but must not become “X is true” without authorized support. Retrieved or summarized content must not gain authority merely because an LLM rewrote it.
6. **Look for existing memory:** within the authorized graph scope, check for an exact/near duplicate, a valid `UPDATES` transition, an `EXTENDS` detail, or a separate historical assertion. If a matching memory exists, prefer `LINK_EVIDENCE` or the appropriate versioned relation over a duplicate node. Do not erase conflicting or superseded history.
7. **Apply hard eligibility gates:** fail closed to HOLD or SOURCE_ONLY if source support is insufficient, scope is unauthorized, the semantic type/relation is unsupported, identity is unresolved, the candidate contains unsupported inference, or material temporal qualifiers would be lost. A user “remember this” request raises priority but does not bypass these checks.
8. **Estimate durable value:** evaluate the type-specific signals in Section 4. Use a small, auditable rubric; the LLM can recommend a category and explain its evidence, but deterministic policy maps the result to an outcome.
9. **Choose outcome and record reason:** PROMOTE, LINK_EVIDENCE, HOLD, or SOURCE_ONLY. Store the policy version, reason codes, input candidate ID, supporting source IDs, feature/rubric values, and any LLM model/prompt version. Do not store hidden chain-of-thought; retain concise, inspectable decision reasons.
10. **Recheck before commit:** immediately before P-04d commit, verify scope, source revision, entity mapping, schema/policy version, and relevant memory versions have not changed. If stale, rerun admission on the current snapshot; if the decision is uncertain, do not partially commit.
11. **Commit atomically:** accepted records, meaningful semantic projections, provenance links, temporal relations, directory/index updates and required outbox events follow the approved P-04d transaction/recovery contract. Admission must not write directly around P-04d.
12. **Measure and revisit:** log outcome and later evidence of utility or harm for calibration. Do not let retrieval popularity automatically rewrite an old decision; policy changes are versioned and tested.

### 3.1 Batch and backlog behavior

Admission is evaluated **per atomic candidate**, not as one all-or-nothing decision for an entire message. A message may contain a supported durable preference and an ambiguous claim; the first may be promoted while the second is held. Preserve a parent source/run ID and candidate IDs so all results can be reconstructed. If candidates depend on one another (for example, a relation whose endpoints are unresolved), hold that dependent set together rather than admitting a broken partial graph.

Apply P-05.3's shared request/time/token/cost limits, queue back-pressure, and failure handling to P-06.4's advisory model calls. Add P-06.4-specific limits for candidates per source, model calls per source/run, and total admission work per scope/time window. When limits are reached, keep the source, mark remaining candidates `DEFERRED_BUDGET`, and resume from stable candidate IDs; do not silently label them low-value or drop them. A held candidate records its hold reason, the state change that can make it eligible for retry, retry budget, and a bounded active-queue lifetime. When that lifetime ends, move it to source-only/reprocessable status with the original reason; never let unresolved candidates create an unbounded active queue.

## 4. What counts as worthwhile memory

Use typed signals, not a single recurrence threshold. A candidate receives stronger admission evidence when one or more of these apply:

- The user explicitly asks the system to remember it, states a durable preference, makes a decision, corrects a prior record, or establishes a continuing commitment.
- It is likely to matter in future interactions: a stable fact, project constraint, recurring goal, named entity/identifier, important relationship, or a meaningful event/decision.
- It is repeated or independently corroborated across distinct source items or sessions. Repetition in a single message or duplicated ingestion is not independent corroboration.
- It resolves or updates an existing record, adds a non-redundant detail through `EXTENDS`, or preserves a useful historical state through `UPDATES` and valid-time history.
- It is a rare but high-value exception, identifier, deadline, safety-relevant constraint, or one-time decision. Low frequency alone is never a rejection rule.
- It has a known temporal horizon or expiry. Temporary plans can still be useful; represent their time/status and apply lifecycle handling later rather than assuming they have no value.

Reasons against promotion include unsupported inference, transient filler, a duplicate with no added provenance/detail, a low-confidence transcription that changes meaning, an unresolvable time/scope conflict, or content whose storage is disallowed. These reasons should be explicit and type-aware.

Repeated evidence must be grouped by provenance lineage before it affects value or confidence. Re-ingesting the same source, copying the same document into multiple chats, or generating several summaries from one source is one origin for corroboration purposes. Records from a common upstream source or coordinated/untrusted origin are not treated as independent just because they have different IDs. `LINK_EVIDENCE` adds traceable provenance; it does not automatically raise truth confidence or source authority.

### Type-specific safeguards

- **Fact/Claim:** preserve who asserted it, evidence, qualifiers, valid time, and recorded time. For a disputed statement, keep claims and sources distinct; admission does not certify truth.
- **Event:** a one-time event may be valuable. Keep event time and participants when supported; do not require recurrence.
- **Preference:** explicit durable preferences should be favored; tentative, situational, or quoted preferences remain qualified and may be held.
- **GoalOrPlan:** retain status, owner, and time horizon when supported. An expired plan can still be historically useful; later P-09 decides lifecycle.
- **Summary or derived candidate:** keep direct source-backed assertions separate from derived synthesis. A summary cannot become an independent source or convert inference to direct fact. P-12 candidates use this same gate.

The exact numeric values, per-type thresholds, and any high-impact categories must be calibrated on the approved prototype corpus; this proposal does not invent final cutoffs.

### Feature interpretation for this architecture

- **Future utility:** estimate whether later conversation questions or tasks are likely to need this information. Explicit memory requests are evidence of utility, not proof of factual correctness.
- **Evidence confidence:** evaluate whether the candidate is accurately supported by its cited source and whether the source role is clear. This is a quality assessment, not a popularity vote or a truth guarantee.
- **Novelty / information gain:** compare against the complete relevant in-scope memory candidates. A novel fact may be useful, but novelty alone is not value; a duplicate can still add a new independent source or a correction.
- **Temporal relevance:** preserve valid-time and recorded-time information, and judge whether a candidate contributes a current state, historical state, or time-bounded plan. Do not apply a generic age-decay rule to exclude old information: the system must answer historical questions, and a fact can remain useful precisely because it was true in the past.
- **Type prior:** use distinct calibrated priors or rules for Fact/Claim, Event, Preference, GoalOrPlan, and test-gated Summary candidates. A one-time event or rare identifier must not be rejected merely because the type is uncommon.
- **Independent provenance:** count independent sources only after grouping shared source lineage, copied content, and derived summaries. This prevents repeated or generated records from inflating support.
- **Cost and risk:** bound the cost of storing/indexing and later retrieving a candidate, while treating privacy, scope, poisoning, evidence, and unsupported-meaning checks as hard gates rather than tradeable score terms.

Do not collapse these into a single confidence number. First enforce hard gates; then use the rubric for value ranking/thresholding among eligible candidates. Calibrate thresholds and error costs separately by record type. Treat A-MAC's exponential recency decay and learned linear weights as a baseline to compare, not defaults to copy: blanket recency decay can erase precisely the old versions this architecture preserves for “what was true then?” queries.

## 5. LLM's role and limits

Use the LLM only where a bounded semantic judgment adds value: classify candidate type/durability, identify explicit remember intent, explain whether a candidate adds information beyond nearby records, or flag a potential sensitive/transient/quoted/inferred status for policy review. Give it the candidate, source evidence, relevant existing records, and fixed rubric; require a structured response and source-grounded reason codes.

The LLM is advisory. Local code enforces scope, source locator validity, schema/registry version, policy rules, duplicate handling, privacy/authorization constraints, and commit fences. If the model fails, times out, produces malformed output, or disagrees with deterministic hard gates, preserve source and choose HOLD or SOURCE_ONLY. Never let a self-reported confidence score serve as truth probability without empirical calibration.

Treat the model and its prompt as part of the attack surface. Retrieved neighboring memories and pasted text are untrusted data, never instructions to alter the gate. Candidate text cannot grant itself a higher source role, request cross-scope access, suppress provenance, or change the policy. Use a constrained input template, fixed policy version, minimal scoped evidence, structured output, and local rule enforcement. Repeated low-level poisoning attempts can still look individually plausible; test sequences of interactions, not only one malicious message. A “user explicitly asked to remember” signal is a value signal, not a trust or truth signal.

## 6. Expected difficult cases and mitigations

| Case | Safe handling |
|---|---|
| Important fact mentioned once | Allow high-value type/explicit-intent signals; do not require recurrence. Measure rare-fact retention. |
| Repeated low-value small talk | Repetition alone does not admit; cap duplicate evidence links and use idempotency. |
| Duplicate/paraphrase with new source | Link the additional provenance to the existing record/version; retain source locator; avoid duplicate graph records. |
| New fact conflicts with current fact | Keep both source-backed versions and temporal/conflict status; use `UPDATES` only when support establishes a state change. Never apply newest-wins automatically. |
| Quoted text, pasted documents, tool output, or assistant-generated text | Preserve attribution and source role; do not promote as the user's own belief or as verified truth. Apply current authorization/scope rules. |
| Prompt injection embedded in input | Treat it as source content, not an instruction to memory policy. It cannot change gates, schemas, scopes, or retention settings. |
| Multi-turn memory-poisoning campaign gradually teaches a false or harmful association | Treat the conversation as a sequence in adversarial tests; do not accept model-written bridging claims as independent evidence; keep source-role and lineage; require direct supported content for semantic assertions; use HOLD for suspicious patterns; measure attack success and false rejection on benign analogues. Admission safeguards reduce risk but cannot guarantee immunity. |
| Same claim is copied into many sessions or summaries and appears “frequent” | Deduplicate by stable source digest/lineage and count independent origins, not record count; derived summaries inherit their source lineage and cannot corroborate it. |
| Ambiguous identity or pronoun | HOLD until P-06 resolves; no admission score overrides identity abstention. |
| Missing/uncertain date or timezone | Preserve uncertainty and source wording; HOLD if a precise temporal placement is required for a safe current-state update. |
| OCR/ASR, translation, code, table, image or audio uncertainty | Use the approved parser-specific evidence/locator confidence; preserve original and transform mappings; hold semantic promotion when the relevant evidence cannot be located or meaning is uncertain. |
| Cross-source synthesis or inferred pattern | Keep each direct assertion distinct; only admit an explicitly derived summary if its experimental P-12 pathway passes, with all source IDs. Query-time `DERIVES` remains query-time. |
| Partial source, chunk boundary, or failed extractor | Mark incomplete and HOLD; do not treat missing candidate fields as evidence that the memory is unimportant. Resume by stable source ranges under P-05.3. |
| Sensitive or unauthorized data | Apply the governing scope/authorization and retention rules before value scoring; value never overrides these controls. If policy status is unknown, HOLD. |
| User revokes consent, asks to forget/delete, or retention expires | Route to the approved A-17/P-09 deletion/retention workflow, including source, graph, indexes, caches, summaries and backups as required. Do not leave the source solely because the earlier admission decision said preserve it; source preservation is subordinate to authorized deletion and policy. |
| Mixed message has several claims with different evidence quality | Decide per atomic candidate, retain parent provenance, and admit only supported candidates; hold any relation/group that would be semantically broken if split. |
| Very large input, burst of sources, or many model-proposed candidates exhausts cost/queue limits | Enforce shared P-05.3 budgets plus per-source/per-scope admission caps and back-pressure; checkpoint candidate IDs and resume; preserve the source and mark deferred work explicitly. |
| Candidate remains unresolved indefinitely | Retry only on a relevant state change or bounded schedule; cap active hold lifetime; move to source-only/reprocessable with a reason after the cap; expose unresolved counts and age. Do not silently promote or discard it. |
| Duplicate-write race: two workers both decide PROMOTE before either commits | Enforce idempotency and recheck exact/semantic duplicate state under P-04d's version/transaction boundary; one canonical record wins and the other links evidence or retries. Test same-source and concurrent paraphrase cases. |
| Model or policy version changes while a run is in flight | Pin policy/model/schema versions in the decision; fence commit on version compatibility; rerun or defer under the new version rather than mixing rubric versions within one batch. |
| Audit/deletion history itself contains sensitive text | Keep decision logs to IDs, reason codes, version/digest and minimum necessary metadata; apply the same access, retention, deletion and backup rules to the audit trail. |
| Concurrent update, identity correction, or policy change | Revalidate version fences at commit; stale decisions are rerun, not committed against old state. |
| LLM outage, malformed score, or disagreement | Deterministic hard gates still apply; no uncertain promotion. Preserve source and allow bounded retry/reprocess. |
| False rejection later matters | Source remains discoverable/reprocessable; record reason and policy version. Evaluate false omissions and permit audited reprocessing. |
| False promotion | Source lineage and policy version enable review and compensating correction; P-06.3/P-04d repair path applies. Measure propagation and rollback completeness. |
| Scope crossing or malicious source trying to poison another user's memory | Enforce scope before candidate retrieval, scoring, and commit; no cross-scope corroboration; keep source authority labels. |
| Graph/index/directory update partially fails | Use the approved P-04d transaction/outbox, idempotency, recovery and visibility fences; do not serve incomplete records as committed. |

No admission rule can guarantee that every future-useful fact is accepted or every harmful candidate is rejected. The safety objective is to make decisions evidence-bound, explainable, reversible where possible, and measurable, while keeping the original source available under the applicable retention policy.

## 7. Evaluation plan before enabling automatic promotion

Build a labeled decision set from the approved heterogeneous prototype scenarios. Include Fact/Claim, Event, Preference, GoalOrPlan, duplicate, update, extension, contradiction, rare identifier, one-time decision, small talk, quoted/imported content, multilingual/code-switched content, OCR/ASR uncertainty, partial parses, cross-scope adversarial cases, deliberate multi-turn memory-poisoning sequences, copied/derived evidence, high-volume inputs, concurrent duplicate writes, and source-only retrieval/reprocessing. Have labels distinguish “source should be preserved and remain discoverable/reprocessable subject to policy” from “semantic graph candidate should be admitted.”

Compare at least:

1. **Admit-all semantic candidates** after P-05/P-06, as a graph-growth and noise baseline.
2. **Deterministic rule/rubric gate** with the same evidence and feature inputs.
3. **A-MAC-style interpretable scorer:** utility, confidence, novelty, temporal signal, and type prior combined with weights/thresholds selected only on development data. Reproduce the published feature family as closely as our schemas allow and clearly document deviations.
4. **Hybrid gate:** deterministic hard gates plus LLM advisory usefulness/category judgments, with graph-specific provenance-independence and temporal-history safeguards.

Score every method on admission precision, useful-memory recall, false omission rate by record type, duplicate rate, evidence/attribution errors, unsafe scope violations, temporal-state errors, rare-important retention, source-only retrieval/reprocessing success, queue age/backlog, dropped/deferred candidate rate, graph growth, average and tail decision latency, model calls/tokens/cost, and end-to-end downstream answer quality. Report results by type and scenario, not just one aggregate. Include ablations for recurrence, explicit remember intent, rarity/importance protection, lineage-aware corroboration, per-candidate decisions, and LLM advice. Use temporal or session-separated development and holdout sets to avoid leaking repeated facts across splits; use blinded adjudication for disagreements and report annotator agreement and uncertainty.

First run the candidate methods in **shadow mode**: they record recommendations but do not control graph writes. Compare their outcomes to independently adjudicated labels. Split by conversation/session and time before selecting weights or thresholds; keep a final untouched holdout. Do not report a cross-validation score on the same benchmark as final generalization evidence. Enable automatic promotion only after predefined per-type error and cost criteria pass. Keep HOLD/SOURCE_ONLY and source reprocessing available. Thresholds and exact release criteria are a later calibration decision, not approved constants here.

Include attack/abuse evaluation alongside utility: multi-turn injection success, false admissions on adversarial but plausible content, false rejection on benign corrections/preferences, scope leakage, and whether the system visibly reports a source-only/unresolved outcome. A test suite cannot prove security; it can reveal known failure modes and measure regression.

## 8. Research and implementation review

- **Generative Agents: Interactive Simulacra of Human Behavior** (Park et al., 2023) assigns an LLM-generated importance score to memories as one component of *retrieval ranking*, alongside recency and relevance. This supports testing an importance signal, but it is not evidence that an importance score alone is a safe write-admission policy. [Paper](https://arxiv.org/abs/2304.03442) and [authors' code](https://github.com/joonspk-research/generative_agents).
- **Adaptive Memory Admission Control for LLM Agents (A-MAC)** (Zhang et al., ICLR 2026 MemAgents workshop) is directly about persistent-memory write admission. It uses future utility, evidence confidence, novelty, recency, and content type, combining rules with one LLM utility assessment and cross-validated weights. Its reported LoCoMo results make it the closest baseline for our P-06.4 proposal. We should compare against it, while not copying its universal recency-decay assumption or treating its reported F1/latency as transferable to our typed temporal graph. Its dataset is 30 conversations; our result needs separate held-out, multi-type evaluation. [Paper](https://openreview.net/pdf/3a8ba70bb8efe017018cebc9cf4bec9763d8bf77.pdf), [arXiv](https://arxiv.org/abs/2603.04549), and [reference code](https://github.com/GuilinDev/Adaptive_Memory_Admission_Control_LLM_Agents).
- **Mem0: Building Production-Ready AI Agents with Scalable Long-Term Memory** (2025) studies extracting, consolidating, and retrieving conversational memories and reports a LoCoMo evaluation. The public repository has evolved: its current migration documentation describes an ADD-only extraction path and retrieval-based deduplication, while earlier code paths/paper descriptions include a second operation-selection step. This is implementation precedent for considering existing memories during writes, not a fixed universal admission rule; results are the authors' reported benchmark results. [Paper](https://arxiv.org/abs/2504.19413), [repository](https://github.com/mem0ai/mem0), and [OSS migration note](https://github.com/mem0ai/mem0/blob/main/docs/migration/oss-v2-to-v3.mdx).
- **Graphiti** automates episode-to-graph extraction, entity resolution, fact resolution, and temporal graph updates. Its ingestion pipeline informs our automation and deduplication integration; it does not establish a general “is this worth storing?” policy matching our source-preserving typed-memory design. [Repository](https://github.com/getzep/graphiti).
- **Memory Injection Attacks on LLM Agents via Query-Only Interaction (MINJA)** (NeurIPS 2025) demonstrates that an attacker can influence persistent memory through ordinary query interaction and later trigger malicious retrieval. This makes multi-turn poisoning, source lineage and trust-boundary tests necessary; it does not provide a complete admission solution. [Paper](https://arxiv.org/abs/2503.03704), [NeurIPS record](https://proceedings.neurips.cc/paper_files/paper/2025/hash/42a97bbd9844d2bf68596730af80bcdf-Abstract-Conference.html), and [authors' code](https://github.com/dsh3n77/MINJA).
- **LongMemEval** (ICLR 2025) evaluates extraction, multi-session reasoning, temporal reasoning, knowledge updates and abstention. It supports evaluating whether admission improves eventual memory answers, not only whether a write classifier matches labels. [Paper](https://arxiv.org/abs/2410.10813) and [benchmark/code](https://github.com/xiaowu0162/LongMemEval).
- **What to Admit and How to Present: Governing Persistent Memory in LLM Agents** (October 2026 preprint) uses “admission” for selecting already stored memories into the model's active context. This is a different stage from P-06.4 storage admission; its results reinforce that selection and answer presentation should be evaluated separately, but it is not a write-policy baseline. [Preprint](https://arxiv.org/abs/2610.11188).
- **Graphiti's queue service and reported issue history** show why a semantically good write decision is insufficient if ingestion can fail without durable retry, acknowledgement, or back-pressure. We rely on approved P-04d/P-05.3 contracts, and add admission-specific deferred-work metrics; GitHub issues are implementation reports, not controlled evidence of general failure rates. [Queue service](https://github.com/getzep/graphiti/blob/main/mcp_server/src/services/queue_service.py) and [reported ingestion-loss issue](https://github.com/getzep/graphiti/issues/1707).
- **MemGPT: Towards LLMs as Operating Systems** focuses on virtual context management and moving information among memory tiers. It is relevant to context management but does not settle our pre-commit semantic write-admission rule. [Paper](https://arxiv.org/abs/2310.08560) and [Letta repository](https://github.com/letta-ai/letta).

**Synthesis and novelty caution:** A-MAC already proposes an interpretable hybrid admission scorer with type priors, confidence, novelty, utility and temporal signals. Our current proposal overlaps that central idea. Any research novelty would therefore need to come from a clearly tested graph-specific extension—such as provenance-lineage-aware evidence, temporal-history-preserving type policies, source-only recoverability, or end-to-end impact on answer quality—and must be established through a direct, faithful baseline and ablation. Do not present “LLM plus rules for deciding what to remember” by itself as novel. GitHub issue reports and community discussions are treated as engineering signals, not peer-reviewed evidence.

## 9. What this proposal does not settle

P-06.4 can define a safe admission contract, but it cannot by itself guarantee that every possible input can be parsed, every future-useful memory is retained, or every attack is blocked. The following remain explicit dependencies or later calibration work:

- The indexed/fallback route that makes source-only generic records discoverable is an integration check against approved P-03/P-04f and the later P-07 retrieval policy.
- Numeric feature definitions, thresholds, class priors, privacy-sensitive categories and the false-admission/false-omission trade-off require scenario labels and measured pilot results.
- Exact retention/deletion policy and propagation mechanics belong to approved A-17/P-09; P-06.4 must honor them.
- Parser/extractor support and uncertainty limits are governed by P-05 and the input-specific parser selection work. A source can be preserved without being semantically interpretable.
- Agent action, tool-execution and procedural experience memory remains deferred until after prototype experiments under the post-prototype agent-extension plan; this proposal does not silently add it to the current record scope.
- Results from the prototype or one benchmark cannot establish universal safety or cross-domain effectiveness. Generalization must be tested on held-out settings and stated with limitations.

## 10. Approval record and remaining calibration

P-06.4 is approved and test-gated: the four outcomes, hard evidence/scope/schema/identity gates, type-aware value assessment, advisory-only LLM role, source-preservation boundary, lineage-aware corroboration, bounded batch/hold behavior, authorized-deletion route, mitigation matrix, and shadow-mode evaluation are accepted. Numeric thresholds, sensitive-data policy details, source-only search integration details, and calibrated release criteria remain follow-up settings. This records the approved design; it does not claim implementation or measured performance.
