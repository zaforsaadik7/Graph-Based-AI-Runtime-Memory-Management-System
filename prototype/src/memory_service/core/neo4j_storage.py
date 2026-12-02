"""Neo4j-safe storage mappings for the approved logical graph layout."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import Field, model_validator

from memory_service.core.contracts import (
    ContractModel,
    EvidenceRef,
    GraphDirectoryEntry,
    IntakeReceipt,
    JsonValue,
    LifecycleState,
    MemoryRecord,
    NonEmpty,
    ProcessingRun,
    SourceItem,
    ValidTime,
)
from memory_service.core.record_schemas import (
    EventPayload,
    EventRelationKind,
    FactClaimPayload,
    FrameKind,
    LiteralValue,
    parse_memory_record,
)
from memory_service.core.relation_registry import (
    EndpointFamily,
    EventKindRegistrySnapshot,
    RelationRegistrySnapshot,
    ResolutionState,
)


class NodeLabel(StrEnum):
    INTAKE_RECEIPT = "IntakeReceipt"
    MEMORY_GRAPH = "MemoryGraph"
    GRAPH_DIRECTORY_ENTRY = "GraphDirectoryEntry"
    SOURCE_ITEM = "SourceItem"
    PROCESSING_RUN = "ProcessingRun"
    MEMORY_RECORD = "MemoryRecord"
    ENTITY = "Entity"
    REGISTRY_SNAPSHOT = "RegistrySnapshot"
    REGISTRY_CHANGE = "RegistryChange"
    TYPED_VALUE = "TypedValue"


class StructuralRelationship(StrEnum):
    HAS_DIRECTORY_ENTRY = "HAS_DIRECTORY_ENTRY"
    CONTAINS_SOURCE = "CONTAINS_SOURCE"
    PRODUCED = "PRODUCED"
    SUPPORTED_BY = "SUPPORTED_BY"
    MENTIONS = "MENTIONS"
    HAS_ROLE = "HAS_ROLE"
    UPDATES = "UPDATES"
    EXTENDS = "EXTENDS"


class RegistryKind(StrEnum):
    RELATION = "relation"
    EVENT_KIND = "event_kind"


class HistoryLinkKind(StrEnum):
    UPDATES = "UPDATES"
    EXTENDS = "EXTENDS"


class MemoryGraphNode(ContractModel):
    """Logical topic/work-area graph metadata; not a physical Neo4j database."""

    graph_id: NonEmpty
    scope_id: NonEmpty
    topic_key: NonEmpty
    lifecycle_state: LifecycleState
    directory_generation: int = Field(ge=0)


class EntityNode(ContractModel):
    """Graph-local entity projection; uncertain identities stay separate."""

    entity_id: NonEmpty
    graph_id: NonEmpty
    scope_id: NonEmpty
    canonical_name: NonEmpty
    aliases: tuple[NonEmpty, ...] = ()
    entity_type: NonEmpty
    resolution_state: ResolutionState


class TypedValueNode(ContractModel):
    """A typed literal target that preserves unit and source wording."""

    value_id: NonEmpty
    graph_id: NonEmpty
    scope_id: NonEmpty
    value_type: NonEmpty
    value: JsonValue
    unit: NonEmpty | None = None
    original_text: NonEmpty | None = None


class SemanticProjection(ContractModel):
    """Metadata for one source-backed semantic edge; the record stays authoritative."""

    memory_id: NonEmpty
    graph_id: NonEmpty
    scope_id: NonEmpty
    predicate_label: NonEmpty
    subject_id: NonEmpty
    object_id: NonEmpty


class EventRoleLink(ContractModel):
    """One named event participant/value role, preserving repeated role instances."""

    memory_id: NonEmpty
    graph_id: NonEmpty
    scope_id: NonEmpty
    role: NonEmpty
    role_index: int = Field(ge=0)
    target_id: NonEmpty


class EventRelationLink(ContractModel):
    """One source-backed, typed relationship between two event records."""

    memory_id: NonEmpty
    graph_id: NonEmpty
    scope_id: NonEmpty
    relation_index: int = Field(ge=0)
    target_event_id: NonEmpty


class EvidenceLink(ContractModel):
    """One record-to-source evidence link with an optional source locator."""

    memory_id: NonEmpty
    source_id: NonEmpty
    graph_id: NonEmpty
    scope_id: NonEmpty
    locator_json: NonEmpty | None = None


class DirectoryLink(ContractModel):
    graph_id: NonEmpty
    scope_id: NonEmpty
    generation: int = Field(ge=0)


class SourceGraphLink(ContractModel):
    graph_id: NonEmpty
    scope_id: NonEmpty
    source_id: NonEmpty


class ProcessingOutputLink(ContractModel):
    run_id: NonEmpty
    memory_id: NonEmpty
    source_id: NonEmpty
    graph_id: NonEmpty
    scope_id: NonEmpty


class EntityMentionLink(ContractModel):
    memory_id: NonEmpty
    entity_id: NonEmpty
    graph_id: NonEmpty
    scope_id: NonEmpty
    mention_index: int = Field(ge=0)
    mention_text: NonEmpty


class MemoryHistoryLink(ContractModel):
    """One graph-local UPDATES/EXTENDS link between two versioned records."""

    link_kind: HistoryLinkKind
    graph_id: NonEmpty
    scope_id: NonEmpty
    newer_memory_id: NonEmpty
    prior_memory_id: NonEmpty

    @model_validator(mode="after")
    def history_link_is_not_self_referential(self) -> MemoryHistoryLink:
        if self.newer_memory_id == self.prior_memory_id:
            raise ValueError("a memory record cannot update or extend itself")
        return self


def new_application_id(kind: str) -> str:
    """Create an external ID; callers persist it before relying on it for retries."""
    prefix = kind.strip().lower().replace(" ", "-")
    if not prefix or any(char not in "abcdefghijklmnopqrstuvwxyz0123456789-_" for char in prefix):
        raise ValueError(
            "ID kind must contain only lowercase letters, digits, hyphens, or underscores"
        )
    return f"{prefix}_{uuid.uuid4().hex}"


def stable_application_id(kind: str, *parts: str) -> str:
    """Create a retry-stable external ID from canonical, caller-supplied identity parts."""
    prefix = kind.strip().lower().replace(" ", "-")
    if not prefix or any(char not in "abcdefghijklmnopqrstuvwxyz0123456789-_" for char in prefix):
        raise ValueError(
            "ID kind must contain only lowercase letters, digits, hyphens, or underscores"
        )
    if not parts or any(not part.strip() for part in parts):
        raise ValueError("stable IDs require non-empty identity parts")
    digest = hashlib.sha256(canonical_json(list(parts)).encode("utf-8")).hexdigest()
    return f"{prefix}_{digest}"


def memory_graph_properties(graph: MemoryGraphNode) -> dict[str, Any]:
    return {
        "graph_id": graph.graph_id,
        "scope_id": graph.scope_id,
        "topic_key": graph.topic_key,
        "lifecycle_state": graph.lifecycle_state.value,
        "directory_generation": graph.directory_generation,
    }


def memory_graph_from_properties(properties: dict[str, Any]) -> MemoryGraphNode:
    return MemoryGraphNode(
        graph_id=_required_string(properties, "graph_id"),
        scope_id=_required_string(properties, "scope_id"),
        topic_key=_required_string(properties, "topic_key"),
        lifecycle_state=_required_string(properties, "lifecycle_state"),
        directory_generation=properties.get("directory_generation"),
    )


def directory_link_properties(graph: MemoryGraphNode, entry: GraphDirectoryEntry) -> dict[str, Any]:
    if graph.graph_id != entry.graph_id or graph.scope_id != entry.scope_id:
        raise ValueError("graph and directory entry must have the same graph and scope")
    if graph.directory_generation != entry.generation:
        raise ValueError("graph and directory entry generations must match")
    return {
        "graph_id": graph.graph_id,
        "scope_id": graph.scope_id,
        "generation": entry.generation,
    }


def source_graph_link_properties(graph: MemoryGraphNode, source: SourceItem) -> dict[str, Any]:
    if graph.scope_id != source.scope_id:
        raise ValueError("source and graph must have the same scope")
    return {
        "graph_id": graph.graph_id,
        "scope_id": graph.scope_id,
        "source_id": source.source_id,
    }


def processing_output_link_properties(
    run: ProcessingRun,
    record: MemoryRecord,
    *,
    graph_id: str,
    source_scope_id: str,
) -> dict[str, Any]:
    if record.memory_id not in run.output_ids:
        raise ValueError("processing run must list the memory record as an output")
    if run.source_id not in {evidence.source_id for evidence in record.source_refs}:
        raise ValueError("processing run source must support the output memory record")
    if source_scope_id != record.scope_id:
        raise ValueError("processing source and output record must have the same scope")
    return {
        "link_id": stable_application_id("produced", run.run_id, record.memory_id),
        "run_id": run.run_id,
        "memory_id": record.memory_id,
        "source_id": run.source_id,
        "graph_id": graph_id,
        "scope_id": record.scope_id,
    }


def entity_node_properties(entity: EntityNode) -> dict[str, Any]:
    return {
        "entity_id": entity.entity_id,
        "graph_id": entity.graph_id,
        "scope_id": entity.scope_id,
        "canonical_name": entity.canonical_name,
        "aliases": list(entity.aliases),
        "entity_type": entity.entity_type,
        "resolution_state": entity.resolution_state,
    }


def entity_node_from_properties(properties: dict[str, Any]) -> EntityNode:
    return EntityNode(
        entity_id=_required_string(properties, "entity_id"),
        graph_id=_required_string(properties, "graph_id"),
        scope_id=_required_string(properties, "scope_id"),
        canonical_name=_required_string(properties, "canonical_name"),
        aliases=properties.get("aliases", []),
        entity_type=_required_string(properties, "entity_type"),
        resolution_state=_required_string(properties, "resolution_state"),
    )


def typed_value_node_from_literal(
    literal: LiteralValue, *, value_id: str, graph_id: str, scope_id: str
) -> TypedValueNode:
    return TypedValueNode(
        value_id=value_id,
        graph_id=graph_id,
        scope_id=scope_id,
        value_type=literal.value_type or _infer_literal_type(literal.value),
        value=literal.value,
        unit=literal.unit,
        original_text=literal.original_text,
    )


def typed_value_properties(value: TypedValueNode) -> dict[str, Any]:
    values: dict[str, Any] = {
        "value_id": value.value_id,
        "graph_id": value.graph_id,
        "scope_id": value.scope_id,
        "value_type": value.value_type,
        "value_json": canonical_json(value.value),
    }
    if value.unit is not None:
        values["unit"] = value.unit
    if value.original_text is not None:
        values["original_text"] = value.original_text
    return values


def typed_value_from_properties(properties: dict[str, Any]) -> TypedValueNode:
    return TypedValueNode(
        value_id=_required_string(properties, "value_id"),
        graph_id=_required_string(properties, "graph_id"),
        scope_id=_required_string(properties, "scope_id"),
        value_type=_required_string(properties, "value_type"),
        value=json.loads(_required_string(properties, "value_json")),
        unit=properties.get("unit"),
        original_text=properties.get("original_text"),
    )


def semantic_projection_properties(
    projection: SemanticProjection,
    *,
    record: MemoryRecord,
    subject: EntityNode | TypedValueNode,
    object: EntityNode | TypedValueNode,
    registry: RelationRegistrySnapshot,
    record_graph_id: str,
) -> tuple[str, dict[str, Any]]:
    if record.memory_id != projection.memory_id or record.scope_id != projection.scope_id:
        raise ValueError("semantic projection must match its authoritative memory record")
    subject_id = subject.entity_id if isinstance(subject, EntityNode) else subject.value_id
    object_id = object.entity_id if isinstance(object, EntityNode) else object.value_id
    if subject_id != projection.subject_id:
        raise ValueError("semantic projection subject ID does not match its endpoint")
    if object_id != projection.object_id:
        raise ValueError("semantic projection object ID does not match its endpoint")
    for endpoint in (subject, object):
        if endpoint.graph_id != projection.graph_id or endpoint.scope_id != projection.scope_id:
            raise ValueError("semantic projection endpoints must share its graph and scope")
    if record_graph_id != projection.graph_id:
        raise ValueError("semantic projection record must belong to the selected graph")
    if record.record_type != "fact_claim":
        raise ValueError("only supported Fact/Claim records may create semantic projections")
    payload = parse_memory_record(record)
    if not isinstance(payload, FactClaimPayload):
        raise ValueError("semantic projection requires a validated Fact/Claim payload")
    frame = payload.proposition
    if frame.kind is not FrameKind.BINARY_RELATION:
        raise ValueError("only binary fact relations can create direct semantic projections")
    arguments = {argument.role: argument.value for argument in frame.arguments}
    if len(frame.arguments) != 2 or set(arguments) != {"subject", "object"}:
        raise ValueError("binary semantic projections require exactly subject and object roles")
    _validate_projection_argument(arguments["subject"], subject)
    _validate_projection_argument(arguments["object"], object)
    subject_family = _endpoint_family(subject)
    object_family = _endpoint_family(object)
    resolution = registry.resolve(
        projection.predicate_label,
        source_family=subject_family,
        target_family=object_family,
    )
    if resolution.state is not ResolutionState.RESOLVED or resolution.canonical_name is None:
        raise ValueError(f"semantic projection is not approved: {resolution.reason}")
    source_resolution = registry.resolve(
        frame.predicate_text,
        source_family=subject_family,
        target_family=object_family,
    )
    if (
        source_resolution.state is not ResolutionState.RESOLVED
        or source_resolution.predicate_id != resolution.predicate_id
    ):
        raise ValueError("semantic projection predicate must match its source-backed claim")
    definition = next(
        item for item in registry.relations if item.predicate_id == resolution.predicate_id
    )
    qualifier_families = {"extra_detail": "context", "truth_scope": "context"}
    unsupported_qualifiers = {
        qualifier_families[qualifier.kind.value]
        for qualifier in frame.qualifiers
        if qualifier.kind.value in qualifier_families
    } - set(definition.allowed_qualifier_kinds)
    if unsupported_qualifiers:
        raise ValueError("semantic projection contains a qualifier not allowed by its relation")
    projection_id = stable_application_id(
        "projection",
        projection.memory_id,
        resolution.canonical_name,
        projection.subject_id,
        projection.object_id,
    )
    values: dict[str, Any] = {
        "projection_id": projection_id,
        "memory_id": projection.memory_id,
        "graph_id": projection.graph_id,
        "scope_id": projection.scope_id,
        "schema_version": record.schema_version,
        "relation_registry_version": registry.registry_version,
        "world_mode": payload.world_mode.value,
        "factuality_json": canonical_json(
            [assessment.model_dump(mode="json") for assessment in payload.factuality_assessments]
        ),
        "valid_time_precision": record.valid_time.precision.value,
        "qualifiers_json": canonical_json(
            [qualifier.model_dump(mode="json") for qualifier in frame.qualifiers]
        ),
    }
    _add_time_fields(values, "valid_time", record.valid_time)
    return resolution.canonical_name, values


def _endpoint_family(endpoint: EntityNode | TypedValueNode) -> EndpointFamily:
    return EndpointFamily.ENTITY if isinstance(endpoint, EntityNode) else EndpointFamily.LITERAL


def _validate_projection_argument(argument: Any, endpoint: EntityNode | TypedValueNode) -> None:
    kind = argument.kind.value
    if kind in {"entity_reference", "entity_mention"}:
        if not isinstance(endpoint, EntityNode):
            raise ValueError("entity claim argument must project to an Entity node")
        if endpoint.resolution_state is not ResolutionState.RESOLVED:
            raise ValueError("unresolved entity identities cannot create semantic projections")
        if getattr(argument, "entity_id", None) != endpoint.entity_id:
            raise ValueError("entity claim argument must carry the resolved endpoint ID")
        return
    if kind == "literal":
        if not isinstance(endpoint, TypedValueNode):
            raise ValueError("literal claim argument must project to a TypedValue node")
        if (
            argument.value != endpoint.value
            or (argument.value_type is not None and argument.value_type != endpoint.value_type)
            or argument.unit != endpoint.unit
            or argument.original_text != endpoint.original_text
        ):
            raise ValueError("typed value endpoint does not preserve its source claim value")
        return
    raise ValueError("unsupported argument kind cannot create a semantic projection")


def event_role_link_properties(
    link: EventRoleLink,
    *,
    record: MemoryRecord,
    target: EntityNode | TypedValueNode,
    record_graph_id: str,
) -> dict[str, Any]:
    if record.memory_id != link.memory_id or record.scope_id != link.scope_id:
        raise ValueError("event role link must match its authoritative memory record")
    if (
        record_graph_id != link.graph_id
        or target.graph_id != link.graph_id
        or target.scope_id != link.scope_id
    ):
        raise ValueError("event role target must share the event graph and scope")
    payload = parse_memory_record(record)
    if not isinstance(payload, EventPayload):
        raise ValueError("HAS_ROLE links require a validated Event record")
    if link.role_index >= len(payload.participants):
        raise ValueError("event role index is outside the participant list")
    participant = payload.participants[link.role_index]
    if participant.role != link.role:
        raise ValueError("event role name does not match the selected participant")
    _validate_projection_argument(participant.value, target)
    target_id = target.entity_id if isinstance(target, EntityNode) else target.value_id
    if link.target_id != target_id:
        raise ValueError("event role target ID does not match its endpoint")
    link_id = stable_application_id(
        "role-link", link.memory_id, link.role, str(link.role_index), link.target_id
    )
    return {
        "link_id": link_id,
        "memory_id": link.memory_id,
        "graph_id": link.graph_id,
        "scope_id": link.scope_id,
        "role": link.role,
        "role_index": link.role_index,
        "target_id": link.target_id,
    }


def event_relation_link_properties(
    link: EventRelationLink,
    *,
    record: MemoryRecord,
    target_record: MemoryRecord,
    record_graph_id: str,
    target_graph_id: str,
) -> tuple[str, dict[str, Any]]:
    if record.memory_id != link.memory_id or record.scope_id != link.scope_id:
        raise ValueError("event relation must match its authoritative source event")
    if target_record.memory_id != link.target_event_id:
        raise ValueError("event relation target ID does not match its target record")
    if (
        record.scope_id != target_record.scope_id
        or record_graph_id != link.graph_id
        or target_graph_id != link.graph_id
    ):
        raise ValueError("event relation endpoints must share the same graph and scope")
    if record.record_type != "event" or target_record.record_type != "event":
        raise ValueError("event relations must connect Event records")
    payload = parse_memory_record(record)
    if not isinstance(payload, EventPayload):
        raise ValueError("event relation requires a validated source Event payload")
    if link.relation_index >= len(payload.event_relations):
        raise ValueError("event relation index is outside the event relation list")
    relation = payload.event_relations[link.relation_index]
    if relation.target_event_id != target_record.memory_id:
        raise ValueError("event relation target must match the source event payload")
    evidence_ids = {evidence.source_id for evidence in record.source_refs}
    if not set(relation.evidence_refs).issubset(evidence_ids):
        raise ValueError("event relation evidence must be attached to its source event")
    rel_type = EventRelationKind(relation.kind).value.upper()
    return rel_type, {
        "link_id": stable_application_id(
            "event-relation",
            record.memory_id,
            rel_type,
            str(link.relation_index),
            target_record.memory_id,
        ),
        "memory_id": record.memory_id,
        "target_event_id": target_record.memory_id,
        "graph_id": link.graph_id,
        "scope_id": link.scope_id,
        "relation_index": link.relation_index,
        "evidence_source_ids": list(relation.evidence_refs),
    }


def evidence_link_properties(link: EvidenceLink) -> dict[str, Any]:
    link_id = stable_application_id(
        "evidence-link",
        link.memory_id,
        link.source_id,
        canonical_json(link.locator_json),
    )
    values: dict[str, Any] = {
        "link_id": link_id,
        "memory_id": link.memory_id,
        "source_id": link.source_id,
        "graph_id": link.graph_id,
        "scope_id": link.scope_id,
    }
    if link.locator_json is not None:
        json.loads(link.locator_json)
        values["locator_json"] = link.locator_json
    return values


def evidence_link_from_record(
    record: MemoryRecord,
    evidence: EvidenceRef,
    *,
    graph_id: str,
    source_scope_id: str,
) -> EvidenceLink:
    if evidence not in record.source_refs:
        raise ValueError("evidence link must refer to a source attached to the memory record")
    if source_scope_id != record.scope_id:
        raise ValueError("evidence source and memory record must have the same scope")
    return EvidenceLink(
        memory_id=record.memory_id,
        source_id=evidence.source_id,
        graph_id=graph_id,
        scope_id=record.scope_id,
        locator_json=(
            None
            if evidence.locator is None
            else canonical_json(evidence.locator.model_dump(mode="json"))
        ),
    )


def entity_mention_link_properties(
    link: EntityMentionLink,
    *,
    record: MemoryRecord,
    entity: EntityNode,
    record_graph_id: str,
) -> dict[str, Any]:
    if record.memory_id != link.memory_id or record.scope_id != link.scope_id:
        raise ValueError("entity mention link must match its memory record")
    if entity.entity_id != link.entity_id:
        raise ValueError("entity mention link target ID does not match its entity")
    if (
        record_graph_id != link.graph_id
        or entity.graph_id != link.graph_id
        or entity.scope_id != link.scope_id
    ):
        raise ValueError("mentioned entity must share its memory graph and scope")
    return {
        "link_id": stable_application_id(
            "mention-link", link.memory_id, link.entity_id, str(link.mention_index)
        ),
        "memory_id": link.memory_id,
        "entity_id": link.entity_id,
        "graph_id": link.graph_id,
        "scope_id": link.scope_id,
        "mention_index": link.mention_index,
        "mention_text": link.mention_text,
    }


def memory_history_link_properties(
    link: MemoryHistoryLink,
    *,
    prior_record: MemoryRecord,
    newer_record: MemoryRecord,
    prior_graph_id: str,
    newer_graph_id: str,
) -> tuple[str, dict[str, Any]]:
    """Map prior→newer history edges; endpoint IDs remain explicit for validation."""
    if prior_record.memory_id != link.prior_memory_id:
        raise ValueError("prior history endpoint ID does not match its record")
    if newer_record.memory_id != link.newer_memory_id:
        raise ValueError("newer history endpoint ID does not match its record")
    if prior_record.scope_id != link.scope_id or newer_record.scope_id != link.scope_id:
        raise ValueError("history endpoints must share the same scope")
    if prior_graph_id != link.graph_id or newer_graph_id != link.graph_id:
        raise ValueError("history endpoints must share the same graph")
    return link.link_kind.value, {
        "link_id": stable_application_id(
            "history-link",
            link.link_kind.value,
            link.graph_id,
            link.scope_id,
            link.prior_memory_id,
            link.newer_memory_id,
        ),
        "graph_id": link.graph_id,
        "scope_id": link.scope_id,
        "prior_memory_id": link.prior_memory_id,
        "newer_memory_id": link.newer_memory_id,
    }


def _infer_literal_type(value: JsonValue) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int | float):
        return "number"
    if isinstance(value, str):
        return "string"
    return "json"


def semantic_relationship_type(
    predicate_label: str, registry: RelationRegistrySnapshot
) -> str | None:
    """Return only a reviewed canonical Neo4j type, never a raw model-provided label."""
    result = registry.resolve(predicate_label)
    return result.canonical_name if result.state is ResolutionState.RESOLVED else None


def memory_record_properties(record: MemoryRecord, *, graph_id: str) -> dict[str, Any]:
    """Map one validated record to Neo4j scalar properties and canonical JSON text.

    `schema_id` is the persisted physical name for M2's stable `record_type` field;
    no second, independently editable schema identifier is introduced.
    """
    if not graph_id.strip():
        raise ValueError("graph_id cannot be empty")
    parse_memory_record(record)
    values: dict[str, Any] = {
        "memory_id": record.memory_id,
        "scope_id": record.scope_id,
        "graph_id": graph_id,
        "schema_id": record.record_type,
        "schema_version": record.schema_version,
        "interpretation_kind": record.interpretation_kind.value,
        "recorded_at": _iso(record.recorded_at),
        "valid_time_precision": record.valid_time.precision.value,
        "validation_state": record.validation_state.value,
        "lifecycle_state": record.lifecycle_state.value,
        "source_refs_json": canonical_json(
            [source.model_dump(mode="json") for source in record.source_refs]
        ),
        "payload_json": canonical_json(record.payload),
    }
    _add_time_fields(values, "valid_time", record.valid_time)
    if record.confidence is not None:
        values["confidence"] = record.confidence
    return values


def memory_record_from_properties(properties: dict[str, Any]) -> MemoryRecord:
    """Decode and revalidate stored JSON; unknown schemas fail closed in M3."""
    source_refs = json.loads(_required_string(properties, "source_refs_json"))
    payload = json.loads(_required_string(properties, "payload_json"))
    record = MemoryRecord(
        memory_id=_required_string(properties, "memory_id"),
        record_type=_required_string(properties, "schema_id"),
        schema_version=_required_string(properties, "schema_version"),
        payload=payload,
        source_refs=source_refs,
        interpretation_kind=_required_string(properties, "interpretation_kind"),
        recorded_at=_parse_datetime(_required_string(properties, "recorded_at")),
        valid_time=ValidTime(
            start=_parse_optional_datetime(properties.get("valid_time_start")),
            end=_parse_optional_datetime(properties.get("valid_time_end")),
            precision=_required_string(properties, "valid_time_precision"),
        ),
        validation_state=_required_string(properties, "validation_state"),
        confidence=properties.get("confidence"),
        lifecycle_state=_required_string(properties, "lifecycle_state"),
        scope_id=_required_string(properties, "scope_id"),
    )
    parse_memory_record(record)
    return record


def source_item_properties(source: SourceItem) -> dict[str, Any]:
    """Preserve small inline input or its external reference without storing maps."""
    values: dict[str, Any] = {
        "source_id": source.source_id,
        "scope_id": source.scope_id,
        "declared_media_type": source.declared_media_type,
        "recorded_at": _iso(source.recorded_at),
        "provenance_json": canonical_json(source.provenance.model_dump(mode="json")),
        "source_metadata_json": canonical_json(source.source_metadata),
    }
    if source.payload_ref is not None:
        values["payload_ref"] = source.payload_ref
    else:
        values["payload_json"] = canonical_json(source.payload)
    if source.content_digest is not None:
        values["digest_algorithm"] = source.content_digest.algorithm
        values["digest_value"] = source.content_digest.value
    if source.parent_source_id is not None:
        values["parent_source_id"] = source.parent_source_id
    if source.container_locator is not None:
        values["container_locator_json"] = canonical_json(
            source.container_locator.model_dump(mode="json")
        )
    if source.supersedes_source_id is not None:
        values["supersedes_source_id"] = source.supersedes_source_id
    return values


def source_item_from_properties(properties: dict[str, Any]) -> SourceItem:
    """Restore a source envelope without confusing its payload with an interpretation."""
    digest = None
    if properties.get("digest_algorithm") is not None or properties.get("digest_value") is not None:
        digest = {
            "algorithm": _required_string(properties, "digest_algorithm"),
            "value": _required_string(properties, "digest_value"),
        }
    payload_ref = properties.get("payload_ref")
    kwargs: dict[str, Any] = {
        "source_id": _required_string(properties, "source_id"),
        "scope_id": _required_string(properties, "scope_id"),
        "declared_media_type": _required_string(properties, "declared_media_type"),
        "recorded_at": _parse_datetime(_required_string(properties, "recorded_at")),
        "provenance": json.loads(_required_string(properties, "provenance_json")),
        "content_digest": digest,
        "source_metadata": json.loads(_required_string(properties, "source_metadata_json")),
        "payload_ref": payload_ref,
    }
    if payload_ref is None:
        kwargs["payload"] = json.loads(_required_string(properties, "payload_json"))
    if properties.get("parent_source_id") is not None:
        kwargs["parent_source_id"] = properties["parent_source_id"]
    if properties.get("container_locator_json") is not None:
        kwargs["container_locator"] = json.loads(properties["container_locator_json"])
    if properties.get("supersedes_source_id") is not None:
        kwargs["supersedes_source_id"] = properties["supersedes_source_id"]
    return SourceItem(**kwargs)


def processing_run_properties(run: ProcessingRun) -> dict[str, Any]:
    values: dict[str, Any] = {
        "run_id": run.run_id,
        "source_id": run.source_id,
        "tool_name": run.tool_name,
        "tool_version": run.tool_version,
        "configuration_version": run.configuration_version,
        "started_at": _iso(run.started_at),
        "status": run.status.value,
        "warnings": list(run.warnings),
        "output_ids": list(run.output_ids),
    }
    if run.finished_at is not None:
        values["finished_at"] = _iso(run.finished_at)
    return values


def processing_run_from_properties(properties: dict[str, Any]) -> ProcessingRun:
    kwargs: dict[str, Any] = {
        "run_id": _required_string(properties, "run_id"),
        "source_id": _required_string(properties, "source_id"),
        "tool_name": _required_string(properties, "tool_name"),
        "tool_version": _required_string(properties, "tool_version"),
        "configuration_version": _required_string(properties, "configuration_version"),
        "started_at": _parse_datetime(_required_string(properties, "started_at")),
        "status": _required_string(properties, "status"),
        "warnings": properties.get("warnings", []),
        "output_ids": properties.get("output_ids", []),
    }
    if properties.get("finished_at") is not None:
        kwargs["finished_at"] = _parse_datetime(properties["finished_at"])
    return ProcessingRun(**kwargs)


def intake_receipt_properties(receipt: IntakeReceipt) -> dict[str, Any]:
    return {
        "intake_id": receipt.intake_id,
        "source_id": receipt.source_id,
        "processing_run_id": receipt.processing_run_id,
        "scope_id": receipt.scope_id,
        "request_fingerprint": receipt.request_fingerprint,
        "status": receipt.status.value,
        "received_at": _iso(receipt.received_at),
        "status_updated_at": _iso(receipt.status_updated_at),
    }


def intake_receipt_from_properties(properties: dict[str, Any]) -> IntakeReceipt:
    return IntakeReceipt(
        intake_id=_required_string(properties, "intake_id"),
        source_id=_required_string(properties, "source_id"),
        processing_run_id=_required_string(properties, "processing_run_id"),
        scope_id=_required_string(properties, "scope_id"),
        request_fingerprint=_required_string(properties, "request_fingerprint"),
        status=_required_string(properties, "status"),
        received_at=_parse_datetime(_required_string(properties, "received_at")),
        status_updated_at=_parse_datetime(_required_string(properties, "status_updated_at")),
    )


def directory_entry_properties(entry: GraphDirectoryEntry) -> dict[str, Any]:
    values: dict[str, Any] = {
        "graph_id": entry.graph_id,
        "scope_id": entry.scope_id,
        "topic_label": entry.topic_label,
        "summary": entry.summary,
        "key_entities_json": canonical_json(
            [entity.model_dump(mode="json") for entity in entry.key_entities]
        ),
        "relation_labels": list(entry.relation_labels),
        "topic_labels": list(entry.topic_labels),
        "time_coverage_precision": entry.time_coverage.precision.value,
        "lifecycle_state": entry.lifecycle_state.value,
        "generation": entry.generation,
        "updated_at": _iso(entry.updated_at),
    }
    _add_time_fields(values, "time_coverage", entry.time_coverage)
    return values


def directory_entry_from_properties(properties: dict[str, Any]) -> GraphDirectoryEntry:
    return GraphDirectoryEntry(
        graph_id=_required_string(properties, "graph_id"),
        scope_id=_required_string(properties, "scope_id"),
        topic_label=_required_string(properties, "topic_label"),
        summary=properties.get("summary", ""),
        key_entities=json.loads(_required_string(properties, "key_entities_json")),
        relation_labels=properties.get("relation_labels", []),
        topic_labels=properties.get("topic_labels", []),
        time_coverage=ValidTime(
            start=_parse_optional_datetime(properties.get("time_coverage_start")),
            end=_parse_optional_datetime(properties.get("time_coverage_end")),
            precision=_required_string(properties, "time_coverage_precision"),
        ),
        lifecycle_state=_required_string(properties, "lifecycle_state"),
        generation=properties.get("generation"),
        updated_at=_parse_datetime(_required_string(properties, "updated_at")),
    )


def registry_snapshot_properties(
    registry: RelationRegistrySnapshot | EventKindRegistrySnapshot,
    *,
    kind: RegistryKind,
) -> dict[str, Any]:
    if kind is RegistryKind.RELATION and not isinstance(registry, RelationRegistrySnapshot):
        raise ValueError("relation registry kind requires a relation registry snapshot")
    if kind is RegistryKind.EVENT_KIND and not isinstance(registry, EventKindRegistrySnapshot):
        raise ValueError("event-kind registry kind requires an event-kind snapshot")
    version = registry.registry_version
    if ":" in version:
        raise ValueError(
            "registry versions cannot contain ':' because it separates registry ID parts"
        )
    return {
        "registry_snapshot_id": f"{kind.value}:{version}",
        "registry_kind": kind.value,
        "registry_version": version,
        "snapshot_json": canonical_json(registry.model_dump(mode="json")),
    }


def registry_snapshot_from_properties(
    properties: dict[str, Any],
) -> RelationRegistrySnapshot | EventKindRegistrySnapshot:
    kind = RegistryKind(_required_string(properties, "registry_kind"))
    version = _required_string(properties, "registry_version")
    snapshot_id = _required_string(properties, "registry_snapshot_id")
    if snapshot_id != f"{kind.value}:{version}":
        raise ValueError("registry snapshot ID does not match its kind and version")
    data = json.loads(_required_string(properties, "snapshot_json"))
    if data.get("registry_version") != version:
        raise ValueError("registry snapshot content does not match its declared version")
    model = RelationRegistrySnapshot if kind is RegistryKind.RELATION else EventKindRegistrySnapshot
    return model.model_validate(data)


class RegistryChangeRecord(ContractModel):
    """Append-only registry governance event shape persisted by the M15 service."""

    change_id: NonEmpty
    registry_kind: RegistryKind
    action: NonEmpty
    prior_version: NonEmpty | None = None
    new_version: NonEmpty | None = None
    proposer_id: NonEmpty
    approver_id: NonEmpty | None = None
    evidence_refs: tuple[NonEmpty, ...]
    validator_versions: dict[str, str]
    occurred_at: datetime


def registry_change_properties(change: RegistryChangeRecord) -> dict[str, Any]:
    if change.occurred_at.utcoffset() is None:
        raise ValueError("registry change time must include a timezone")
    values: dict[str, Any] = {
        "registry_change_id": change.change_id,
        "registry_kind": change.registry_kind.value,
        "action": change.action,
        "proposer_id": change.proposer_id,
        "evidence_refs": list(change.evidence_refs),
        "validator_versions_json": canonical_json(change.validator_versions),
        "occurred_at": _iso(change.occurred_at),
    }
    for key in ("prior_version", "new_version", "approver_id"):
        value = getattr(change, key)
        if value is not None:
            values[key] = value
    return values


def canonical_json(value: Any) -> str:
    """Serialize nested values into deterministic JSON text accepted by Neo4j."""
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def _add_time_fields(properties: dict[str, Any], prefix: str, value: ValidTime) -> None:
    if value.start is not None:
        properties[f"{prefix}_start"] = _iso(value.start)
    if value.end is not None:
        properties[f"{prefix}_end"] = _iso(value.end)


def _iso(value: datetime) -> str:
    if value.utcoffset() is None:
        raise ValueError("stored datetimes must include a timezone")
    return value.isoformat()


def _parse_datetime(value: Any) -> datetime:
    if not isinstance(value, str):
        raise ValueError("stored datetime property must be text")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.utcoffset() is None:
        raise ValueError("stored datetime must include a timezone")
    return parsed


def _parse_optional_datetime(value: Any) -> datetime | None:
    return None if value is None else _parse_datetime(value)


def _required_string(properties: dict[str, Any], key: str) -> str:
    value = properties.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"stored property {key!r} must be non-empty text")
    return value
