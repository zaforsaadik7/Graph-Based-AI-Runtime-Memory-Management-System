# M7 Step 2 — Offline extraction and candidate validation

**Status:** Step 2 is implemented within the approved offline scope. Step 3 uses this validator inside the implemented offline retry and recovery controller. [Approved extraction contract](../../../22_extraction_schema_interface_proposal.md#11-decisions-requested-for-this-item) · [Step 3 recovery](M7-offline-provider-recovery.md)

## What runs

1. The internal extraction service takes a saved intake ID and the caller's scope. It calls the existing evidence verifier, which authorizes the source through M5 and parses it through the isolated M6 service. The adapter receives only source units verified by Step 1. An unsupported input can return a GenericRecord source-only outcome without dispatch.
2. The scripted adapter returns a normalized finish state and prearranged response bytes. A complete response is subject to 256 KiB, 32 levels of JSON nesting, and 64 candidates by default. The adapter input defaults to a 1 MiB text cap in this slice. Limits are configurable. A timeout or refusal remains distinguishable from a complete response containing an empty list. Raw responses and quotes are excluded from diagnostic representations.
3. Local validation parses the five canonical M3 payloads, converts candidate byte ranges into original-source ranges, and checks verbatim quotes. The source and parser run are attached by the service. Schema version and the two registries are checked independently. The shared predicate validator works on an already parsed payload, and its stored-record entry point delegates to that same check.
4. The support validator uses a narrow set of complete, explicit statements. For those statements it checks the relation or event, named roles, values, modality, and time. A partial quote alone cannot bypass a qualifier or negation. Unsupported wording, derived interpretations, and unresolved links stay pending. Each candidate has its own outcome. Independent eligible candidates survive other candidate failures, and a partial source stays partial. The result is an internal handoff, with graph writing and admission owned by later modules.

## Test inputs and expected outcomes

- **Fact/Claim.** An explicit `USES` statement passes with the canonical relation ID and an exact citation. A quoted report, unrelated comparison, dropped negation, changed roles, or omitted limiting qualifier remains unresolved or rejected. A supported direct negative statement retains its polarity.
- **Event.** An explicit money transfer with a matching linked claim, participant roles, amount, and occurrence time is eligible under a test-only relation registry. The resolved event kind alone does not make it eligible under the default registry, which lacks the matching transfer claim predicate. Unknown kind, swapped participants, an invented timestamp, and an unsupported event-to-event citation block eligibility.
- **Preference.** A named, contextual preference retains the holder, format, and context. A one-time choice, suggestion, or changed holder or context remains pending.
- **GoalOrPlan.** An explicit intended plan stays a plan. Eligibility for the tested completion construction requires an explicit transfer, an explicit indication that the corresponding plan was completed, and a matching eligible outcome. Missing, wrong-type, unrelated, or cross-unit completion references stay blocked.
- **GenericRecord.** A reason-only GenericRecord retains the source as source-only. A model-proposed generic payload cannot conceal invented interpreted content, and a failed typed proposal keeps its own outcome.
- **Adapter and handoff.** Check each non-complete state, malformed JSON, duplicate keys, invalid Unicode, numeric overflow, configured limits, forged source/run data, splitting Bangla or emoji bytes, ambiguous candidate IDs, dependency cycles, and stale schemas or registries. Real Windows cases cover authorized intake, source-only handling, and a partial JSON Lines source with an escaped turn. The adapter sees only the neighboring verified unit in the partial case.

All expected outcomes passed. The combined run finished with **398 passed, zero failures, and zero skips**. It included 76 offline extraction tests, 71 M3 schema and registry tests, and 251 M5, M6, and Step 1 regression checks. The M6 plain-text, conversation, and JSON Lines tests included real Windows timeout and retry controls. Ruff and the Git whitespace check also passed.

## Audit and boundaries

Luna 6 found two gaps in the first pass. The transfer rule could treat completion of a plan as proof that money moved. Transfer eligibility now requires explicit transaction wording, and the plan-only example has a regression test. The shared M3 check could also silently overwrite duplicate relation roles when building its role lookup. Duplicate roles now block projection while old payloads remain readable. Luna's follow-up found no further actionable issue in the corrected paths.

The scripted adapter tests engineering behavior. [Step 3](M7-offline-provider-recovery.md) implements offline retry and budget controls, and [Step 4](M7-windows-offline-closeout.md) records the full Windows and live local Neo4j results. Live extraction accuracy and broader language and format coverage remain later work.
