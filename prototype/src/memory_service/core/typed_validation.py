"""Join M2 record envelopes to M3 schemas and relation-registry checks."""

from __future__ import annotations

from dataclasses import dataclass

from memory_service.core.contracts import MemoryRecord
from memory_service.core.record_schemas import (
    ArgumentKind,
    EntityMentionValue,
    EntityReferenceValue,
    EventPayload,
    FactClaimPayload,
    LiteralValue,
    PayloadModel,
    RecordReferenceValue,
    parse_memory_record,
)
from memory_service.core.relation_registry import (
    DEFAULT_EVENT_KIND_REGISTRY,
    DEFAULT_RELATION_REGISTRY,
    EndpointFamily,
    EventKindRegistrySnapshot,
    EventKindResolution,
    RelationRegistrySnapshot,
    RelationResolution,
    ResolutionState,
)


@dataclass(frozen=True)
class TypedRecordValidation:
    """Validated payload plus registry outcome; it never performs a graph write."""

    payload: PayloadModel
    predicate_resolution: RelationResolution | None
    event_kind_resolution: EventKindResolution | None

    @property
    def approved_predicate_for_projection(self) -> bool:
        return (
            self.predicate_resolution is not None
            and self.predicate_resolution.state == ResolutionState.RESOLVED
        )

    @property
    def approved_event_kind_for_projection(self) -> bool:
        return (
            self.event_kind_resolution is not None
            and self.event_kind_resolution.state == ResolutionState.RESOLVED
        )


def validate_memory_record_candidate(
    record: MemoryRecord,
    *,
    extraction_registry_version: str,
    extraction_event_kind_registry_version: str | None = None,
    relation_registry: RelationRegistrySnapshot = DEFAULT_RELATION_REGISTRY,
    event_kind_registry: EventKindRegistrySnapshot = DEFAULT_EVENT_KIND_REGISTRY,
) -> TypedRecordValidation:
    """Validate a candidate and hold unknown/stale predicates without inventing edges."""
    return validate_typed_payload(
        parse_memory_record(record),
        extraction_registry_version=extraction_registry_version,
        extraction_event_kind_registry_version=extraction_event_kind_registry_version,
        relation_registry=relation_registry,
        event_kind_registry=event_kind_registry,
    )


def validate_typed_payload(
    payload: PayloadModel,
    *,
    extraction_registry_version: str,
    extraction_event_kind_registry_version: str | None = None,
    relation_registry: RelationRegistrySnapshot = DEFAULT_RELATION_REGISTRY,
    event_kind_registry: EventKindRegistrySnapshot = DEFAULT_EVENT_KIND_REGISTRY,
) -> TypedRecordValidation:
    """Resolve registry labels for an already parsed payload before or after persistence."""
    if isinstance(payload, EventPayload):
        if extraction_event_kind_registry_version is None:
            event_resolution = EventKindResolution(
                requested_label=payload.event_kind,
                registry_version=event_kind_registry.registry_version,
                state=ResolutionState.PENDING,
                reason="missing_event_kind_registry_version_requires_revalidation",
            )
            return TypedRecordValidation(
                payload=payload,
                predicate_resolution=None,
                event_kind_resolution=event_resolution,
            )
        event_resolution = event_kind_registry.resolve_extraction_candidate(
            payload.event_kind,
            extraction_registry_version=extraction_event_kind_registry_version,
        )
        return TypedRecordValidation(
            payload=payload,
            predicate_resolution=None,
            event_kind_resolution=event_resolution,
        )
    if not isinstance(payload, FactClaimPayload):
        return TypedRecordValidation(
            payload=payload, predicate_resolution=None, event_kind_resolution=None
        )

    frame = payload.proposition
    arguments_by_role = {argument.role: argument.value for argument in frame.arguments}
    if len(arguments_by_role) != len(frame.arguments):
        rejected = RelationResolution(
            requested_label=frame.predicate_text,
            registry_version=relation_registry.registry_version,
            state=ResolutionState.REJECTED,
            reason="ambiguous_duplicate_relation_role",
        )
        return TypedRecordValidation(
            payload=payload, predicate_resolution=rejected, event_kind_resolution=None
        )

    initial = relation_registry.resolve_extraction_candidate(
        frame.predicate_text,
        extraction_registry_version=extraction_registry_version,
    )
    if initial.state != ResolutionState.RESOLVED or initial.predicate_id is None:
        return TypedRecordValidation(
            payload=payload, predicate_resolution=initial, event_kind_resolution=None
        )

    definition = next(
        relation
        for relation in relation_registry.relations
        if relation.predicate_id == initial.predicate_id
    )
    source = arguments_by_role.get(definition.source_role)
    target = arguments_by_role.get(definition.target_role)
    if source is None or target is None:
        missing = definition.source_role if source is None else definition.target_role
        pending = RelationResolution(
            requested_label=frame.predicate_text,
            registry_version=relation_registry.registry_version,
            state=ResolutionState.PENDING,
            reason=f"required_relation_role_missing:{missing}",
        )
        return TypedRecordValidation(
            payload=payload, predicate_resolution=pending, event_kind_resolution=None
        )

    resolved = relation_registry.resolve_extraction_candidate(
        frame.predicate_text,
        extraction_registry_version=extraction_registry_version,
        source_family=_endpoint_family(source),
        target_family=_endpoint_family(target),
    )
    return TypedRecordValidation(
        payload=payload, predicate_resolution=resolved, event_kind_resolution=None
    )


def _endpoint_family(value: object) -> EndpointFamily:
    if isinstance(value, (EntityMentionValue, EntityReferenceValue)):
        return EndpointFamily.ENTITY
    if isinstance(value, LiteralValue):
        return EndpointFamily.LITERAL
    if isinstance(value, RecordReferenceValue):
        return EndpointFamily.MEMORY_RECORD
    if getattr(value, "kind", None) == ArgumentKind.UNKNOWN:
        return EndpointFamily.UNKNOWN
    return EndpointFamily.UNKNOWN
