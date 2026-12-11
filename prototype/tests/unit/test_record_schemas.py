"""M3 contract tests: semantic shape, version dispatch, and provenance retention."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from memory_service.core.contracts import (
    EvidenceRef,
    InterpretationKind,
    LifecycleState,
    Locator,
    MemoryRecord,
    ValidationState,
    ValidTime,
)
from memory_service.core.record_schemas import (
    CURRENT_RECORD_SCHEMA_VERSION,
    DEFAULT_SCHEMA_REGISTRY,
    ArgumentKind,
    ClaimLinkKind,
    DiscourseAct,
    EventPayload,
    EventRelationKind,
    FactClaimPayload,
    GenericReason,
    GenericRecordPayload,
    GoalOrPlanPayload,
    PlanStatus,
    PreferencePayload,
    PreferencePersistence,
    RecordType,
    SchemaError,
    WorldMode,
    extend_schema_registry,
    json_payload,
    parse_memory_record,
    parse_record_payload,
)
from memory_service.core.relation_registry import (
    DEFAULT_EVENT_KIND_REGISTRY,
    DEFAULT_RELATION_REGISTRY,
    EndpointFamily,
    EventKindDefinition,
    EventKindRegistrySnapshot,
    EventKindStatus,
    MemoryHistoryLinkKind,
    QueryDerivationLinkKind,
    RelationDefinition,
    RelationRegistrySnapshot,
    RelationStatus,
    ResolutionState,
    TemporalBehavior,
)
from memory_service.core.typed_validation import validate_memory_record_candidate

NOW = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)


def entity(text: str) -> dict[str, Any]:
    return {"kind": ArgumentKind.ENTITY_MENTION, "text": text}


def literal(value: Any, **extra: Any) -> dict[str, Any]:
    return {"kind": ArgumentKind.LITERAL, "value": value, **extra}


def fact_payload(**updates: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "proposition": {
            "kind": "binary_relation",
            "predicate_text": "WORKS_ON",
            "arguments": [
                {"role": "subject", "value": entity("Raihan")},
                {"role": "object", "value": entity("Project Atlas")},
            ],
        },
        "factuality_assessments": [
            {
                "holder_ref": {"kind": "entity_mention", "text": "Raihan"},
                "factuality_degree": "certain",
                "polarity": "positive",
                "evidence_locator": {
                    "kind": "text_span",
                    "coordinates": {"start": 0, "end": 30},
                },
            }
        ],
        "world_mode": "actual_world",
    }
    payload.update(updates)
    return payload


def event_payload(**updates: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "event_kind": "MONEY_TRANSFER",
        "participants": [
            {"role": "lender", "value": entity("Saadik")},
            {"role": "borrower", "value": entity("Raihan")},
            {"role": "amount", "value": literal(1000, value_type="money", unit="BDT")},
        ],
        "occurrence_time": {"start": None, "end": None, "precision": "unknown"},
    }
    payload.update(updates)
    return payload


def preference_payload(**updates: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "holder_ref": {"kind": "entity_mention", "text": "Raihan"},
        "target": {"role": "format", "value": entity("short explanations")},
        "preferred_value": literal("concise"),
        "source_wording": "Please keep explanations concise.",
        "persistence": "contextual",
    }
    payload.update(updates)
    return payload


def plan_payload(**updates: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "owner_ref": {"kind": "entity_mention", "text": "Raihan"},
        "action": "migrate",
        "target": entity("Project Atlas"),
        "status": "intended",
    }
    payload.update(updates)
    return payload


def generic_payload(**updates: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "reason": "unsupported_type",
        "candidate_type": "sensor_reading_bundle",
        "interpreted_content": {"temperature": 21.5, "unit": "C"},
        "processing_notes": ["source retained; semantic schema unavailable"],
    }
    payload.update(updates)
    return payload


def memory_record(
    record_type: str,
    payload: Any,
    *,
    locator: dict[str, Any] | None = None,
    schema_version: str = CURRENT_RECORD_SCHEMA_VERSION,
) -> MemoryRecord:
    return MemoryRecord(
        memory_id="mem-001",
        record_type=record_type,
        schema_version=schema_version,
        payload=payload,
        source_refs=(
            EvidenceRef(
                source_id="src-001",
                locator=Locator.model_validate(locator) if locator else None,
            ),
        ),
        interpretation_kind=InterpretationKind.DIRECT,
        recorded_at=NOW,
        valid_time=ValidTime(precision="unknown"),
        validation_state=ValidationState.CANDIDATE,
        lifecycle_state=LifecycleState.ACTIVE,
        scope_id="scope-001",
    )


@pytest.mark.parametrize(
    ("record_type", "payload_factory", "expected_type"),
    [
        (RecordType.FACT_CLAIM.value, fact_payload, FactClaimPayload),
        (RecordType.EVENT.value, event_payload, EventPayload),
        (RecordType.PREFERENCE.value, preference_payload, PreferencePayload),
        (RecordType.GOAL_OR_PLAN.value, plan_payload, GoalOrPlanPayload),
        (RecordType.GENERIC.value, generic_payload, GenericRecordPayload),
    ],
)
def test_each_core_record_family_parses(record_type, payload_factory, expected_type):
    parsed = parse_record_payload(record_type, CURRENT_RECORD_SCHEMA_VERSION, payload_factory())
    assert isinstance(parsed, expected_type)


@pytest.mark.parametrize(
    "changes",
    [
        {
            "proposition": {
                "kind": "binary_relation",
                "predicate_text": "OWNS",
                "arguments": [
                    {"role": "subject", "value": entity("Mina")},
                    {"role": "object", "value": entity("Laptop")},
                ],
            },
            "factuality_assessments": [
                {
                    "holder_ref": {"kind": "entity_mention", "text": "Mina"},
                    "factuality_degree": "certain",
                    "polarity": "negative",
                }
            ],
        },
        {
            "factuality_assessments": [
                {
                    "holder_ref": {"kind": "entity_mention", "text": "Narrator"},
                    "factuality_degree": "possible",
                    "polarity": "underspecified",
                },
                {
                    "holder_ref": {"kind": "entity_mention", "text": "Speaker"},
                    "factuality_degree": "certain",
                    "polarity": "positive",
                },
            ]
        },
        {
            "claim_links": [{"kind": ClaimLinkKind.REPORTS, "target_claim_id": "claim-child"}],
            "discourse_act": DiscourseAct.REPORT,
        },
        {"world_mode": WorldMode.CONDITIONAL},
        {"world_mode": WorldMode.COUNTERFACTUAL},
        {"discourse_act": DiscourseAct.QUESTION, "world_mode": WorldMode.UNKNOWN},
        {
            "proposition": {
                "kind": "binary_relation",
                "predicate_text": "USES",
                "arguments": [
                    {"role": "subject", "value": entity("Project Atlas")},
                    {
                        "role": "object",
                        "value": literal(
                            1000, value_type="money", unit="BDT", original_text="about 1,000 taka"
                        ),
                    },
                ],
                "qualifiers": [
                    {
                        "kind": "extra_detail",
                        "property": "amount",
                        "original_text": "about 1,000 taka",
                        "value": literal(1000, value_type="money", unit="BDT"),
                    },
                    {
                        "kind": "truth_scope",
                        "property": "context",
                        "original_text": "during the trial",
                        "value": literal("trial"),
                    },
                ],
            }
        },
        {
            "factuality_assessments": [
                {
                    "holder_ref": {"kind": "source", "source_id": "src-001"},
                    "factuality_degree": "unknown",
                    "polarity": "underspecified",
                }
            ],
            "world_mode": WorldMode.UNKNOWN,
        },
    ],
)
def test_fact_claim_preserves_approved_semantic_distinctions(changes):
    parsed = parse_record_payload(
        "fact_claim", CURRENT_RECORD_SCHEMA_VERSION, fact_payload(**changes)
    )
    assert isinstance(parsed, FactClaimPayload)


def test_binary_frame_requires_subject_and_object_roles():
    payload = fact_payload(
        proposition={
            "kind": "binary_relation",
            "predicate_text": "USES",
            "arguments": [
                {"role": "actor", "value": entity("Project Atlas")},
                {"role": "item", "value": entity("Python")},
            ],
        }
    )
    with pytest.raises(SchemaError, match="subject and object"):
        parse_record_payload("fact_claim", CURRENT_RECORD_SCHEMA_VERSION, payload)


def test_nary_frame_requires_three_named_roles():
    payload = fact_payload(
        proposition={
            "kind": "nary_relation",
            "predicate_text": "TRANSFER",
            "arguments": [
                {"role": "lender", "value": entity("Saadik")},
                {"role": "borrower", "value": entity("Raihan")},
                {"role": "amount", "value": literal(1000, value_type="money", unit="BDT")},
            ],
        }
    )
    parsed = parse_record_payload("fact_claim", CURRENT_RECORD_SCHEMA_VERSION, payload)
    assert len(parsed.proposition.arguments) == 3


@pytest.mark.parametrize(
    "changes",
    [
        {
            "participants": [
                {"role": "speaker", "value": entity("Raihan")},
                {"role": "listener", "value": entity("Mina")},
            ]
        },
        {
            "occurrence_time": {
                "start": "2026-12-03T09:00:00Z",
                "end": None,
                "precision": "approximate",
            }
        },
        {
            "event_relations": [
                {
                    "kind": EventRelationKind.BEFORE,
                    "target_event_id": "event-002",
                    "evidence_refs": ["src-001"],
                }
            ]
        },
        {"claim_refs": ["claim-001"], "event_relations": []},
    ],
)
def test_event_variants_keep_roles_time_and_supported_links(changes):
    parsed = parse_record_payload("event", CURRENT_RECORD_SCHEMA_VERSION, event_payload(**changes))
    assert isinstance(parsed, EventPayload)


def test_event_order_does_not_create_causal_relation():
    parsed = parse_record_payload(
        "event",
        CURRENT_RECORD_SCHEMA_VERSION,
        event_payload(
            event_relations=[
                {"kind": "before", "target_event_id": "event-002", "evidence_refs": ["src-001"]}
            ]
        ),
    )
    assert parsed.event_relations[0].kind == EventRelationKind.BEFORE
    assert all(relation.kind != EventRelationKind.CAUSES for relation in parsed.event_relations)


@pytest.mark.parametrize(
    "changes",
    [
        {"persistence": PreferencePersistence.ONE_TIME},
        {"persistence": PreferencePersistence.CONTEXTUAL, "context": "when discussing research"},
        {
            "persistence": PreferencePersistence.UNKNOWN,
            "source_wording": "An assistant suggested concise answers.",
        },
    ],
)
def test_preference_schema_retains_context_persistence_and_source_wording(changes):
    parsed = parse_record_payload(
        "preference", CURRENT_RECORD_SCHEMA_VERSION, preference_payload(**changes)
    )
    assert isinstance(parsed, PreferencePayload)


@pytest.mark.parametrize(
    "status",
    [
        PlanStatus.PROPOSED,
        PlanStatus.SCHEDULED,
        PlanStatus.IN_PROGRESS,
        PlanStatus.CANCELLED,
        PlanStatus.UNKNOWN,
    ],
)
def test_goal_plan_status_values_remain_distinct(status):
    parsed = parse_record_payload(
        "goal_or_plan", CURRENT_RECORD_SCHEMA_VERSION, plan_payload(status=status)
    )
    assert parsed.status == status


def test_plan_can_have_unknown_time_without_guessing_a_deadline():
    parsed = parse_record_payload(
        "goal_or_plan",
        CURRENT_RECORD_SCHEMA_VERSION,
        plan_payload(timeframe={"start": None, "end": None, "precision": "unknown"}),
    )
    assert parsed.timeframe is not None and parsed.timeframe.precision.value == "unknown"


def test_completed_plan_requires_a_separate_completion_record_link():
    with pytest.raises(SchemaError, match="linked completion"):
        parse_record_payload(
            "goal_or_plan", CURRENT_RECORD_SCHEMA_VERSION, plan_payload(status="completed")
        )
    parsed = parse_record_payload(
        "goal_or_plan",
        CURRENT_RECORD_SCHEMA_VERSION,
        plan_payload(status="completed", completion_record_id="event-003"),
    )
    assert parsed.completion_record_id == "event-003"


@pytest.mark.parametrize(
    "changes",
    [
        {"reason": GenericReason.AMBIGUOUS_SEMANTICS},
        {
            "reason": GenericReason.PARTIAL_PROCESSING,
            "processing_notes": ["OCR returned partial text"],
        },
        {"reason": GenericReason.SOURCE_ONLY, "interpreted_content": None},
    ],
)
def test_generic_fallback_preserves_uninterpreted_or_partial_content(changes):
    parsed = parse_record_payload(
        "generic", CURRENT_RECORD_SCHEMA_VERSION, generic_payload(**changes)
    )
    assert isinstance(parsed, GenericRecordPayload)


def test_generic_fallback_does_not_create_semantic_relations():
    parsed = parse_record_payload("generic", CURRENT_RECORD_SCHEMA_VERSION, generic_payload())
    assert not hasattr(parsed, "predicate")


def test_unknown_record_type_and_unregistered_schema_version_fail_closed():
    with pytest.raises(SchemaError, match="unsupported record type"):
        parse_record_payload("procedure", CURRENT_RECORD_SCHEMA_VERSION, {})
    with pytest.raises(SchemaError, match="unsupported 'fact_claim' schema version"):
        parse_record_payload("fact_claim", "99.0.0", fact_payload())


def test_unknown_payload_fields_are_rejected():
    with pytest.raises(SchemaError, match="Extra inputs are not permitted"):
        parse_record_payload(
            "fact_claim", CURRENT_RECORD_SCHEMA_VERSION, fact_payload(unreviewed_truth=True)
        )


def test_exact_approved_alias_resolves_to_canonical_relation():
    result = DEFAULT_RELATION_REGISTRY.resolve(
        "works on", source_family=EndpointFamily.ENTITY, target_family=EndpointFamily.ENTITY
    )
    assert result.state == ResolutionState.RESOLVED
    assert result.predicate_id == "rel:works_on"
    assert result.canonical_name == "WORKS_ON"


def test_unknown_relation_stays_pending_without_changing_registry():
    before = DEFAULT_RELATION_REGISTRY.model_dump(mode="json")
    result = DEFAULT_RELATION_REGISTRY.resolve("MANAGES_BUDGET")
    assert result.state == ResolutionState.PENDING
    assert result.predicate_id is None
    assert DEFAULT_RELATION_REGISTRY.model_dump(mode="json") == before


def test_wrong_endpoint_family_is_rejected():
    result = DEFAULT_RELATION_REGISTRY.resolve(
        "USES", source_family=EndpointFamily.LITERAL, target_family=EndpointFamily.ENTITY
    )
    assert result.state == ResolutionState.REJECTED
    assert result.reason == "source_endpoint_family_not_allowed"


def test_deprecated_relation_is_readable_but_not_resolved_for_new_projection():
    current = DEFAULT_RELATION_REGISTRY.relations[0]
    deprecated = current.model_copy(update={"status": RelationStatus.DEPRECATED})
    snapshot = RelationRegistrySnapshot(registry_version="2.0.0", relations=(deprecated,))
    result = snapshot.resolve("WORKS_ON")
    assert result.state == ResolutionState.DEPRECATED
    assert result.predicate_id == current.predicate_id


def test_extraction_from_stale_registry_version_remains_pending():
    result = DEFAULT_RELATION_REGISTRY.resolve_extraction_candidate(
        "WORKS_ON",
        extraction_registry_version="0.9.0",
        source_family=EndpointFamily.ENTITY,
        target_family=EndpointFamily.ENTITY,
    )
    assert result.state == ResolutionState.PENDING
    assert result.reason == "stale_registry_version_requires_revalidation"


def test_history_and_query_derivation_links_are_separate_from_semantic_predicates():
    assert {item.value for item in MemoryHistoryLinkKind} == {"UPDATES", "EXTENDS"}
    assert [item.value for item in QueryDerivationLinkKind] == ["DERIVES"]


def test_alias_collision_rejects_registry_snapshot():
    first = DEFAULT_RELATION_REGISTRY.relations[0]
    second = DEFAULT_RELATION_REGISTRY.relations[1].model_copy(update={"aliases": ("works on",)})
    with pytest.raises(ValidationError, match="maps to multiple predicates"):
        RelationRegistrySnapshot(registry_version="2.0.0", relations=(first, second))


def test_relation_definition_requires_direction_endpoints_and_examples():
    with pytest.raises(ValidationError):
        RelationDefinition(
            predicate_id="rel:bad",
            canonical_name="BAD_RELATION",
            definition="A test relation.",
            source_role="source",
            target_role="target",
            allowed_source_families=(),
            allowed_target_families=(EndpointFamily.ENTITY,),
            temporal_behavior=TemporalBehavior.UNSPECIFIED,
            positive_examples=(),
            counterexamples=("near miss",),
            decision_reference="test-only",
        )


def test_registry_schema_and_database_migration_versions_are_separate():
    assert DEFAULT_RELATION_REGISTRY.registry_version == "1.0.0"
    assert ("fact_claim", CURRENT_RECORD_SCHEMA_VERSION) in DEFAULT_SCHEMA_REGISTRY
    assert not hasattr(DEFAULT_RELATION_REGISTRY, "database_migration_version")


def test_schema_registry_extension_preserves_prior_reader():
    from memory_service.core.contracts import ContractModel, NonEmpty

    class HistoricalFactPayload(ContractModel):
        statement: NonEmpty

    extended = extend_schema_registry(
        DEFAULT_SCHEMA_REGISTRY, "fact_claim", "0.9.0", HistoricalFactPayload
    )
    old = parse_record_payload(
        "fact_claim", "0.9.0", {"statement": "Raihan works on Atlas."}, schema_registry=extended
    )
    current = parse_record_payload(
        "fact_claim", CURRENT_RECORD_SCHEMA_VERSION, fact_payload(), schema_registry=extended
    )
    assert old.statement == "Raihan works on Atlas."
    assert isinstance(current, FactClaimPayload)
    assert ("fact_claim", "0.9.0") not in DEFAULT_SCHEMA_REGISTRY


def test_new_record_family_requires_explicit_schema_registration():
    from memory_service.core.contracts import ContractModel, NonEmpty

    class ProcedureCandidate(ContractModel):
        steps: tuple[NonEmpty, ...]

    with pytest.raises(SchemaError, match="unsupported record type 'procedure'"):
        parse_record_payload("procedure", "1.0.0", {"steps": ["check state"]})
    extended = extend_schema_registry(
        DEFAULT_SCHEMA_REGISTRY, "procedure", "1.0.0", ProcedureCandidate
    )
    parsed = parse_record_payload(
        "procedure", "1.0.0", {"steps": ["check state"]}, schema_registry=extended
    )
    assert parsed.steps == ("check state",)


def test_duplicate_schema_version_cannot_be_replaced_in_place():
    with pytest.raises(ValueError, match="already exists"):
        extend_schema_registry(
            DEFAULT_SCHEMA_REGISTRY, "fact_claim", CURRENT_RECORD_SCHEMA_VERSION, FactClaimPayload
        )


def test_payload_round_trip_through_m2_memory_record_is_stable():
    record = memory_record("fact_claim", fact_payload())
    parsed = parse_memory_record(record)
    encoded = json_payload(parsed)
    reparsed = parse_record_payload("fact_claim", record.schema_version, encoded)
    assert reparsed == parsed
    assert record.source_refs[0].source_id == "src-001"
    assert record.scope_id == "scope-001"


def test_known_predicate_passes_schema_and_registry_before_projection():
    result = validate_memory_record_candidate(
        memory_record("fact_claim", fact_payload()),
        extraction_registry_version=DEFAULT_RELATION_REGISTRY.registry_version,
    )
    assert result.approved_predicate_for_projection
    assert result.predicate_resolution is not None
    assert result.predicate_resolution.canonical_name == "WORKS_ON"


def test_duplicate_relation_role_stays_readable_but_cannot_project():
    payload = fact_payload()
    payload["proposition"]["arguments"].append({"role": "subject", "value": entity("Maya")})
    record = memory_record("fact_claim", payload)
    assert len(parse_memory_record(record).proposition.arguments) == 3
    result = validate_memory_record_candidate(
        record,
        extraction_registry_version=DEFAULT_RELATION_REGISTRY.registry_version,
    )
    assert result.predicate_resolution.reason == "ambiguous_duplicate_relation_role"
    assert not result.approved_predicate_for_projection


def test_unknown_predicate_keeps_typed_candidate_pending_without_edge_permission():
    payload = fact_payload(
        proposition={
            "kind": "binary_relation",
            "predicate_text": "RELATED_TO",
            "arguments": [
                {"role": "subject", "value": entity("Raihan")},
                {"role": "object", "value": entity("Project Atlas")},
            ],
        }
    )
    result = validate_memory_record_candidate(
        memory_record("fact_claim", payload),
        extraction_registry_version=DEFAULT_RELATION_REGISTRY.registry_version,
    )
    assert isinstance(result.payload, FactClaimPayload)
    assert result.predicate_resolution is not None
    assert result.predicate_resolution.state == ResolutionState.PENDING
    assert not result.approved_predicate_for_projection


@pytest.mark.parametrize(
    ("subject_value", "object_value", "expected_reason"),
    [
        (literal("not an entity"), entity("Project Atlas"), "source_endpoint_family_not_allowed"),
        (entity("Project Atlas"), literal("not an entity"), "target_endpoint_family_not_allowed"),
    ],
)
def test_registry_rejects_wrong_endpoint_even_when_predicate_is_known(
    subject_value, object_value, expected_reason
):
    payload = fact_payload(
        proposition={
            "kind": "binary_relation",
            "predicate_text": "WORKS_ON",
            "arguments": [
                {"role": "subject", "value": subject_value},
                {"role": "object", "value": object_value},
            ],
        }
    )
    result = validate_memory_record_candidate(
        memory_record("fact_claim", payload),
        extraction_registry_version=DEFAULT_RELATION_REGISTRY.registry_version,
    )
    assert result.predicate_resolution is not None
    assert result.predicate_resolution.state == ResolutionState.REJECTED
    assert result.predicate_resolution.reason == expected_reason
    assert not result.approved_predicate_for_projection


def test_event_uses_event_semantics_not_entity_predicate_registry():
    result = validate_memory_record_candidate(
        memory_record("event", event_payload()),
        extraction_registry_version=DEFAULT_RELATION_REGISTRY.registry_version,
        extraction_event_kind_registry_version=DEFAULT_EVENT_KIND_REGISTRY.registry_version,
    )
    assert isinstance(result.payload, EventPayload)
    assert result.predicate_resolution is None
    assert not result.approved_predicate_for_projection
    assert result.event_kind_resolution is not None
    assert result.event_kind_resolution.canonical_name == "MONEY_TRANSFER"
    assert result.approved_event_kind_for_projection


def test_unknown_event_kind_stays_pending_without_projection_permission():
    result = validate_memory_record_candidate(
        memory_record("event", event_payload(event_kind="MOON_TRANSFER")),
        extraction_registry_version=DEFAULT_RELATION_REGISTRY.registry_version,
        extraction_event_kind_registry_version=DEFAULT_EVENT_KIND_REGISTRY.registry_version,
    )
    assert isinstance(result.payload, EventPayload)
    assert result.event_kind_resolution is not None
    assert result.event_kind_resolution.state == ResolutionState.PENDING
    assert not result.approved_event_kind_for_projection


def test_event_kind_from_stale_registry_stays_pending():
    result = validate_memory_record_candidate(
        memory_record("event", event_payload()),
        extraction_registry_version=DEFAULT_RELATION_REGISTRY.registry_version,
        extraction_event_kind_registry_version="0.9.0",
    )
    assert result.event_kind_resolution is not None
    assert result.event_kind_resolution.state == ResolutionState.PENDING
    assert result.event_kind_resolution.reason == "stale_event_kind_registry_requires_revalidation"
    assert not result.approved_event_kind_for_projection


def test_event_without_registry_version_stays_pending():
    result = validate_memory_record_candidate(
        memory_record("event", event_payload()),
        extraction_registry_version=DEFAULT_RELATION_REGISTRY.registry_version,
    )
    assert result.event_kind_resolution is not None
    assert result.event_kind_resolution.state == ResolutionState.PENDING
    assert (
        result.event_kind_resolution.reason
        == "missing_event_kind_registry_version_requires_revalidation"
    )
    assert not result.approved_event_kind_for_projection


def test_event_kind_registry_rejects_ambiguous_aliases():
    first = EventKindDefinition(
        event_kind_id="event:first",
        canonical_name="FIRST_EVENT",
        definition="First event.",
        aliases=("shared alias",),
        decision_reference="test",
    )
    second = EventKindDefinition(
        event_kind_id="event:second",
        canonical_name="SECOND_EVENT",
        definition="Second event.",
        aliases=("shared alias",),
        decision_reference="test",
    )
    with pytest.raises(ValidationError, match="maps to multiple entries"):
        EventKindRegistrySnapshot(
            registry_version="test.1",
            event_kinds=(first, second),
        )


def test_deprecated_event_kind_cannot_authorize_new_projection():
    registry = EventKindRegistrySnapshot(
        registry_version="2.0.0",
        event_kinds=(
            EventKindDefinition(
                event_kind_id="event:old_transfer",
                canonical_name="OLD_TRANSFER",
                definition="Deprecated transfer type.",
                status=EventKindStatus.DEPRECATED,
                decision_reference="test",
            ),
        ),
    )
    result = validate_memory_record_candidate(
        memory_record("event", event_payload(event_kind="OLD_TRANSFER")),
        extraction_registry_version=DEFAULT_RELATION_REGISTRY.registry_version,
        extraction_event_kind_registry_version=registry.registry_version,
        event_kind_registry=registry,
    )
    assert result.event_kind_resolution is not None
    assert result.event_kind_resolution.state == ResolutionState.DEPRECATED
    assert not result.approved_event_kind_for_projection


@pytest.mark.parametrize(
    ("locator_kind", "coordinates"),
    [
        ("conversation_span", {"turn_id": "t-1", "start": 0, "end": 10}),
        ("json_path", {"path": "$.user.name"}),
        ("spreadsheet_cell", {"sheet": "Summary", "row": 3, "column": "B"}),
        ("pdf_page_region", {"page": 4, "x": 0.1, "y": 0.2, "width": 0.3, "height": 0.1}),
        ("image_region", {"x": 10, "y": 20, "width": 40, "height": 30}),
        ("audio_time_range", {"start_ms": 1000, "end_ms": 2500, "speaker": "speaker-1"}),
        ("video_frame_range", {"start_ms": 5000, "frame": 150}),
        ("code_line_range", {"path": "src/app.py", "start_line": 4, "end_line": 8}),
        ("tool_result", {"tool_call_id": "call-1", "result_index": 0}),
        ("archive_member", {"member_path": "project/readme.md"}),
        ("whole_source", {"reason": "unknown format"}),
    ],
)
def test_memory_record_retains_modality_neutral_evidence_locations(locator_kind, coordinates):
    locator = {"kind": locator_kind, "coordinates": coordinates}
    record = memory_record("fact_claim", fact_payload(), locator=locator)
    result = validate_memory_record_candidate(
        record,
        extraction_registry_version=DEFAULT_RELATION_REGISTRY.registry_version,
    )
    assert isinstance(result.payload, FactClaimPayload)
    assert result.approved_predicate_for_projection
    assert record.source_refs[0].locator.kind == locator_kind
    assert record.source_refs[0].locator.coordinates == coordinates
