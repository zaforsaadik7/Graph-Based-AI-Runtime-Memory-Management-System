# M3 — Versioned Record Schemas and Predicate Registries

**Status:** Complete.
**Governing plan:** [`../../../48_prototype_implementation_plan.md`](../../../48_prototype_implementation_plan.md)
**Approved design sources:** [`../../../06_main_architecture.md`](../../../06_main_architecture.md), [`../../../09_heterogeneous_memory_record_design.md`](../../../09_heterogeneous_memory_record_design.md), [`../../../14_fact_claim_mitigation_review.md`](../../../14_fact_claim_mitigation_review.md), [`../../../15_event_memory_record_proposal.md`](../../../15_event_memory_record_proposal.md), [`../../../17_prototype_record_family_scope.md`](../../../17_prototype_record_family_scope.md), [`../../../18_record_family_scope_mitigation_review.md`](../../../18_record_family_scope_mitigation_review.md), and [`../../../22_extraction_schema_interface_proposal.md`](../../../22_extraction_schema_interface_proposal.md).

## Goal and boundary

M3 turns the approved prototype record designs into strict, versioned Python payload contracts and immutable relation/event-kind registry snapshots. It does not parse raw files, call an LLM, prove source support, resolve entity identity, persist registries to Neo4j, or enable automatic registry promotion.

The four typed memory families remain Fact/Claim, Event, Preference, and GoalOrPlan. GenericRecord remains the fallback for content that cannot safely receive one of those interpretations. The source item remains the original evidence; a typed payload is only an interpretation of it.

## Implemented behavior

- `record_schemas.py` defines the five payload families under record schema version `1.0.0`.
- `parse_record_payload` chooses a validator from the explicit record-type and schema-version pair. It never guesses a version. A registry extension returns a new mapping and retains older readers.
- `parse_memory_record` validates a typed payload inside the M2 common wrapper without changing its evidence, scope, or source data.
- `relation_registry.py` defines an immutable versioned registry. Its three initial semantic predicates are `WORKS_ON`, `USES`, and `FRIEND_OF`, taken from the approved architecture examples. This is a small starter vocabulary, not a complete ontology.
- The same module defines a separately versioned event-kind registry seeded only with the four examples named in the approved Event proposal: `MONEY_TRANSFER`, `MEETING`, `MIGRATION`, and `DECISION`. These entries are a starter vocabulary, not an exhaustive event ontology.
- Relation entries carry a canonical name, definition, direction roles, permitted endpoint families, exact aliases, temporal behavior, qualifier allowances, positive and near-miss examples, lifecycle status, and a design-reference field.
- Exact approved aliases resolve to their canonical predicate. Unknown relations and stale extraction versions remain pending; invalid endpoint families are rejected; deprecated relations cannot authorize new projections. Registry snapshots reject duplicate IDs and ambiguous aliases.
- Event candidates are checked against the event-kind registry version independently of the relation registry. Missing/stale versions and unknown or deprecated kinds cannot authorize a new event projection; the candidate payload and source evidence remain available for review.
- `typed_validation.py` checks a Fact/Claim payload against the registry. Only a resolved canonical predicate is marked eligible for later projection. Pending/rejected candidates remain typed candidates and do not receive permission to create an edge.
- `UPDATES` and `EXTENDS` are represented separately as memory-history links. Query-time `DERIVES` is a separate kind. They are not mixed into the semantic predicate registry.

## Test inputs and expected results

The M3 tests use small, fictional normalized candidates. They do **not** feed raw PDFs, audio, images, or repositories through a parser. Those raw-input paths are tested in M6/M7. M3 checks the result after parsing/extraction, not whether parsing or extraction was accurate.

The 70 M3 test cases cover:

1. **Five valid baseline payloads:** one for each supported type. Each must parse into its corresponding typed model.
2. **Fact/Claim distinctions:** a negative claim; separate factuality assessments for two holders; a nested reported claim; conditional and counterfactual meaning; a question that is not an assertion; extra-detail versus truth-scope qualifiers; a typed approximate amount; and unknown factuality. The fields must remain separate after parsing.
3. **Event cases:** named roles for multiple participants, uncertain time, source-linked claims, and temporal ordering. `BEFORE` must remain `BEFORE`; it does not create `CAUSES`.
4. **Preference cases:** one-time, contextual, and unknown persistence, with the original wording retained. These shape tests do not decide whether a model correctly identified the speaker; that needs extraction/admission tests later.
5. **Goal/plan cases:** distinct plan statuses, unknown time, and a completion link. A plan marked completed without a separate completion event/claim reference is rejected.
6. **GenericRecord cases:** ambiguous meaning, partial processing, source-only fallback, and extensible JSON content. No semantic predicate is created for a generic record.
7. **Relation and event-kind cases:** exact alias resolution, unknown predicate/event types remaining pending, source and target endpoint checks, duplicate alias rejection, deprecated entries, independently stale registry versions, and registry/schema version separation.
8. **Version and wrapper cases:** old readers remain available when a new schema version is added; duplicate versions cannot be replaced in place; valid payloads survive an M2 wrapper/JSON round trip; a new type requires explicit schema registration.
9. **Eleven provenance shapes:** conversation span, JSON path, spreadsheet cell, PDF page region, image region, audio time range, video frame range, code line, tool result, archive member, and whole-source fallback. The locator and source reference must remain intact. These cases do not prove the corresponding parser works.

All M3 test data is local and deterministic. No model provider, network, or Neo4j instance is involved. A schema-valid result means “the fields fit the contract”; it does not mean “the claim is true” or “the source supports it.”

## Verification

Commands run from `prototype/`:

```powershell
uv sync --locked --all-groups
uv run pytest
uv run ruff check src tests scripts
uv run ruff format --check src tests scripts
uv lock --check
```

Results:

- Full suite: **103 passed** (33 existing M1/M2 tests plus 70 M3 tests).
- Ruff lint: passed.
- Ruff format check: passed; 20 files already formatted.
- Locked dependency sync: passed; no dependency changes were needed.
- Lockfile check: passed.

During development, an initial focused run found an import error in the new test file and a validation rule that rejected a correctly formed “rejected predicate” result. Both were fixed. The final focused M3 suite passed, then the full suite passed.

## Limits and later modules

- The starter registries contain only three predicates and four event kinds. Unknown labels stay pending until the separately approved evidence/regression promotion gate is calibrated. No thresholds or high-impact relation list were invented in M3.
- M3 validates against in-memory immutable snapshots only. M4 owns durable snapshot/audit-record layout; M7 proposes and validates but cannot promote; M15 owns serialized promotion/deprecation and compensating versions; M10 propagates committed change notifications; M17 accounts for and observes the lifecycle. No registry mutation path exists in M3.
- The schema cannot establish factual truth, correct speaker attribution, entity identity, source-locator existence, or source support. M7/M8/M9 and later persistence/retrieval modules own those checks.
- M3 does not claim semantic understanding of all input modalities. The approved 11-family mainstream input inventory is handled through source preservation and later parser/extractor modules; unsupported content remains source-only or GenericRecord when appropriate.
- Dedicated Procedure, Observation/Experience, Artifact/Document, and Summary schemas remain deferred or test-gated as approved. Action-taking agent task/observation/action/procedure memory remains a required post-prototype extension, not a capability claim for this prototype.
- No graph writes, source updates, entity merges, directory updates, or query-time inference are performed here.

## Files changed

- `prototype/src/memory_service/core/record_schemas.py`
- `prototype/src/memory_service/core/relation_registry.py` (relation and event-kind snapshots)
- `prototype/src/memory_service/core/typed_validation.py`
- `prototype/tests/unit/test_record_schemas.py`
- `17_prototype_record_family_scope.md` (status wording only: Preference and GoalOrPlan now say approved, matching the decision section)
- `README.md`, `48_prototype_implementation_plan.md`, and the M1 runtime report (current module status)
- This M3 completion report.

## Commit record

- `01d9f53` — implement versioned record payload schemas.
- `b646985` — add the immutable versioned relation registry.
- `39ef24d` — validate typed records against the registry.
- `c30b00f` — add M3 schema, version, relation, and provenance tests.
- `3fc5558` — correct the approved Preference and GoalOrPlan status wording.
- `623428e` — add the M3 completion report.
- `75975c3`, `3d1ffde`, `491fcd1`, and `1c7140b` — synchronize the plan, README, and prior module reports with M4 as next.

**Next module:** M4 — Neo4j layout, IDs, constraints, and migrations.
