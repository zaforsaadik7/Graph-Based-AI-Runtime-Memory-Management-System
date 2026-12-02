"""Tests for source-backed semantic graph projections and history direction."""

from datetime import UTC, datetime

import pytest

from memory_service.core.contracts import (
    EvidenceRef,
    GraphDirectoryEntry,
    InterpretationKind,
    LifecycleState,
    MemoryRecord,
    ProcessingState,
    Provenance,
    SourceItem,
    ValidationState,
    ValidTime,
)
from memory_service.core.neo4j_storage import (
    EntityMentionLink,
    EntityNode,
    EventRelationLink,
    EventRoleLink,
    HistoryLinkKind,
    MemoryGraphNode,
    MemoryHistoryLink,
    ProcessingOutputLink,
    ProcessingRun,
    RegistryKind,
    SemanticProjection,
    SourceGraphLink,
    directory_link_properties,
    entity_mention_link_properties,
    entity_node_from_properties,
    entity_node_properties,
    event_relation_link_properties,
    event_role_link_properties,
    evidence_link_from_record,
    evidence_link_properties,
    memory_graph_from_properties,
    memory_graph_properties,
    memory_history_link_properties,
    processing_output_link_properties,
    registry_snapshot_from_properties,
    registry_snapshot_properties,
    semantic_projection_properties,
    source_graph_link_properties,
    typed_value_from_properties,
    typed_value_node_from_literal,
    typed_value_properties,
)
from memory_service.core.record_schemas import CURRENT_RECORD_SCHEMA_VERSION, LiteralValue
from memory_service.core.relation_registry import (
    DEFAULT_EVENT_KIND_REGISTRY,
    DEFAULT_RELATION_REGISTRY,
    ResolutionState,
)

NOW = datetime(2026, 12, 3, tzinfo=UTC)


def _record(record_type: str, payload: dict[str, object], memory_id: str = "mem-1"):
    return MemoryRecord(
        memory_id=memory_id,
        record_type=record_type,
        schema_version=CURRENT_RECORD_SCHEMA_VERSION,
        payload=payload,
        source_refs=(EvidenceRef(source_id="src-1"),),
        interpretation_kind=InterpretationKind.DIRECT,
        recorded_at=NOW,
        valid_time=ValidTime(precision="exact", start=NOW),
        validation_state=ValidationState.VALIDATED,
        lifecycle_state=LifecycleState.ACTIVE,
        scope_id="scope-1",
    )


def _fact_record():
    return _record(
        "fact_claim",
        {
            "proposition": {
                "kind": "binary_relation",
                "predicate_text": "WORKS_ON",
                "arguments": [
                    {
                        "role": "subject",
                        "value": {"kind": "entity_reference", "entity_id": "entity-1"},
                    },
                    {
                        "role": "object",
                        "value": {"kind": "entity_reference", "entity_id": "entity-2"},
                    },
                ],
            },
            "factuality_assessments": [
                {
                    "holder_ref": {"kind": "source", "source_id": "src-1"},
                    "factuality_degree": "certain",
                    "polarity": "positive",
                }
            ],
            "world_mode": "actual_world",
        },
    )


def _entity(entity_id: str, *, graph_id="graph-1", scope_id="scope-1"):
    return EntityNode(
        entity_id=entity_id,
        graph_id=graph_id,
        scope_id=scope_id,
        canonical_name=entity_id,
        entity_type="project",
        resolution_state=ResolutionState.RESOLVED,
    )


def test_entity_and_typed_value_codecs_round_trip_without_losing_scope_or_source_text():
    graph = MemoryGraphNode(
        graph_id="graph-1",
        scope_id="scope-1",
        topic_key="topic",
        lifecycle_state=LifecycleState.ACTIVE,
        directory_generation=2,
    )
    assert memory_graph_from_properties(memory_graph_properties(graph)) == graph

    entity = _entity("entity-1")
    assert entity_node_from_properties(entity_node_properties(entity)) == entity

    literal = typed_value_node_from_literal(
        LiteralValue(
            value=120,
            value_type="integer",
            unit="minutes",
            original_text="2 hours",
        ),
        value_id="value-1",
        graph_id="graph-1",
        scope_id="scope-1",
    )
    assert typed_value_from_properties(typed_value_properties(literal)) == literal


def test_semantic_projection_is_canonical_source_backed_and_scope_bound():
    record = _fact_record()
    subject, object_ = _entity("entity-1"), _entity("entity-2")
    projection = SemanticProjection(
        memory_id=record.memory_id,
        graph_id="graph-1",
        scope_id="scope-1",
        predicate_label="works on",
        subject_id=subject.entity_id,
        object_id=object_.entity_id,
    )

    relationship, properties = semantic_projection_properties(
        projection,
        record=record,
        subject=subject,
        object=object_,
        registry=DEFAULT_RELATION_REGISTRY,
        record_graph_id="graph-1",
    )

    assert relationship == "WORKS_ON"
    assert properties["memory_id"] == record.memory_id
    assert properties["schema_version"] == CURRENT_RECORD_SCHEMA_VERSION
    assert properties["relation_registry_version"] == "1.0.0"
    assert properties["world_mode"] == "actual_world"
    assert properties["valid_time_start"] == NOW.isoformat()

    qualified_payload = dict(record.payload)
    qualified_proposition = dict(qualified_payload["proposition"])
    qualified_proposition["qualifiers"] = [
        {
            "kind": "truth_scope",
            "property": "context",
            "original_text": "during the internship",
            "value": {"kind": "literal", "value": "internship"},
        }
    ]
    qualified_payload["proposition"] = qualified_proposition
    qualified_record = record.model_copy(update={"payload": qualified_payload})
    _, qualified_properties = semantic_projection_properties(
        projection,
        record=qualified_record,
        subject=subject,
        object=object_,
        registry=DEFAULT_RELATION_REGISTRY,
        record_graph_id="graph-1",
    )
    assert '"truth_scope"' in qualified_properties["qualifiers_json"]

    with pytest.raises(ValueError, match="graph and scope"):
        semantic_projection_properties(
            projection,
            record=record,
            subject=subject,
            object=_entity("entity-2", scope_id="scope-other"),
            registry=DEFAULT_RELATION_REGISTRY,
            record_graph_id="graph-1",
        )
    with pytest.raises(ValueError, match="unresolved entity"):
        semantic_projection_properties(
            projection,
            record=record,
            subject=subject.model_copy(update={"resolution_state": ResolutionState.PENDING}),
            object=object_,
            registry=DEFAULT_RELATION_REGISTRY,
            record_graph_id="graph-1",
        )


def test_unknown_predicate_and_unresolved_entity_fail_closed():
    record = _fact_record()
    subject, object_ = _entity("entity-1"), _entity("entity-2")
    projection = SemanticProjection(
        memory_id=record.memory_id,
        graph_id="graph-1",
        scope_id="scope-1",
        predicate_label="MENTIONS",
        subject_id=subject.entity_id,
        object_id=object_.entity_id,
    )
    with pytest.raises(ValueError, match="not approved"):
        semantic_projection_properties(
            projection,
            record=record,
            subject=subject,
            object=object_,
            registry=DEFAULT_RELATION_REGISTRY,
            record_graph_id="graph-1",
        )

    unresolved_claim = _record(
        "fact_claim",
        {
            "proposition": {
                "kind": "binary_relation",
                "predicate_text": "WORKS_ON",
                "arguments": [
                    {"role": "subject", "value": {"kind": "entity_mention", "text": "A"}},
                    {
                        "role": "object",
                        "value": {"kind": "entity_reference", "entity_id": "entity-2"},
                    },
                ],
            },
            "factuality_assessments": [
                {
                    "holder_ref": {"kind": "source", "source_id": "src-1"},
                    "factuality_degree": "certain",
                    "polarity": "positive",
                }
            ],
            "world_mode": "actual_world",
        },
    )
    projection = projection.model_copy(update={"predicate_label": "WORKS_ON"})
    with pytest.raises(ValueError, match="resolved endpoint ID"):
        semantic_projection_properties(
            projection,
            record=unresolved_claim,
            subject=subject,
            object=object_,
            registry=DEFAULT_RELATION_REGISTRY,
            record_graph_id="graph-1",
        )


def test_event_role_preserves_role_name_and_index_and_rejects_scope_mismatch():
    record = _record(
        "event",
        {
            "event_kind": "MEETING",
            "participants": [
                {
                    "role": "attendee",
                    "value": {"kind": "entity_reference", "entity_id": "entity-1"},
                }
            ],
            "occurrence_time": {"start": None, "end": None, "precision": "unknown"},
        },
    )
    entity = _entity("entity-1")
    link = EventRoleLink(
        memory_id=record.memory_id,
        graph_id="graph-1",
        scope_id="scope-1",
        role="attendee",
        role_index=0,
        target_id=entity.entity_id,
    )
    assert (
        event_role_link_properties(link, record=record, target=entity, record_graph_id="graph-1")[
            "role_index"
        ]
        == 0
    )
    with pytest.raises(ValueError, match="graph and scope"):
        event_role_link_properties(
            link,
            record=record,
            target=_entity("entity-1", graph_id="g2"),
            record_graph_id="graph-1",
        )


def test_event_to_event_links_preserve_named_time_relation_and_source_evidence():
    record = _record(
        "event",
        {
            "event_kind": "MEETING",
            "participants": [
                {
                    "role": "attendee",
                    "value": {"kind": "entity_reference", "entity_id": "entity-1"},
                }
            ],
            "occurrence_time": {"start": None, "end": None, "precision": "unknown"},
            "event_relations": [
                {"kind": "before", "target_event_id": "mem-next", "evidence_refs": ["src-1"]}
            ],
        },
    )
    target = _record(
        "event",
        {
            "event_kind": "MEETING",
            "participants": [
                {
                    "role": "attendee",
                    "value": {"kind": "entity_reference", "entity_id": "entity-2"},
                }
            ],
            "occurrence_time": {"start": None, "end": None, "precision": "unknown"},
        },
        memory_id="mem-next",
    )
    link = EventRelationLink(
        memory_id=record.memory_id,
        graph_id="graph-1",
        scope_id="scope-1",
        relation_index=0,
        target_event_id=target.memory_id,
    )
    rel_type, properties = event_relation_link_properties(
        link,
        record=record,
        target_record=target,
        record_graph_id="graph-1",
        target_graph_id="graph-1",
    )
    assert rel_type == "BEFORE"
    assert properties["evidence_source_ids"] == ["src-1"]
    with pytest.raises(ValueError, match="same graph and scope"):
        event_relation_link_properties(
            link,
            record=record,
            target_record=target.model_copy(update={"scope_id": "scope-other"}),
            record_graph_id="graph-1",
            target_graph_id="graph-1",
        )


def test_graph_scoped_structural_links_validate_scope_and_directory_generation():
    graph = MemoryGraphNode(
        graph_id="graph-1",
        scope_id="scope-1",
        topic_key="topic",
        lifecycle_state=LifecycleState.ACTIVE,
        directory_generation=2,
    )
    directory = GraphDirectoryEntry(
        graph_id="graph-1",
        scope_id="scope-1",
        topic_label="Topic",
        summary="",
        time_coverage=ValidTime(precision="unknown"),
        lifecycle_state=LifecycleState.ACTIVE,
        generation=2,
        updated_at=NOW,
    )
    assert directory_link_properties(graph, directory)["generation"] == 2
    with pytest.raises(ValueError, match="generations must match"):
        directory_link_properties(graph, directory.model_copy(update={"generation": 3}))

    source = SourceItem(
        source_id="src-1",
        scope_id="scope-1",
        payload={"text": "source"},
        declared_media_type="text/plain",
        recorded_at=NOW,
        provenance=Provenance(kind="conversation"),
    )
    link = SourceGraphLink(graph_id="graph-1", scope_id="scope-1", source_id="src-1")
    assert source_graph_link_properties(graph, source) == link.model_dump()
    with pytest.raises(ValueError, match="same scope"):
        source_graph_link_properties(graph, source.model_copy(update={"scope_id": "scope-other"}))


def test_evidence_mention_and_processing_output_links_are_bound_to_source_records():
    record = _fact_record()
    evidence = record.source_refs[0]
    evidence_link = evidence_link_from_record(
        record, evidence, graph_id="graph-1", source_scope_id="scope-1"
    )
    assert evidence_link_properties(evidence_link)["source_id"] == evidence.source_id
    with pytest.raises(ValueError, match="attached to the memory record"):
        evidence_link_from_record(
            record,
            EvidenceRef(source_id="src-other"),
            graph_id="graph-1",
            source_scope_id="scope-1",
        )

    entity = _entity("entity-1")
    mention = EntityMentionLink(
        memory_id=record.memory_id,
        entity_id=entity.entity_id,
        graph_id="graph-1",
        scope_id="scope-1",
        mention_index=0,
        mention_text="Raihan",
    )
    assert (
        entity_mention_link_properties(
            mention, record=record, entity=entity, record_graph_id="graph-1"
        )["mention_text"]
        == "Raihan"
    )

    run = ProcessingRun(
        run_id="run-1",
        source_id="src-1",
        tool_name="extractor",
        tool_version="1",
        configuration_version="config-1",
        started_at=NOW,
        finished_at=NOW,
        status=ProcessingState.COMPLETE,
        output_ids=(record.memory_id,),
    )
    output = ProcessingOutputLink(
        run_id=run.run_id,
        memory_id=record.memory_id,
        source_id=run.source_id,
        graph_id="graph-1",
        scope_id="scope-1",
    )
    assert (
        processing_output_link_properties(
            run, record, graph_id="graph-1", source_scope_id="scope-1"
        )["memory_id"]
        == output.memory_id
    )
    with pytest.raises(ValueError, match="same scope"):
        processing_output_link_properties(
            run, record, graph_id="graph-1", source_scope_id="scope-other"
        )


def test_history_direction_is_prior_to_newer_and_rejects_self_edges():
    link = MemoryHistoryLink(
        link_kind=HistoryLinkKind.UPDATES,
        graph_id="graph-1",
        scope_id="scope-1",
        prior_memory_id="memory-v1",
        newer_memory_id="memory-v2",
    )
    prior_record = _record(
        "generic",
        {
            "reason": "unsupported_type",
            "candidate_type": "old",
            "interpreted_content": {},
            "processing_notes": [],
        },
        "memory-v1",
    )
    newer_record = _record(
        "generic",
        {
            "reason": "unsupported_type",
            "candidate_type": "new",
            "interpreted_content": {},
            "processing_notes": [],
        },
        "memory-v2",
    )
    relationship, properties = memory_history_link_properties(
        link,
        prior_record=prior_record,
        newer_record=newer_record,
        prior_graph_id="graph-1",
        newer_graph_id="graph-1",
    )
    assert relationship == "UPDATES"
    assert properties["prior_memory_id"] == "memory-v1"
    assert properties["newer_memory_id"] == "memory-v2"
    with pytest.raises(ValueError, match="same scope"):
        memory_history_link_properties(
            link,
            prior_record=prior_record,
            newer_record=newer_record.model_copy(update={"scope_id": "scope-other"}),
            prior_graph_id="graph-1",
            newer_graph_id="graph-1",
        )

    with pytest.raises(ValueError, match="cannot update or extend itself"):
        MemoryHistoryLink(
            link_kind=HistoryLinkKind.EXTENDS,
            graph_id="graph-1",
            scope_id="scope-1",
            prior_memory_id="memory-v1",
            newer_memory_id="memory-v1",
        )


@pytest.mark.parametrize(
    ("registry", "kind"),
    [
        (DEFAULT_RELATION_REGISTRY, RegistryKind.RELATION),
        (DEFAULT_EVENT_KIND_REGISTRY, RegistryKind.EVENT_KIND),
    ],
)
def test_registry_snapshots_decode_to_the_matching_validated_type(registry, kind):
    properties = registry_snapshot_properties(registry, kind=kind)
    assert registry_snapshot_from_properties(properties) == registry

    properties["registry_version"] = "9.9.9"
    with pytest.raises(ValueError, match="snapshot ID"):
        registry_snapshot_from_properties(properties)
