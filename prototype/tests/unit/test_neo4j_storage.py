"""M4 tests for Neo4j property mappings and safe relationship routing."""

from datetime import UTC, datetime

import pytest

from memory_service.core.contracts import (
    EvidenceRef,
    GraphDirectoryEntry,
    InterpretationKind,
    LifecycleState,
    MemoryRecord,
    ProcessingRun,
    ProcessingState,
    Provenance,
    SourceItem,
    ValidationState,
    ValidTime,
)
from memory_service.core.neo4j_storage import (
    RegistryChangeRecord,
    RegistryKind,
    canonical_json,
    directory_entry_from_properties,
    directory_entry_properties,
    memory_record_from_properties,
    memory_record_properties,
    new_application_id,
    processing_run_from_properties,
    processing_run_properties,
    registry_change_properties,
    registry_snapshot_properties,
    semantic_relationship_type,
    source_item_from_properties,
    source_item_properties,
)
from memory_service.core.record_schemas import (
    CURRENT_RECORD_SCHEMA_VERSION,
)
from memory_service.core.relation_registry import (
    DEFAULT_EVENT_KIND_REGISTRY,
    DEFAULT_RELATION_REGISTRY,
)

NOW = datetime(2026, 12, 3, 0, 0, tzinfo=UTC)


def _payloads() -> list[tuple[str, dict[str, object]]]:
    entity = {"kind": "entity_mention", "text": "Raihan"}
    literal = {"kind": "literal", "value": "concise"}
    return [
        (
            "fact_claim",
            {
                "proposition": {
                    "kind": "binary_relation",
                    "predicate_text": "WORKS_ON",
                    "arguments": [
                        {"role": "subject", "value": entity},
                        {"role": "object", "value": {"kind": "entity_mention", "text": "Atlas"}},
                    ],
                },
                "factuality_assessments": [
                    {
                        "holder_ref": {"kind": "entity_mention", "text": "Raihan"},
                        "factuality_degree": "certain",
                        "polarity": "positive",
                    }
                ],
                "world_mode": "actual_world",
            },
        ),
        (
            "event",
            {
                "event_kind": "MEETING",
                "participants": [{"role": "attendee", "value": entity}],
                "occurrence_time": {"start": None, "end": None, "precision": "unknown"},
            },
        ),
        (
            "preference",
            {
                "holder_ref": {"kind": "entity_mention", "text": "Raihan"},
                "target": {"role": "format", "value": literal},
                "preferred_value": literal,
                "source_wording": "Keep it concise.",
                "persistence": "contextual",
            },
        ),
        (
            "goal_or_plan",
            {
                "owner_ref": {"kind": "entity_mention", "text": "Raihan"},
                "action": "review",
                "target": entity,
                "status": "intended",
            },
        ),
        (
            "generic",
            {
                "reason": "unsupported_type",
                "candidate_type": "unknown_bundle",
                "interpreted_content": {"raw": [1, 2]},
                "processing_notes": ["preserved"],
            },
        ),
    ]


@pytest.mark.parametrize(("record_type", "payload"), _payloads())
def test_memory_record_storage_round_trip_preserves_schema_evidence_and_time(
    record_type: str, payload: dict[str, object]
):
    record = MemoryRecord(
        memory_id=f"mem-{record_type}",
        record_type=record_type,
        schema_version=CURRENT_RECORD_SCHEMA_VERSION,
        payload=payload,
        source_refs=(EvidenceRef(source_id="src-1"),),
        interpretation_kind=InterpretationKind.DIRECT,
        recorded_at=NOW,
        valid_time=ValidTime(precision="unknown"),
        validation_state=ValidationState.CANDIDATE,
        lifecycle_state=LifecycleState.ACTIVE,
        scope_id="scope-1",
    )
    properties = memory_record_properties(record, graph_id="graph-1")

    assert properties["schema_id"] == record_type
    assert properties["graph_id"] == "graph-1"
    assert isinstance(properties["payload_json"], str)
    assert not any(value is None for value in properties.values())
    assert memory_record_from_properties(properties) == record


def test_source_item_round_trip_supports_inline_and_external_payloads():
    inline = SourceItem(
        source_id="src-inline",
        scope_id="scope-1",
        payload={"text": "original", "nested": [1, 2]},
        declared_media_type="text/plain",
        recorded_at=NOW,
        provenance=Provenance(kind="conversation"),
    )
    external = SourceItem(
        source_id="src-external",
        scope_id="scope-1",
        payload_ref="blob://opaque/source-ref",
        declared_media_type="application/pdf",
        recorded_at=NOW,
        provenance=Provenance(kind="upload"),
    )

    assert source_item_from_properties(source_item_properties(inline)) == inline
    assert source_item_from_properties(source_item_properties(external)) == external


def test_processing_run_round_trip_preserves_attempt_status_and_outputs():
    run = ProcessingRun(
        run_id="run-1",
        source_id="src-1",
        tool_name="parser",
        tool_version="2",
        configuration_version="config-1",
        started_at=NOW,
        finished_at=NOW,
        status=ProcessingState.PARTIAL,
        warnings=("one block unsupported",),
        output_ids=("mem-1",),
    )
    assert processing_run_from_properties(processing_run_properties(run)) == run


def test_directory_entry_round_trip_preserves_routing_and_generation():
    entry = GraphDirectoryEntry(
        graph_id="graph-1",
        scope_id="scope-1",
        topic_label="Project Atlas",
        summary="Project context",
        key_entities=({"canonical_name": "Raihan", "aliases": ["Rai"]},),
        relation_labels=("WORKS_ON",),
        topic_labels=("software",),
        time_coverage=ValidTime(precision="unknown"),
        lifecycle_state=LifecycleState.ACTIVE,
        generation=7,
        updated_at=NOW,
    )
    assert directory_entry_from_properties(directory_entry_properties(entry)) == entry


def test_registry_snapshots_have_separate_namespaces_and_versions():
    relation = registry_snapshot_properties(DEFAULT_RELATION_REGISTRY, kind=RegistryKind.RELATION)
    event = registry_snapshot_properties(DEFAULT_EVENT_KIND_REGISTRY, kind=RegistryKind.EVENT_KIND)

    assert relation["registry_snapshot_id"] == "relation:1.0.0"
    assert event["registry_snapshot_id"] == "event_kind:1.0.0"
    assert relation["registry_kind"] != event["registry_kind"]


def test_registry_change_record_preserves_review_evidence_and_requires_aware_time():
    change = RegistryChangeRecord(
        change_id="change-1",
        registry_kind=RegistryKind.RELATION,
        action="propose",
        prior_version="1.0.0",
        new_version="1.1.0",
        proposer_id="principal-1",
        approver_id="reviewer-2",
        evidence_refs=("source-1", "review-3"),
        validator_versions={"schema": "1.0.0", "policy": "2"},
        occurred_at=NOW,
    )
    properties = registry_change_properties(change)

    assert properties["registry_change_id"] == "change-1"
    assert properties["registry_kind"] == "relation"
    assert properties["prior_version"] == "1.0.0"
    assert properties["new_version"] == "1.1.0"
    assert properties["approver_id"] == "reviewer-2"
    assert properties["evidence_refs"] == ["source-1", "review-3"]
    assert properties["validator_versions_json"] == '{"policy":"2","schema":"1.0.0"}'

    with pytest.raises(ValueError, match="timezone"):
        registry_change_properties(
            change.model_copy(update={"occurred_at": NOW.replace(tzinfo=None)})
        )


def test_model_text_never_becomes_a_relationship_type_without_registry_approval():
    assert semantic_relationship_type("works on", DEFAULT_RELATION_REGISTRY) == "WORKS_ON"
    assert semantic_relationship_type("RELATED_TO", DEFAULT_RELATION_REGISTRY) is None
    assert (
        semantic_relationship_type(
            "FRIEND_OF` MATCH (n) DETACH DELETE n //", DEFAULT_RELATION_REGISTRY
        )
        is None
    )


def test_generated_ids_are_external_prefixed_and_not_neo4j_element_ids():
    first = new_application_id("memory record")
    second = new_application_id("memory record")
    assert first.startswith("memory-record_")
    assert first != second
    with pytest.raises(ValueError, match="ID kind"):
        new_application_id("bad label:`")


def test_canonical_json_is_order_stable_and_rejects_non_finite_values():
    assert canonical_json({"b": 2, "a": 1}) == canonical_json({"a": 1, "b": 2})
    with pytest.raises(ValueError):
        canonical_json({"bad": float("nan")})
