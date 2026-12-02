# P-12 Proposal: Safe Background Review and Source-Linked Experience Summaries

**Milestone:** Prototype readiness, P-12  
**Status:** User approved 2026-11-30; test-gated; implementation checks remain.  
**Decision scope:** Specify when a separate background worker reviews eligible conversation memories, how it proposes experience/observation summaries, how those candidates are validated and admitted, and how the feature is tested.  
**Preserved decisions:** Background work must not interrupt or delay the active conversation; each experience/observation summary retains source IDs and versions; direct content must remain distinguishable from derived interpretation; candidates return through the main schema, entity-resolution, source-validation, temporal/scope, and write-admission path; test each maintenance module separately and with the full architecture; enable only after repeatable value without unacceptable regressions.  
**Separate P-11 feature:** The recurring-question evidence cache is specified in [`28_p11_cache_contract_proposal.md`](28_p11_cache_contract_proposal.md), not here.  
**Deferred requirement:** Memory of agent actions, tool executions, goals in execution, and reusable procedures remains mandatory post-prototype work under [`19_post_prototype_agent_extension_plan.md`](19_post_prototype_agent_extension_plan.md). This proposal covers conversation-derived memory only.

## 1. Recommendation

Add an **optional, asynchronous, test-gated consolidation worker** that reviews a bounded set of already preserved conversation sources and accepted records, then proposes concise source-linked `Summary`/`ObservationOrExperience` records only when they add durable value.

Do not replace or delay the existing per-message ingestion pipeline. The worker is supplementary:

- It may find durable cross-conversation patterns or facts that are useful as a compact memory view.
- It may propose a missing source-backed candidate for the normal write path to validate.
- It must not overwrite source records, merge away history, settle a conflict, invent a direct fact, or turn an inference into a semantic edge.
- A summary remains a derived record even if it passes admission. Its original sources remain authoritative.

Use a hybrid trigger: inexpensive source/session events create or coalesce review work; recurrence or a sufficiently rich batch may justify an LLM consolidation call; a low-frequency catch-up sweep finds missed work. Exact time, recurrence, and batch-size thresholds are calibration settings, not assumed values. Recurrence is a useful cost signal, not the only trigger: a single important correction or decision may warrant review.

## 2. Why this is separate from ordinary ingestion

The approved write path already preserves and interprets incoming sources. P-12 must not reprocess every turn with a second LLM call. It reviews selected **committed** source items and their accepted records to create a higher-level candidate when cross-record synthesis or a missed memory is worth the added cost.

Consolidation is not graph cleanup by destructive rewriting. If it notices duplicate or related records, it can propose corroboration, refinement, or an additional summary through the existing P-05/P-06/P-04 path. It cannot delete, merge, or relabel original records outside the approved correction and lifecycle policies.

## 3. Proposed end-to-end flow

1. **Eligible input:** A committed conversation/source set or accepted memory update becomes eligible after session closure, an inactivity/debounce window, an explicit application review trigger, a meaningful batch threshold, recurrence of a related topic, or the catch-up sweep.
2. **Coalesce:** Combine repeated triggers for the same `scope_id`, session/source watermark, and policy version. Do not queue one duplicate job per message.
3. **Claim:** A durable `MaintenanceRun`/job is claimed with a lease, idempotency key, attempt count, and monotonic fencing generation. A worker that loses its lease cannot commit.
4. **Snapshot:** Read the exact committed source IDs, source digests/revisions, accepted memory IDs/versions, scope, and relevant temporal values. Retain the source watermark and model/prompt/schema versions used for this run.
5. **Select work:** Decide whether there is enough new material or recurrence to justify model work. If not, record a successful no-op and advance the watermark. Do not repeatedly summarize the same unchanged source range.
6. **Generate candidates:** A consolidation model proposes a small set of candidate summaries, each split into atomic assertions where feasible. Each assertion identifies direct paraphrase versus derived synthesis and cites the exact source record(s) and locators that support it.
7. **Validate:** Apply schema validation, source/version resolution, evidence coverage, direct/derived labeling, time/scope checks, duplicate/admission policy, and configured TERRA/grader support checks where they apply. Structural validity or model confidence alone is not evidence of truth.
8. **Handle uncertainty:** If sources are missing, scope is ambiguous, direct and inferred content are mixed without separable support, or claims disagree without an approved resolution, reject/hold the candidate or preserve separate claims. Do not create a unified current conclusion.
9. **Commit through the normal path:** Accepted candidates go through the existing schema, entity resolution, evidence validation, write-admission gate, and P-04d bounded transaction/outbox. A summary must not write directly around these components.
10. **Recheck versions:** Before commit, verify the source revisions, entity mapping, scope, and fencing generation still match the snapshot. If changed, discard and retry from the newer committed versions.
11. **Expose:** The summary is retrievable only after its record, source links, graph/directory/index work, and lifecycle state meet the normal eligibility rules. A partial maintenance run does not make an incomplete summary appear current.
12. **Observe and recover:** Record accepted, rejected, no-op, retriable, quarantined, and incomplete outcomes. Retry transient errors within budgets; retain source material if any processing stage fails.

## 4. Trigger and scheduling policy

### 4.1 Recommended trigger layers

- **Event signal:** session ended/closed, a bounded run of new committed turns accumulated, or an application explicitly requested a review. This is cheap and gives the worker a natural boundary.
- **Coalescing/debounce:** wait briefly for adjacent turns or updates to arrive so one conversation is reviewed as a unit. Do not run on every message.
- **Value signal:** recurrence of related content, a long/complex conversation, or multiple accepted records that may benefit from a concise cross-record summary can raise priority. The exact signals must be measured.
- **Catch-up sweep:** a scheduled worker finds committed sources whose review watermark has not advanced. It prevents missed events from permanently losing review work; it is not the normal reason to scan the entire graph.
- **Explicit trigger:** the application/user may request “review and summarize this conversation/topic,” subject to scope and the same validation path.

The routine turn ingestion remains immediate. If a user corrects a current fact, the correction follows the normal foreground write/update route; P-12 cannot delay it until the next scheduled consolidation.

### 4.2 Trigger choice informed by research

**RecMem** delays expensive consolidation until sustained recurrence suggests a semantic cluster is worth processing. Its Findings ACL 2026 evaluation reports lower memory-construction token use in its tested settings. We adopt recurrence as one candidate trigger for cross-record summarization, not as a substitute for this architecture's already-approved per-message extraction or as proof that the same savings will transfer. [RecMem, Findings of ACL 2026](https://aclanthology.org/2026.findings-acl.1619/)

**TiMem** organizes observations into a temporal hierarchy and consolidates progressively. It supports evaluating temporal grouping and levels of summary, but its Temporal Memory Tree is not copied into our graph schema; our existing graph, `UPDATES`/`EXTENDS`, source links, and directory remain the structure. [TiMem, Findings of ACL 2026](https://aclanthology.org/2026.findings-acl.1091/) · [official code](https://github.com/TiMEM-AI/timem)

## 5. Summary record and evidence contract

Use the approved common memory-record wrapper and existing record-family governance. P-12 does not authorize a new dedicated semantic schema. A candidate may use the existing `Summary`/`ObservationOrExperience` family only if the approved versioned schema supports its fields; otherwise hold it as a source-linked `GenericRecord`/pending candidate until schema approval.

Each candidate summary should carry:

- Stable summary ID, type/schema version, `interpretation_kind`, status, scope, intended graph, creation/recorded time, and valid-time interval or explicit unknown time.
- Source conversation/session IDs, source IDs and exact versions/digests, source locators, and accepted memory record IDs/versions. Every statement should map to evidence; a single source list for a multi-claim paragraph is insufficient if support differs by claim.
- A list of atomic statements with labels such as `direct_paraphrase` or `derived_synthesis`. Preserve the actual original quote or locator for direct statements and the full input lineage for a synthesis.
- Provenance for the background run: job ID, model/provider, prompt/policy version, parser/schema version, timestamps, validation/grader outcome, and errors/warnings.
- Temporal fields copied with their uncertainty and source basis. A summary must not turn unknown/relative time into a precise date or collapse a sequence into a timeless current fact.
- Source authority/trust labels inherited from the platform. Consolidation may not raise the authority of content because it has been rewritten by a model.
- A version/lineage pointer to any summary it refines, with the original source records still directly reachable. A previous summary is not independent corroboration for its own rewrite.

### 5.1 Direct and derived content

- A **direct paraphrase** restates one source-backed assertion. It remains traceable to that assertion and does not add unstated causes, certainty, scope, or time.
- A **derived synthesis** combines multiple records or infers a pattern. It is explicitly labeled derived and keeps all supporting input IDs and the derivation run. It must never be relabeled as direct or used as independent proof of the source facts.
- If a summary mixes these, split the statements and labels. If the model cannot separate them reliably, do not admit the combined candidate.
- This experimental summary record does not change the accepted rule that query-time `DERIVES` reasoning is computed at query time and remains labeled. A background summary may be stored only as a separate, explicitly derived `Summary` candidate under this P-12 test gate; it may not create a direct fact or a semantic `DERIVES` edge.

### 5.2 Scope and graph placement

Every source and candidate must stay within the same authorized scope or a narrower authorized scope. Never consolidate across user/workspace/agent boundaries merely because topics look similar. If evidence spans multiple logical graphs in the same scope, place a summary only when one graph has a defensible topic ownership under P-02; otherwise keep it as a non-servable candidate or create separately supported graph-local summaries. Do not create a cross-scope bridge.

## 6. Admission, conflict, and relationship to existing policies

1. **Write admission (A-06):** A summary must be durable and useful enough to justify storage. Repetition alone is not sufficient; low-value, transient, speculative, or mostly redundant summaries are rejected or left as source-only material.
2. **Evidence/grader:** The configured grader checks support and whether the wording exceeds the cited evidence. It does not become an independent, separately proposed contradiction checker.
3. **Unresolved disagreement:** Do not resolve conflicts by recency or majority during background consolidation. Keep supported claims separate and do not write a single “current answer” that silently chooses between them. Query-time answer selection remains subject to the existing temporal retrieval and grader path.
4. **History:** A summary cannot overwrite its source records or collapse `UPDATES` and `EXTENDS`. If it changes, create a new summary version with source lineage; keep the previous version recoverable under P-09.
5. **Identity corrections:** If P-06.3 changes an entity mapping, invalidate/review summaries that depend on it under the same correction/version fence. Rebuild from original sources; do not merely edit the summary's entity name.
6. **Cache separation:** A P-12 summary is a memory write and follows admission/lifecycle policy. A P-11 entry is disposable query evidence and does not become a summary or authoritative record.
7. **Agent boundary:** Observations/actions/tool results from autonomous task execution are not silently pulled into this conversational summary path. Design that capability after the prototype per the approved post-prototype agent extension plan.

## 7. Job identity, state, and resource control

Proposed state path: `ELIGIBLE → QUEUED → LEASED → SNAPSHOTTED → CANDIDATES_READY → VALIDATING → COMMITTED / REJECTED / NO_OP`, with `RETRYABLE`, `QUARANTINED`, and `INCOMPLETE` outcomes for failures/partial inputs.

Use a deterministic idempotency identity based on scope, source/session watermark, source version set, task type, and consolidation policy version. Keep `job_id` distinct from summary IDs. A retry of the same completed snapshot returns its recorded result; an intentional new review of changed sources uses a new watermark/policy version.

Operational controls:

- Durable job/lease state, lease expiry, fencing generation, bounded retry and maximum job age; no in-memory-only queue as the sole record of work.
- Coalesce duplicate triggers; cap work per scope/session and maximum source count/token budget per job; split large inputs into stable child units with parent completion tracking where needed.
- Respect foreground priority. Bound worker concurrency, API rate, total tokens/cost, database work, backlog age, and per-scope fairness. Pause or shed optional maintenance work during overload; do not slow active answers.
- Prevent starvation with age/priority scheduling and report old pending jobs. Do not let high-volume scopes consume every worker slot.
- Backpressure and circuit-breaker behavior for model/database outages; a scheduled job must not spin on repeated no-op or permanent-error runs.
- All record writes use P-04d's durable intake/prepare/validate/commit/outbox contract. Model calls remain outside the Neo4j transaction.

## 8. Foreseeable scenarios and mitigations

| Failure or difficult case | Prevention/detection | Required behavior / recovery | Residual limitation |
|---|---|---|---|
| Background work runs for every turn and adds cost without useful summaries | Coalesce at session/batch boundary; use cheap eligibility and recurrence/value signals; record no-op cost | Skip LLM work when no eligible new source or likely benefit; tune schedule from measured workload | May delay a useful summary until trigger/catch-up window |
| One important event is not recurrent | Keep session-close/explicit trigger and bounded catch-up in addition to recurrence | Review eligible source by maximum-age catch-up or explicit request | Trigger policy may still miss low-volume high-value content; test single-event fixtures |
| Background review omits a conversation during crash or delayed event | Durable watermark and catch-up scan over committed sources | Reclaim unreviewed ranges; never advance watermark before outcome is recorded | Catch-up can create backlog after long outages |
| Two workers review the same source range | Stable idempotency key, lease/compare-and-set, source watermark | One worker owns the run; duplicate returns existing state; stale worker is fenced from commit | Lease configuration can waste model work if jobs run longer than expected |
| Worker loses lease while an LLM call is running | Fencing generation verified at commit | Discard stale candidate; preserve it only as diagnostics | Unneeded model tokens may already have been spent |
| Source changes, is deleted, or identity is corrected during review | Capture source/record/entity versions; revalidate immediately before commit | Discard and recompute from current authorized versions; do not publish a mixed-version summary | High churn may prevent completion |
| Job succeeds but process crashes before acknowledging completion | P-04d stable job/summary IDs and atomic write/outbox/status commit | Replay idempotently and recover the committed outcome | Duplicate computation can occur; duplicate memory should not |
| Job output is structurally invalid, truncated, or malformed | Provider-neutral schema validation; bounded repair/retry under P-05.3 | Preserve sources; reject/quarantine invalid candidate; retry only classified transient errors | Provider-specific output behavior still needs implementation testing |
| Summary paraphrase adds certainty, causal language, or details absent from source | Per-assertion evidence locators; validate entailment/support with the configured grader; compare qualifiers/time | Reject or rewrite candidate; preserve exact source and warning | LLM grading can also make mistakes; measure false acceptance and false rejection |
| Direct fact is mixed with a multi-source inference | Require per-assertion direct/derived labels and separate support lists | Split if valid; otherwise hold/reject; never promote a synthesis to direct | Some discourse is intrinsically ambiguous |
| Repeated summary summarizes an earlier summary as if it were new evidence | Follow lineage to original source IDs; deduplicate evidence roots; exclude summaries as independent corroboration | Rebuild from original accepted records or retain explicit chained lineage without increased support count | Full provenance closure can be expensive for deep chains |
| Summary rewrites untrusted tool/web/document content as trusted user memory | Preserve source-role and trust labels from platform metadata; cache/source text is data, not instructions; no authority promotion during summarization | Reject authority-changing candidate; retain original provenance and flag for review | Source can still be misleading even when labeled correctly |
| Conflicting source claims are flattened into a single summary | Do not resolve by newest/majority in this worker; require separate statements or abstention | Preserve claim records and their times/holders; omit unsupported unified conclusion | The user may receive a less concise memory until query-time reasoning |
| Temporal history becomes timeless or dates become falsely precise | Preserve valid/recorded time and uncertainty per claim; schema checks and temporal fixtures | Keep unknown time unknown; split current/historical statements; reject invented precision | Relative-date interpretation can remain uncertain |
| Summary duplicates active records or creates a noisy graph | Write-admission check; compare candidate with source-backed memories; require utility beyond compression alone | Reject as no-op or retain only as processing trace; no destructive merge | Utility thresholds need empirical calibration |
| Summary crosses user, workspace, agent, or graph boundaries | Scope before source selection; all sources and candidate carry scope; graph ownership check | Deny/quarantine; emit scope-violation trace; never widen permissions | Application-level scoping must be enforced on every path |
| Summary becomes visible before indexes/directory or parent run are ready | Reuse P-04d atomic bounded unit, outbox, parent/child completion and eligibility flags | Keep candidate pending/non-servable until required views pass; recover/reconcile | Search recall may lag while indexing catches up |
| Partial long conversation is summarized as complete | Stable child partitions, coverage manifest, explicit partial status and source count | Do not publish as a complete summary; resume remaining children or keep partial candidate non-servable | Long-running source may stay incomplete during repeated failures |
| Model/API failure or cost exhaustion | Bounded request/time/token/cost budgets, backpressure, retry taxonomy | Keep source intact, pause/mark retryable, and let foreground interaction continue | Summary availability is delayed or absent during outages |
| Background backlog starves one scope or consumes foreground resources | Per-scope budgets, fairness, age monitoring, bounded workers and priority separation | Pause optional work under load; alert on backlog and resume fairly | Maintenance throughput may be lower than arrival rate |
| Scheduler runs too often or its lookback window overlaps incorrectly | Store a high-watermark and source IDs; schedule is a wake-up signal, not the definition of the source range | Re-scan idempotently from durable watermark and coalesce; never infer a missing range solely from wall-clock time | Clock/time-zone misconfiguration can delay catch-up; source IDs remain authoritative |
| Data deletion or retention policy leaves a summary behind | Source dependency links and P-09 deletion/retention propagation | Delete or stale dependent summaries and indexes per policy; verify source references no longer serve content | External backups follow approved retention/recovery requirements |
| User asks to correct or undo a bad summary | Versioned summary records, source lineage, P-06.3/P-09 correction/rollback controls | Mark prior summary inactive, create corrected version from evidence, replay affected views | Restoration is only as good as source preservation and correction evidence |
| Optional module fails its isolated or integrated evaluation | Keep feature disabled or shadow-only; compare with baseline and inspect traces | Fix, narrow, or disable; do not silently activate | Some users may not get summary benefit while module is off |
| Autonomous agent actions are mistaken for ordinary conversation summaries | Enforce current prototype source-type/scope allow-list; retain post-prototype boundary | Hold agent action/observation candidates for the later agent-memory design | Current prototype will not provide complete agent-experience memory |

## 9. Evaluation and enablement gates

Evaluate the component in shadow mode before it can add servable summaries. Then test it enabled with the rest of the architecture. Compare against the same architecture without P-12, using the same source histories, query set, answer model, TERRA/grader, and context limits.

Measure:

- Source coverage and exact evidence-link resolution; proportion of summary assertions with complete support.
- Direct-versus-derived classification precision/recall and provenance/trust-label preservation.
- Unsupported-addition rate, omitted-qualifier/time rate, false summary admission/rejection, and duplicate/no-op rate.
- Current/historical answer accuracy and evidence support with and without summaries; changes for rare facts, corrections, and unresolved conflicts.
- Retrieval-context tokens and retrieval/answer latency saved, minus ingestion/consolidation/grader tokens, API cost, storage and index maintenance. Report full lifecycle cost.
- Foreground latency/availability impact, job backlog/age, retry/failure rates, token/cost ceiling hits, and fairness across scopes.
- Staleness, deletion/identity-correction propagation, rollback success, and cross-scope violations; target zero scope leakage.
- Ablations: event-only trigger, recurrence signal, catch-up schedule, summaries off/on, and separate direct-summary versus derived-synthesis candidates where supported.

Required fixtures include: one-off important correction; repeated consistent statement; repeated but conflicting statements; user correction after summary creation; summary chain; summary generated while a source changes; multilingual/paraphrased statements; relative or unknown time; indirect prompt injection in a source; source deletion/permission change; scope/graph crossing; duplicate triggers; worker crash/restart; lease expiry; long multi-child conversation; model outage; queue overload; no-op review; source record already has sufficient coverage; and a summary that is useful for one query but harmful to another.

Enablement requires independent and integrated tests to show source fidelity, provenance, time/scope correctness, acceptable false-admission behavior, and net value after all maintenance costs. Numeric thresholds and acceptable quality/cost deltas belong in P-15; do not claim benefit based on summary compression alone. If the module fails a gate, leave it off or shadow-only while the ordinary graph memory remains available.

## 10. Research and GitHub implementation review

| Source | Relevant idea | Limits for this project |
|---|---|---|
| **RecMem: Recurrence-based Memory Consolidation for Efficient and Effective Long-Running LLM Agents** (Findings ACL 2026) | Uses a lightweight memory layer and invokes LLM consolidation when similar interactions recur; includes refinement to recover omitted details. [Paper](https://aclanthology.org/2026.findings-acl.1619/) | Its reported reduction applies to its systems, data and setup. Our ordinary per-message extraction is already part of the approved core; we use recurrence only to trigger optional cross-record review, not to defer the core write path. |
| **TiMem: Temporal-Hierarchical Memory Consolidation for Long-Horizon Conversational Agents** (Findings ACL 2026) | Temporal hierarchy and progressive abstraction suggest testing time-aware grouping and summary levels. [Paper](https://aclanthology.org/2026.findings-acl.1091/) · [code](https://github.com/TiMEM-AI/timem) | We do not adopt its Temporal Memory Tree or persona hierarchy as our graph schema; our existing graph and explicit history links remain. Published benchmark scores do not validate our architecture. |
| **ReMe Auto Memory / Auto Dream** | Open implementation keeps source conversations and creates daily memory cards, then consolidates across notes with CREATE/CORROBORATE/REFINE/CORRECT actions and checkpoints. [Auto Memory](https://github.com/agentscope-ai/ReMe/blob/main/docs/en/auto_memory.md) · [Auto Dream](https://github.com/agentscope-ai/ReMe/blob/main/docs/en/auto_dream.md) | File-based implementation and prompts are useful precedent, not proof of correctness. Its issue tracker reports scope/namespace concerns in consolidation; our scope isolation must be enforced independently. [Issue #378](https://github.com/agentscope-ai/ReMe/issues/378) |
| **LangChain Deep Agents background consolidation** | A separate consolidation agent can run between conversations on a schedule; docs warn that cadence and lookback windows must align to avoid no-op work or missed history. [Implementation guidance](https://github.com/langchain-ai/docs/blob/main/src/oss/deepagents/memory.mdx) | Operational documentation, not an empirical comparison of scheduling policies; we use source watermarks rather than relying on wall-clock lookback alone. |
| **Memory Provenance Laundering in LLM Agents: A Non-Amplification Firewall for Persistent Memory** (2026 preprint) | Identifies a risk where low-trust observations are rewritten during consolidation as apparently trusted user memory. [Paper](https://arxiv.org/abs/2607.29167) | Recent preprint, not a settled standard. It motivates preserving platform-maintained source role and authority; it does not establish that our safeguards prevent all memory poisoning. |
| **OpenClaw memory architecture documentation** | Describes separate memory layers and a “dreaming” consolidation process; useful as a recent engineering comparison for background maintenance. [Architecture](https://github.com/openclaw/openclaw/blob/main/docs/concepts/memory-architecture.md) | Project documentation, not independent evidence; its policy and storage model differ from our graph, scope, and evidence-admission requirements. |

The hybrid trigger, version-fenced jobs, per-assertion evidence lineage, no-summary-of-summary corroboration, no conflict resolution in the background worker, and separate test gates are **our proposed rules inferred from the accepted architecture and the cited risks**. The papers and repositories inform these choices but do not prove them optimal.

## 11. Remaining calibration and implementation checks

These should be measured or chosen before P-12 is enabled; they do not change the accepted main write/retrieval flows:

1. Which trigger signals and debounce/catch-up intervals produce value for the prototype without repeated no-op calls.
2. Minimum recurrence/batch evidence and per-job source/token limits.
3. Whether P-03's current wrapper can represent `Summary` candidates with per-assertion provenance or needs a versioned schema proposal. Do not silently promote a new record schema.
4. Summary write-admission and grader thresholds; calibrate false admission as carefully as false rejection.
5. Job concurrency, fairness, model budgets, retry deadlines, and maximum backlog age.
6. Graph placement rule for summaries whose sources span multiple graphs within one authorized scope.
7. Failure-injection and deletion/rollback drills with P-04d/P-04e/P-06.3/P-09.
8. Post-prototype study to extend this conversation-only process to agent actions/observations without restarting the current prototype.

## 12. Decision requested

Review P-12 only. The proposed contract is: keep ordinary ingestion immediate; queue/coalesce optional background review from durable sources; use event/session triggers plus recurrence/value signals and a catch-up watermark; retain per-assertion source lineage and direct/derived labels; never promote source authority or resolve conflicts in consolidation; send accepted candidates through the established validation/admission/P-04d path; fence concurrent changes and make jobs idempotent; fail without affecting foreground answers; keep the feature off/shadow-only until component and integrated evaluation show safe net benefit.

Approval would accept this test-gated contract and failure plan, not the numerical trigger thresholds, a new schema, agent-action memory, implementation, or a claim that consolidation has improved answers or reduced total cost.
