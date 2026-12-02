# Prototype Record-Family Scope: Research-Informed Proposal

**Milestone:** Prototype-readiness, P-03: node/edge record contract  
**Status:** Approved by the user on 2026-11-27 for the current prototype scope. The mandatory post-prototype agent-extension requirement remains separately approved. Expanded research and failure-mode mitigations are in [`18_record_family_scope_mitigation_review.md`](18_record_family_scope_mitigation_review.md).  
**Preserves:** The approved broad-input requirement, immutable source envelope, GenericRecord fallback, approved Fact/Claim payload, and prototype-only Event payload. This decision concerns semantic record families the prototype interprets; it does not narrow which input files it can preserve.

## 1. Decision to make

Which typed memory records should the first prototype interpret and project into the graph, and which should remain as source records or be implemented only as test-gated extensions?

Keep three ideas separate:

1. **Input family:** text, JSON, PDF, audio, image, code, and so on. The approved source envelope accepts and preserves inputs broadly; the approved parser plan selects tools by input family.
2. **Semantic record family:** what the interpreted content means, such as a claim, event, preference, plan, procedure, or summary.
3. **Graph structure:** entities, meaningful relations, event roles, and provenance links used for routing and retrieval.

A PDF is an input format; a preference inside it is a semantic record; `PREFERS` or a named preference frame is the graph representation. Supporting any input does not require an expert semantic schema for every input type on day one.

## 2. Recommendation

### Always supported by the prototype intake

- **SourceItem + processing-run records:** preserve original content/bytes, scope, provenance, timestamps, parser/extractor version, and partial/failure state. This is already approved.
- **GenericRecord fallback:** keep any preserved source or partial interpretation available without inventing semantic meaning. This is already approved.

### Core typed semantic records for the prototype

1. **Fact/Claim — approved.** Store source-backed propositions with the approved per-holder factuality, polarity, world mode, discourse act, nested claim links, qualifiers, evidence, and extraction/validation separation.
2. **Event — approved for prototype only.** Store event instances with named roles, uncertain occurrence time, source-linked claims, and evidence-supported event relations. Revisit after prototype before updating the main architecture.
3. **Preference — approved as core for the prototype.** Store a stated or clearly attributed preference as a source-backed claim with the preference holder, target/aspect, preferred value or constraint, applicable context, source wording, and valid time when known. Do not convert an assistant suggestion or an inferred taste into a user-stated preference. If strength or persistence is unclear, preserve it as a one-time preference statement rather than a permanent profile rule.
4. **GoalOrPlan — approved as core for the prototype.** Store goal/plan content as a typed intention with an owner, target/action, status (proposed, intended, scheduled, in progress, completed, cancelled, or unknown), time/deadline when supported, and evidence. A plan is not a completed event. When it is later completed, preserve the plan and link the actual event/claim through the accepted history/version mechanisms; do not overwrite the plan as if it had always happened.

Preference and GoalOrPlan can reuse the approved frame, provenance, time, validation, and lifecycle wrapper. The proposal does not require a large independent ontology for either; it asks for only enough type-specific fields to prevent the main errors: treating a preference as an objective fact, or treating a plan as a completed event.

### Preserve now, but defer a dedicated semantic schema

- **ArtifactOrDocument:** preserve file, URL, media type, scope, provenance, and parser output as source-linked records. A separate rich artifact ontology is unnecessary for this prototype unless an approved scenario requires artifact relationships beyond metadata and source locations.
- **Procedure:** keep original steps/order as source material or GenericRecord; defer a dedicated procedure schema. Do not flatten a multi-step procedure into unrelated facts if step order affects meaning.
- **ObservationOrExperience:** preserve direct source events/claims. Defer generated, consolidated experience memories to the accepted test-gated experience-summary work; never label a derived lesson as a direct observation.
- **Summary:** defer background-generated summaries and recurring-question summaries to their already accepted, test-gated experiments. If tested, every summary must link to the source records/version set it summarizes and be invalidated when those sources change.
- **Other/new types:** preserve the source and a candidate typed interpretation; add a dedicated schema only after evidence, review, and a test case justify it.

This is a scope recommendation, not a deletion of any architecture feature. Test-gated components remain in the architecture and are evaluated separately before activation.

## 3. Why this scope fits the approved prototype

The approved synthetic corpus and queries already test:

- current and historical project facts;
- plans versus completed changes;
- temporal changes and backdated corrections;
- an explicit user filing preference;
- attributed/uncertain and unapproved claims;
- query-time inference and abstention;
- unsupported and corrupt inputs that must be preserved without fabricated facts.

Those requirements make Claim, Event, Preference, and GoalOrPlan meaningful prototype types. The corpus does not currently require a full Procedure ontology or autonomous consolidation of experiential summaries. Those can remain represented by source preservation and approved test-gated components until tests demonstrate a reason to add their complexity.

LongMemEval explicitly evaluates extraction, multi-session reasoning, temporal reasoning, knowledge updates, and abstention, and includes preference questions. This supports including preference and plan/currentness cases in the core prototype evaluation; it does not prescribe our internal schema. [LongMemEval paper](https://arxiv.org/abs/2410.10813) · [official repository](https://github.com/xiaowu0162/LongMemEval)

## 4. Foreseeable risks and safeguards for the proposed scope

| Risk | Safeguard | Test/fallback |
|---|---|---|
| A preference is inferred from one request or assistant-generated text | Store holder, discourse act, evidence, and whether it was explicit vs derived; avoid permanent generalization without evidence | Contrast “I prefer X” with “use X this time” and assistant suggestions; keep one-time/ambiguous case as a source-linked candidate |
| A preference changes over time | Keep time and source/version; apply `UPDATES` only when a later statement changes the same preference; retain prior preference | Ask current and historical preference questions after a change; if unclear whether it changed, report both with dates or abstain |
| A plan is confused with an event | GoalOrPlan has its own status; Event/Claim records evidence completion; do not promote intent to actual occurrence | Minimal pairs for planned, scheduled, started, completed, cancelled, and hypothetical actions |
| Goal, plan, task, and proposal are conflated | Preserve discourse act and status; use typed roles for owner, target, deadline, and status | Compare “we should”, “I plan”, “we scheduled”, “I started”, “I finished” |
| A derived summary or experience is mistaken for a direct statement | Keep `interpretation_kind`, source links, and derivation method; defer consolidation behind its approved evaluation gate | Compare direct source claims to derived-summary retrieval; remove/change a source and verify staleness/rebuild |
| A specialized type is forced onto unsupported meaning | Generic/candidate fallback; schema version and validation state; no unsupported graph edge | Novel/ambiguous input yields preserved source and visible unsupported status |
| Narrow semantic scope is mistaken for narrow input acceptance | Keep parser routing and source preservation independent from semantic schema list | Feed each approved input family with both interpretable and unsupported content; verify source retention even when typed extraction fails |

The residual risks are preference generalization, implicit intention, ambiguous status transitions, and new record types. The plan cannot eliminate them; it makes them visible and testable.

## 5. Evaluation implications

Keep parser correctness separate from semantic record and retrieval correctness. For the prototype, report at least:

- typed-record classification and role/field accuracy for Claim, Event, Preference, and GoalOrPlan;
- plan-versus-event and direct-versus-derived error rates;
- preference attribution, persistence, and update accuracy;
- time, status, and evidence-link accuracy;
- fallback correctness for unsupported inputs;
- graph projection and retrieval/answer grounding by record type;
- token, latency, and maintenance cost by record type.

Use the existing corpus as a pilot fixture only. Its labels need adjudication and its size cannot support broad statistical or publication-level claims. Add balanced challenge examples for preferences, goals/plans, changing preferences, implicit intentions, and procedure/summary fallback before evaluating those behaviors.

## 6. Decision recorded

**Approved by the user on 2026-11-27 for the current prototype scope:** semantically support Fact/Claim, Event, Preference, and GoalOrPlan; preserve all inputs using the approved SourceItem/GenericRecord layers; and defer dedicated Procedure, ObservationOrExperience, ArtifactOrDocument, and Summary schemas while keeping the already accepted summary/experience components test-gated. Event remains subject to the required post-prototype main-architecture review.


