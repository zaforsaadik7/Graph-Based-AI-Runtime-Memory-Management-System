"""Join M2 record envelopes to M3 schemas and relation-registry checks."""

from __future__ import annotations

from dataclasses import dataclass

from memory_service.core.contracts import MemoryRecord
from memory_service.core.record_schemas import (
    ArgumentKind,
    EntityMentionValue,
    EntityReferenceValue,
    FactClaimPayload,
    LiteralValue,
    PayloadModel,
    RecordReferenceValue,
    parse_memory_record,
)
from memory_service.core.relation_registry import (
    DEFAULT_RELATION_REGISTRY,
    EndpointFamily,
    RelationRegistrySnapshot,
    RelationResolution,
    ResolutionState,
)


@dataclass(frozen=True)
class TypedRecordValidation:
    """Validated payload plus registry outcome; it never performs a graph write."""

    payload: PayloadModel
    predicate_resolution: RelationResolution | None

    @property
    def approved_predicate_for_projection(self) -> bool:
        return (
            self.predicate_resolution is not None
            and self.predicate_resolution.state == ResolutionState.RESOLVED
        )


def validate_memory_record_candidate(
    record: MemoryRecord,
    *,
    extraction_registry_version: str,
    relation_registry: RelationRegistrySnapshot = DEFAULT_RELATION_REGISTRY,
) -> TypedRecordValidation:
    """Validate a candidate and hold unknown/stale predicates without inventing edges."""
    payload = parse_memory_record(record)
    if not isinstance(payload, FactClaimPayload):
        return TypedRecordValidation(payload=payload, predicate_resolution=None)

    frame = payload.proposition
    initial = relation_registry.resolve_extraction_candidate(
        frame.predicate_text,
        extraction_registry_version=extraction_registry_version,
    )
    if initial.state != ResolutionState.RESOLVED or initial.predicate_id is None:
        return TypedRecordValidation(payload=payload, predicate_resolution=initial)

    definition = next(
        relation
        for relation in relation_registry.relations
        if relation.predicate_id == initial.predicate_id
    )
    arguments_by_role = {argument.role: argument.value for argument in frame.arguments}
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
        return TypedRecordValidation(payload=payload, predicate_resolution=pending)

    resolved = relation_registry.resolve_extraction_candidate(
        frame.predicate_text,
        extraction_registry_version=extraction_registry_version,
        source_family=_endpoint_family(source),
        target_family=_endpoint_family(target),
    )
    return TypedRecordValidation(payload=payload, predicate_resolution=resolved)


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
