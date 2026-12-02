# P-14 Proposal: End-to-End Observability and Resource Accounting

**Milestone:** Prototype readiness, P-14  
**Status:** User-approved 2026-11-30; design complete; instrumentation and acceptance checks remain  
**Purpose:** Define what the prototype records so that token use, model/API cost, graph work, latency, failures, and total lifecycle cost can be measured separately and reproduced.  
**Applies to:** ingestion, extraction, entity resolution, write admission, graph writes, updates, cache operations, background consolidation, retrieval, TERRA evidence grading, answer generation, answer grading, retries, and final responses.

## 1. Approval record

The user approved the provider-neutral instrumentation and accounting contract on 2026-11-30. This settles the design and required measurements; it does not select a hosted observability vendor, claim that savings have been achieved, or mean the system has been instrumented.

## 2. Recommendation

Use a **provider-neutral trace and event contract aligned with OpenTelemetry**, plus an append-only accounting record for every model/API attempt and every top-level ingestion, maintenance job, or query. Record all benchmark/prototype runs without sampling. Use the provider's returned usage values whenever available. Keep raw measured usage distinct from estimated tokens, derived costs, local compute measurements, and final billing data.

Do not make the observability UI or an automatically maintained model-price catalog the financial source of truth. Store the provider/model identity, usage breakdown, price-table version and effective date, currency, and cost method with each calculation. If a provider does not report usage or a matching price is unknown, mark it as estimated or unknown. Never silently present an estimate as an invoice amount.

Use standard GenAI span attributes where applicable, but pin a specific OpenTelemetry GenAI convention revision and map it into the project's stable internal schema. The official GenAI conventions are under active development, so names may change. OpenLLMetry is a candidate instrumentation library because it emits OpenTelemetry-based data across LLM, vector, and framework integrations; adopting it is optional and must be tested against P-10 privacy requirements. No telemetry backend is selected in this proposal.

## 3. Why stage-level observation matters

An end-to-end answer time or token total cannot tell us whether a result was expensive because of parsing, graph traversal, repeated retrieval, an answer retry, or grading. A trace must preserve the parent-child chain from one experiment case to the complete operation and its substeps. Each model call is a distinct child span, including failed and retried attempts.

Research supports evaluating pipeline modules separately: RAGChecker diagnoses both retrieval and generation, and RAGPerf profiles modular RAG stages rather than collapsing behavior to one final score. Observability implementations such as OpenLLMetry, Langfuse, and Phoenix show practical ways to connect nested traces, usage, latency, errors, and estimated cost. They are references; P-14 does not select or copy a specific platform.

## 4. Trace and event hierarchy

Use this logical hierarchy regardless of physical storage or telemetry UI:

```text
Experiment / benchmark run
└── Case or workload item
    └── Top-level operation / workflow
        ├── agent or orchestration step(s), tool call(s), and handoffs (when applicable)
        ├── Input parse / extraction
        │   ├── parser or extractor attempt(s)
        │   └── embedding / entity-linking / write-admission call(s)
        ├── Graph write / update OR background-maintenance job
        └── Query
            ├── query understanding and graph-directory route
            ├── cache lookup (when enabled)
            ├── candidate retrieval / typed traversal / ranking
            ├── evidence preparation
            ├── TERRA evidence-sufficiency grade
            ├── bounded retrieval expansion(s), if needed
            ├── TERRA answer generation
            ├── TERRA answer-support grade
            └── response finalization
```

The hierarchy must preserve `trace_id`, `span_id`, and `parent_span_id`. Give each logical operation an idempotent `operation_id`; assign a new unique `attempt_id` to every provider attempt, including fallbacks. Also distinguish an application-level attempt from each wire/transport attempt made by an SDK, gateway, or middleware layer: record `transport_attempt_id`, retry owner/layer, provider request ID, and parent logical attempt. Instrumentation must expose hidden retries or disable them in favor of one visible retry owner; never estimate wire attempts by multiplying configured retry limits. A retried call is another attempt and must not overwrite the failed attempt. Background work gets its own job trace and may link to the source interaction or affected memory records without being falsely counted as synchronous query latency.

## 5. Required event fields

Each event/span records the following fields when relevant:

| Field group | Required fields |
|---|---|
| Identity and hierarchy | Schema version, trace/run/case/operation/workflow/step/span/parent IDs, attempt number, idempotency key reference, stage name, operation name, and whether work is synchronous, retry, cache, delegated/tool, parallel, or background. |
| Outcome | Start and end time, monotonic elapsed duration, status (`success`, `partial`, `failed`, `aborted`, `abstained`, `cached`), bounded error type/code, retryable flag, and final disposition. Do not put raw exception dumps into normal telemetry. |
| Model/provider call | Provider, requested model, actual response model, endpoint/provider region when safely available, model/prompt/schema version or hashes, service tier, logical and transport attempt IDs, retry owner/layer, provider request/response ID where permitted, streaming time-to-first-token, first/last chunk time, cancellation/disconnect state, and partial-output status when applicable. Tool and external API calls receive equivalent child spans with tool/service name, version, outcome, timing, resource units, and authorization/scope decision reference (never credentials). |
| Token usage | Provider-reported input/prompt and output/completion tokens; cached input read/write tokens; reasoning tokens when separately reported; modality-specific counts (text/image/audio/video/other/unknown); total; and usage source/quality (`provider_reported`, `provider_billed`, `locally_counted_estimate`, `missing`). Keep subsets and totals consistent; don't add a subset twice. |
| Monetary cost | Cost amount, currency, cost type (`provider_reported`, `rate_card_calculated`, `invoice_reconciled`, `unknown`), rate-card ID/version, rate effective date/source, token category/units priced, service/billing mode (for example batch, realtime, cached, modality, region/tier), tier/discount assumptions, and calculation version. Preserve native currency and normalized currency separately if converted, including FX source/date. |
| Non-model work | Database operation type, graph ID/reference, candidate/record/node/edge counts, traversal hops/frontier, rows/bytes where practical, cache hit/miss/stale reason, parser/extractor type/version, embedding dimensions/model if used, and CPU/GPU/wall-time or other metered resource where available. |
| Privacy and experiment context | Pseudonymous caller/scope reference, input family, query class, policy/config version, experiment arm, prompt/template hash, privacy classification, code commit, dependency/model adapter versions, corpus/data version, hardware/runtime profile, concurrency/load, and warm/cold cache condition. Avoid full source text, raw prompts, answers, secrets, access tokens, and identifying graph names in the general telemetry stream. |

Use high-cardinality IDs in traces/events, not as metric labels. Use bounded labels such as stage, provider, model family/version, operation type, input family, outcome, and experiment arm for aggregate metrics.

Example normalized model-call event (illustrative; the final schema is versioned during implementation):

```json
{
  "schema_version": "p14.v1",
  "event_id": "attempt-event-id",
  "event_type": "genai.call.completed",
  "trace_id": "trace-id",
  "span_id": "span-id",
  "parent_span_id": "retrieval-or-answer-stage-id",
  "operation_id": "logical-call-id",
  "attempt_id": "unique-attempt-id",
  "stage": "terra.answer_grade",
  "provider": "provider-name",
  "requested_model": "model-requested",
  "response_model": "model-that-ran",
  "started_at": "2026-11-30T00:00:00Z",
  "duration_ms": 412,
  "outcome": "success",
  "usage": {
    "source": "provider_reported",
    "raw_usage": {"prompt_tokens": 1200, "completion_tokens": 90},
    "input_tokens_total": 1200,
    "input_tokens_cache_read": 0,
    "input_tokens_uncached_billable": 1200,
    "output_tokens_total": 90,
    "output_tokens_reasoning_subset": null
  },
  "cost": {
    "type": "rate_card_calculated",
    "amount": 0.00042,
    "currency": "USD",
    "rate_card_id": "provider-rate-card@2026-11-30",
    "rate_source": "provider-published-pricing",
    "calculation_version": "1"
  },
  "config": {"prompt_hash": "sha256:...", "adapter_version": "..."},
  "privacy": {"content_captured": false, "scope_ref": "pseudonymous-reference"}
}
```

`raw_usage` preserves what the provider returned; normalized fields make cross-provider comparisons possible. The adapter documents whether cached/reasoning values are included in each total. A `null` means not reported; it must not be treated as zero. The example cost is illustrative and is not a current price quote.

## 6. Token, cost, and resource accounting rules

### 6.1 Tokens

1. Provider-returned usage for a particular attempt is authoritative for that attempt. Record all billed input/output usage, even if the model call failed after incurring a charge.
2. Keep provider-billed counts distinct from provider-reported-but-not-billable counts if the provider exposes that distinction.
3. Record cached input, reasoning output, and modality-specific usage separately when available. Totals must follow the provider's semantics and must not double-count categories that are subsets.
4. If usage is absent, a local tokenizer count may be recorded only as an estimate, with the exact tokenizer/model revision and estimation method. Do not treat text-token estimates as accurate for hidden reasoning, cached-token rates, or multimodal payloads.
5. If both usage and cost are unavailable, report them as unknown. Do not fabricate zeros: zero means measured no usage; unknown means unavailable.
6. Persist an `attempt.started` event before dispatch when possible, then append `attempt.completed`, `attempt.failed`, `attempt.partial`, `attempt.cancelled`, or `attempt.unknown_after_crash`. Do not overwrite the earlier event. A caller disconnect or cancellation after streaming begins may still incur usage; record received chunks/partial output and provider-reported usage if available, otherwise leave final usage unknown pending reconciliation. If the process dies after a provider may have charged but before usage is recorded, mark the attempt unknown and reconcile against provider request IDs/billing exports; do not count it as zero usage/cost.
7. If telemetry persistence fails before or during a provider call, do not silently fabricate a complete ledger. Keep product availability policy separate from accounting: proceed only under the configured policy, retain a local durable spool/sequence if available, and mark accounting coverage incomplete until reconciled. A missing `attempt.started` event is a measurement gap, not evidence that no call occurred.

### 6.2 Monetary cost

For each model/API attempt, calculate a reproducible estimate from the usage categories and a versioned rate card, unless the provider supplies an exact billable amount. Save the rate source, effective date, service tier, currency, and calculation version. A later price change must not silently recalculate a historical trace; preserve the original calculation and allow a separate restatement.

Report three distinct amounts:

- **Provider-reported/billed API cost:** only when the provider returns or a billing export confirms it.
- **Rate-card estimate:** computed from measured usage and a dated price schedule, with assumptions visible.
- **Other infrastructure/resource cost:** local compute, GPU, storage, parser/OCR/transcription service, database, and telemetry-system resources. Keep measured units and monetized estimates separate; identify the allocation rule when a shared resource is converted to money.

Do not combine a USD estimate with unpriced local compute or unknown costs and call the result “total cost.” Where complete monetization is unavailable, label the result **known direct API cost plus separately reported unpriced resources**. Apply the same distinction to OCR/ASR, embedding, reranking, search, database, object storage, backup, and telemetry services: capture provider-reported usage/invoice amounts when exposed; otherwise report metered units and an explicit allocation method or leave dollars unknown. Shared subscriptions and fixed infrastructure charges must not be assigned to individual calls without a disclosed allocation rule. FX conversion records the source and timestamp; taxes, discounts, credits, and negotiated rates are included only when supported by billing evidence.

#### Billing reconciliation and true-ups

Keep billing exports as a separate reconciliation source, never as an overwrite of call-level raw usage or the original rate-card estimate. A reconciliation record must include provider account/project alias, service and billing category, billing-period bounds, source and import timestamp, native currency, aggregation granularity (request, batch, day, project, invoice, or unknown), matched and unmatched usage/cost, coverage, variance, and reconciliation status. Match by provider request ID when available; otherwise use the narrowest defensible grouping and label it aggregate/unmatched. If only a monthly or project-level invoice exists, do not claim exact per-call billed cost. Add an immutable true-up/restatement linked to the original estimate and reconciliation record; retain both original and adjusted values and the allocation method.

### 6.3 Latency and parallel work

Use monotonic clocks for elapsed duration. Record queue wait, stage wall time, provider-call duration, and time-to-first-token separately when applicable. The top-level end-to-end duration is measured directly. Do not calculate it by summing child spans, because stages can overlap or run in parallel. For parallel work, report the critical path and aggregate work duration separately.

### 6.4 Retries, caches, and background work

- Count each retry/fallback/provider attempt and its usage/cost, including failed attempts. The final successful answer's cost includes the attempts that led to it.
- Report cache lookup and hit/miss/stale outcomes. P-11 caches evidence, not final answers; generation and TERRA grading still occur after a cache hit, so their costs remain counted.
- Attribute background consolidation and experience-summary costs to their own job IDs. Report them separately from synchronous query costs, then include them in lifecycle totals.
- Preserve exact ingestion and update cost per source/record/job. If later amortizing these costs over queries, show the denominator and time horizon; never mix amortized values with directly measured per-query usage.
- Attribute SDK/gateway transport retries beneath the logical attempt so request count and billable use are visible without counting one response's usage twice. A fallback to another model/provider is a distinct call, not merely a label change.

## 7. Stages that must be instrumented

| Lifecycle area | Minimum measured stages |
|---|---|
| Intake and extraction | Input validation, format detection, each selected parser/extractor/ensemble branch, OCR/ASR/transcription or other modality services, normalization, and unsupported-input fallback. |
| Memory construction | LLM extraction, candidate entity matching, disambiguation, schema/relation validation, write admission, embedding/index work, transaction wait/commit, retry/reprocessing, and resulting record counts. |
| Updates and lifecycle | `UPDATES`/`EXTENDS` application, archive/rollback/delete, version/index/cache invalidation, backups or restore replay where measured, and authorization checks. |
| Background work | Scheduling/queue wait, context review, summary or experience candidate extraction, source validation, admission, graph writes, rejected candidates, and cache refresh/invalidation. |
| Query retrieval | Query understanding, scope check, graph-directory lookup, candidate signals, starting-node resolution, each bounded traversal/expansion, ranking, evidence coverage, context preparation/compression, cache result, and TERRA-directed retrieval expansion. |
| TERRA response | Evidence-sufficiency grading, each answer generation attempt, answer-support grading, correction/revision, refusal/abstention, citation validation, and response finalization. |
| Whole operation | End-to-end wall latency, total provider attempts, total billed/reported/estimated tokens, total direct API cost, measured non-LLM resources, final status/quality labels when available, and instrumented/uninstrumented gaps. |

Graph retrieval may consume no LLM tokens but still has measurable latency and compute. Conversely, parser and background model calls may be outside the immediate query; they still count in lifecycle cost.

The trace hierarchy can represent repeated agent steps, tool calls, delegation/handoffs, and parallel branches as child spans when those are later enabled. This is a measurement compatibility provision; agent-specific memory behavior remains deferred until after the prototype, as already agreed.

Also take periodic, versioned storage-footprint measurements: graph database and indexes, vector/lexical indexes, source blobs, cache, backup, and telemetry store where the prototype can measure them. Record bytes added/removed by ingestion/update where feasible and the measurement timestamp. Report storage growth separately from inference charges; do not infer storage cost without an explicit infrastructure rate and allocation rule.

## 8. Attribution and comparison outputs

P-14 should produce raw records from which the following can be calculated:

1. Input/output/cached/reasoning tokens and calls by stage, provider/model, input family, and experiment arm.
2. Successful, failed, retried, degraded, revised, and abstained operation counts.
3. Median, p90, and p95 latency by stage and end-to-end; include queue and critical-path distinctions.
4. Exact provider-reported cost, estimated cost, unpriced resource use, and known-cost coverage.
5. Ingestion/extraction cost per input record and per accepted memory record, including discarded/failed attempts.
6. Background-maintenance cost per job and affected record set.
7. Retrieval cost per query: database/search time, graph work, expansion count, context tokens delivered, and TERRA call totals.
8. End-to-end cost per query and, once P-15 labels answer correctness, cost per correct answer and quality/cost trade-offs.
9. Full lifecycle totals: ingestion + updates + maintenance + retrieval + answer + grader, with a separately stated query-count/horizon if costs are amortized.
10. Measurement coverage: proportion of operations with provider usage, exact costs, rate-card estimates, and missing data. Comparisons must disclose this coverage.
11. Provider billing reconciliation coverage and variance, separated by request-level matches versus aggregate/unmatched invoice amounts.

The question “does the graph save tokens?” must use prompt tokens sent to generation and grading, plus all retrieval-planning and correction calls. The broader question “does it reduce cost?” must include extraction/embedding/index updates, background work, retries, and other measured resources. Report both; fewer answer-context tokens alone are insufficient evidence of lower total system cost.

For lifecycle economics, report a break-even query count only when compared systems have comparable answer-quality requirements and complete enough cost coverage. Calculate cumulative cost over the same query workload and horizon, including ingestion/build, updates, maintenance, query retrieval, generation, retries, and priced infrastructure. State assumed query/update volume and allocation. If graph-system cumulative cost crosses the baseline, report the first crossing as an estimated break-even point; if it never crosses within the observed/specified horizon, say so. Calculate token break-even separately from monetary break-even. P-15 defines workload, quality constraints, and uncertainty intervals; do not extrapolate a small pilot into a universal production claim.

## 9. Storage, export, and privacy boundary

Telemetry is operational metadata, not semantic memory. Do not store trace spans as graph facts or use telemetry as a source of user answers. Keep telemetry in a separate append-only sink with an adapter/export interface; the exact storage product remains open, while retention and deletion follow the approved P-04e/P-09 rules. P-10.1 recipient and purpose authorization applies before any protected data is sent to an observability sink. The schema must support durable local prototype runs and a production observability collector without changing event meaning.

The prototype evaluation should retain complete metadata and attempt records for reproducibility, but default to **no raw prompt, answer, or source-content capture** in general traces. Store only identifiers, hashes, lengths, counts, and outcome codes unless content retention is explicitly needed for a controlled evaluation artifact with access and retention rules. Any retained content/diagnostic trace covered by a P-09 deletion must be purged or invalidated; only minimum non-content audit/tombstone metadata needed by P-09 may remain. A trace exporter or dashboard must not be allowed to block the memory request. Queue/spool events safely, retry export, and expose missing telemetry rather than silently dropping it. Provider cost/usage records must be durable and idempotent so export retries do not double-count.

OpenTelemetry GenAI conventions are currently marked as development in their dedicated repository. Pin the exact convention commit/version in configuration and in every experiment manifest; keep an internal schema version and a migration map. Use semantic conventions as an interoperability layer, not as the only retained accounting schema.

## 10. Research and project review

| Reference | What it contributes to P-14 | What it does not establish |
|---|---|---|
| [OpenTelemetry GenAI semantic conventions](https://github.com/open-telemetry/semantic-conventions-genai) | Common provider/model/operation and input/output token metrics; modality and reasoning-token breakdowns. | The GenAI conventions are still in development and do not define our full graph-memory lifecycle or authoritative billing ledger. |
| [OpenLLMetry GitHub project](https://github.com/traceloop/openllmetry) | Example of provider/vector-database/framework instrumentation emitting OpenTelemetry data. | It does not automatically capture every custom stage or guarantee correct billing and privacy policy for our system. |
| [Langfuse token/cost tracking](https://langfuse.com/docs/observability/features/token-and-cost-tracking) | Usage can be ingested or cost calculated from a versioned model price definition; custom usage/cost can be supplied. Its current docs explicitly avoid estimating token usage from text because estimates can misprice reasoning and cached tokens. | Its model catalog/dashboard must not replace raw provider usage and our versioned accounting record. |
| [Arize Phoenix tracing/metrics](https://github.com/Arize-ai/phoenix/blob/main/docs/phoenix/tracing/llm-traces/metrics.mdx) | Practical dashboards for latency percentiles, token categories, errors, and estimated cost. | Dashboard aggregation is not an accounting guarantee; a [reported token-category mapping issue](https://github.com/Arize-ai/phoenix/issues/13379) illustrates why cache/reasoning categories need validation against provider data. |
| [RAGChecker (NeurIPS 2024)](https://proceedings.neurips.cc/paper_files/paper/2024/hash/27245589131d17368cccdfa990cbf16e-Abstract.html) and [GitHub repository](https://github.com/amazon-science/RAGChecker) | Fine-grained diagnosis across retrieval and generation supports measuring stage-specific outcomes rather than one final score. | It is an evaluation framework, not a full observability or financial accounting ledger. |
| [RAGPerf (2026 preprint)](https://arxiv.org/abs/2603.10765) and [GitHub repository](https://github.com/platformxlab/RAGPerf) | End-to-end RAG performance profiling with modular stages and workloads including retrieval and updates. Useful as a system-benchmarking reference. | It is a preprint/framework reference and does not define our versioned cost/pricing or privacy contract. |
| P-05.3 extraction failure/retry contract | Requires logical extraction attempts, validation repairs, parser attempts, and HTTP/SDK transport requests to be counted separately under bounded retries. P-14 carries those distinctions into end-to-end usage and cost roll-ups. | P-05.3 defines extraction behavior; P-14 is responsible for cross-lifecycle measurement and accounting. |
| [RAGTrace (UIST 2025)](https://doi.org/10.1145/3746059.3747741) and [official GitHub repository](https://github.com/VIS-SUSTech/RAGTrace) | Traces retrieval-to-generation relationships and supports source/evidence-level diagnosis, motivating linkage from retrieved evidence through grading and response. | It is an analysis/visualization system, not a billable-usage ledger or full lifecycle-cost specification. |
| [LiteLLM cost tracking and spend logs](https://docs.litellm.ai/docs/proxy/cost_tracking) and [cost-discrepancy guidance](https://docs.litellm.ai/docs/troubleshoot/cost_discrepancy) | Implementation reference for per-request usage/cost records, pricing maps, and reconciling mismatches among observed usage, pricing formulas, and provider bills. | It is not selected as our gateway or source of truth; its pricing map and retry behavior must be verified against selected providers. |
| P-07 retrieval proposal and P-13 TERRA proposal | Define which memory retrieval and TERRA stages must appear in traces, including bounded expansions and evidence/answer grading. | Instrumentation will not by itself prove retrieval quality, correctness, or architectural benefit. |

## 11. Failure scenarios and mitigations

| Failure | Mitigation |
|---|---|
| Provider returns no usage or a usage schema changes | Preserve raw response metadata where safe, mark usage missing/estimated, pin provider adapter version, and add a compatibility check before changing adapters. |
| Model identifier does not match a rate-card entry | Store usage; set cost to unknown; do not substitute a similarly named model's price. Add a reviewed versioned rate entry later. |
| Pricing changes or cached/reasoning token categories are mispriced | Store the dated rate-card snapshot and category-level counts per attempt; reconcile representative traces with provider billing exports; restatements create a new calculation record. |
| Token categories are counted twice | Specify subset/total relationships; validate that modality and cache/reasoning breakdowns reconcile to totals according to the provider's semantics. |
| Retries or failed calls disappear from totals | Emit a child attempt record before/after every provider call; make it idempotent by `attempt_id`; test failures that incur usage. |
| Process crashes after dispatch but before usage is persisted | Keep the durable `attempt.started` event; mark unresolved attempts `unknown_after_crash`; reconcile by provider request ID/billing export; never assume zero usage/cost. |
| Parent and child totals are added twice | Store raw attempt usage on call spans and derive operation totals from leaves; never add both a parent aggregate and its child components. |
| Parallel stages make summed latency exceed request time | Measure top-level elapsed time independently and compute critical path from span dependencies; report aggregate work separately. |
| Cached evidence is mistaken for a cached final answer | Record cache stage separately; always count the subsequent TERRA generation and grader calls under the approved P-11 behavior. |
| Background work is omitted or misattributed to one user query | Give each job a separate trace, source-memory dependency list, and job cost; show synchronous query and lifecycle totals separately. |
| Parser/embedding/DB work has no dollar price | Retain wall/CPU/GPU/bytes/API units and report them as unpriced resources; do not make a false “all-in cost” claim. |
| Telemetry exporter/storage is unavailable | Spool events durably and idempotently; application operation continues unless P-10/policy makes a specific audit event mandatory; report telemetry gaps. |
| Trace contains private text or secrets | Disable content capture by default; redact credentials; restrict scope IDs; test logs/export payloads; honor retention and deletion rules applicable to operational records. |
| Trace labels expose user IDs or create unbounded metric cardinality | Use pseudonymous IDs in traces; do not place request/scope/record IDs in metric labels; constrain labels to bounded categories. |
| Instrumentation overhead distorts performance | Measure instrumented versus minimally instrumented runs, report overhead, and keep consistent instrumentation across baselines. |
| Model/provider/prompt/retrieval settings change between runs | Record immutable experiment manifest with code commit, schema, prompt hashes, provider/model requested and actual, retrieval policy, data/corpus version, rate-card revision, and run seed/configuration. |
| Some requests lack telemetry but appear successful | Mark trace completeness and stage coverage; reconcile top-level operation counts with accepted API operations and provider usage exports; disclose missing-data rate. |
| SDK/gateway performs hidden transport retries, or fallback adds calls | Expose each wire attempt and provider request ID under the logical operation, or configure a single visible retry owner; distinguish logical attempts from transport requests and test roll-ups for omissions/duplication. |
| Stream is cancelled/disconnected after partial output | Record cancellation point, partial-output status, provider usage if returned, and unresolved/unknown billing otherwise; reconcile later instead of recording a zero-cost failure. |
| Provider invoice is delayed, aggregated, or has no request IDs | Preserve per-call rate-card estimates and raw usage; record invoice granularity, matched/unmatched totals, coverage, and variance; append a true-up without rewriting the estimate or inventing per-call invoice costs. |
| Automatic and manual instrumentation both record the same provider call | Define one canonical usage owner per provider response; deduplicate by stable provider request ID plus attempt identity where available; parent spans aggregate only and never add to leaf totals. |
| Cost comparison ignores amortized graph build/maintenance or assumes arbitrary query volume | Publish cumulative lifecycle curves and a conditional break-even query count under an explicit shared workload/horizon; keep token and monetary break-even separate and include quality constraints. |
| Deletion request conflicts with telemetry retention | Do not retain source/prompt content by default; apply P-09 purge/invalidation to any retained content traces; keep only the P-09-authorized minimum non-content tombstone/audit metadata and document what remains. |
| Very high-cardinality or unbounded trace volume | Store full traces for prototype benchmark runs; apply retention/aggregation policy for later deployment while keeping provider usage ledger unsampled and reconcilable. |

## 12. Prototype acceptance checks

These are required checks after the design is approved; they are not being run as part of this proposal:

1. A successful and a failed provider call each produce one attempt record; a retry produces a distinct attempt and rolls up once.
2. A simulated process crash after provider dispatch leaves an unresolved attempt marked unknown and triggers reconciliation, rather than recording zero tokens/cost.
3. Provider input/output/cache/reasoning/modality usage maps correctly; missing usage stays missing or explicitly estimated.
4. A rate-table change does not rewrite the historical cost calculation; a new rate-card version produces a separately identifiable restatement.
5. The graph query trace covers directory routing, candidates, traversal, evidence preparation, and retrieval expansions; stage durations are not inferred by dividing total time.
6. A TERRA query reports evidence grading, generation, answer grading, revisions, and abstention separately.
7. A P-11 cache hit records retrieval work saved while still accounting for generation and grader usage.
8. P-12 background work has an independent job trace and appears in lifecycle totals without inflating the synchronous query duration.
9. Concurrent requests cannot mix trace IDs, scopes, provider usage, or evidence metadata.
10. Export/storage outage does not double-count or silently erase usage; the event can be replayed idempotently.
11. Trace defaults contain no full user source, prompt, answer, credential, or access token; labels remain bounded; P-09 deletion removes controlled content traces and retains only permitted tombstones.
12. Instrumented and baseline configurations use the same trace/event schema and report instrumentation overhead.
13. Experiment reports disclose usage source quality, cost coverage, unpriced resources, missing stage data, hardware/runtime/load/cache configuration, and rate-card version.
14. SDK, gateway, model fallback, and application retries produce distinguishable records; roll-ups count every billable attempt exactly once.
15. A caller disconnect during streaming preserves partial output/usage or marks it unknown for later reconciliation; it is never silently recorded as zero.
16. An aggregate billing export creates a reconciliation record with explicit granularity and variance; invoice import does not overwrite request usage or imply unsupported per-request billed cost.
17. Automatic plus manual instrumentation for one provider response cannot double-count usage or monetary cost.
18. Evaluation calculates cumulative lifecycle and token totals over a stated query/update horizon and reports break-even only when supported by measured curves and quality constraints.
19. If the telemetry sink is unavailable at call start or completion, the operation records an explicit accounting gap and can be reconciled; it does not mark the call fully accounted.

## 13. Decisions left for P-15 or implementation

P-14 approval would settle the measurement contract and accounting rules. These details remain for later calibrated decisions:

- Which storage/export implementation to use for local prototype traces and eventual production telemetry.
- Operational-record retention and deletion treatment, coordinated with P-04e/P-09 and applicable data policy.
- Provider-specific rate card sources and billing export formats once model providers are selected.
- Exact numeric latency, cost-coverage, instrumentation-overhead, and missing-data acceptance thresholds.
- Which quality outcomes define “cost per correct answer”; P-15 must specify human/gold-scored correctness and comparisons.
- Invoice and provider-usage matching rules for selected providers, including which services expose request-level IDs and which only provide aggregate reconciliation.
- The workload horizon and query/update distribution used for lifecycle break-even reporting; P-15 owns benchmark values, while P-14 requires the measurements and calculation.
- Whether production dashboards use OpenLLMetry, Phoenix, Langfuse, or another backend. P-14 does not require any of them.

## 14. Summary for review

The proposal records every operation as a trace, every provider call and transport retry as an identifiable attempt, and every resource amount with its source and confidence. It distinguishes provider-billed or provider-reported usage from local estimates, dated price calculations, invoice true-ups, and unpriced compute. It includes partial streams, cancellation, billing mismatches, duplicate-instrumentation defenses, cached-token categories, parser and graph work, TERRA grading/generation, and asynchronous maintenance. It can show answer-time token use and lifecycle costs, including a conditional break-even query count under a stated workload and quality requirement. Exact provider reconciliation formats, telemetry implementation, privacy retention settings, benchmark horizon, and numeric acceptance thresholds remain implementation/P-15 decisions.
