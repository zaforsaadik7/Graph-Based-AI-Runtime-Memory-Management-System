"""Versioned semantic payloads for the approved prototype record families.

These schemas validate shape and local consistency. They do not prove that a
claim is true, that its evidence supports it, or that an entity was resolved.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    Field,
    TypeAdapter,
    ValidationError,
    model_validator,
)

from memory_service.core.contracts import (
    ContractModel,
    JsonValue,
    Locator,
    MemoryRecord,
    NonEmpty,
    ValidTime,
)

CURRENT_RECORD_SCHEMA_VERSION = "1.0.0"


class RecordType(StrEnum):
    FACT_CLAIM = "fact_claim"
    EVENT = "event"
    PREFERENCE = "preference"
    GOAL_OR_PLAN = "goal_or_plan"
    GENERIC = "generic"


class ArgumentKind(StrEnum):
    ENTITY_MENTION = "entity_mention"
    ENTITY_REFERENCE = "entity_reference"
    LITERAL = "literal"
    RECORD_REFERENCE = "record_reference"
    UNKNOWN = "unknown"


class EntityMentionValue(ContractModel):
    kind: Literal[ArgumentKind.ENTITY_MENTION] = ArgumentKind.ENTITY_MENTION
    text: NonEmpty
    entity_id: NonEmpty | None = None


class EntityReferenceValue(ContractModel):
    kind: Literal[ArgumentKind.ENTITY_REFERENCE] = ArgumentKind.ENTITY_REFERENCE
    entity_id: NonEmpty
    display_text: NonEmpty | None = None


class LiteralValue(ContractModel):
    kind: Literal[ArgumentKind.LITERAL] = ArgumentKind.LITERAL
    value: JsonValue
    value_type: NonEmpty | None = None
    unit: NonEmpty | None = None
    original_text: NonEmpty | None = None


class RecordReferenceValue(ContractModel):
    kind: Literal[ArgumentKind.RECORD_REFERENCE] = ArgumentKind.RECORD_REFERENCE
    record_id: NonEmpty


class UnknownArgumentValue(ContractModel):
    kind: Literal[ArgumentKind.UNKNOWN] = ArgumentKind.UNKNOWN
    original_text: NonEmpty | None = None
    reason: NonEmpty


ArgumentValue = Annotated[
    EntityMentionValue
    | EntityReferenceValue
    | LiteralValue
    | RecordReferenceValue
    | UnknownArgumentValue,
    Field(discriminator="kind"),
]


class NamedArgument(ContractModel):
    role: NonEmpty
    value: ArgumentValue


class FrameKind(StrEnum):
    BINARY_RELATION = "binary_relation"
    NARY_RELATION = "nary_relation"
    RULE = "rule"
    DEFINITION = "definition"
    SEQUENCE = "sequence"
    OTHER = "other"


class QualifierKind(StrEnum):
    EXTRA_DETAIL = "extra_detail"
    TRUTH_SCOPE = "truth_scope"


class Qualifier(ContractModel):
    kind: QualifierKind
    property: NonEmpty
    original_text: NonEmpty
    value: ArgumentValue | None = None


class SemanticFrame(ContractModel):
    kind: FrameKind
    predicate_text: NonEmpty
    arguments: tuple[NamedArgument, ...] = Field(min_length=2)
    qualifiers: tuple[Qualifier, ...] = ()

    @model_validator(mode="after")
    def validate_roles(self) -> SemanticFrame:
        if self.kind == FrameKind.BINARY_RELATION:
            roles = {argument.role for argument in self.arguments}
            if not {"subject", "object"}.issubset(roles):
                raise ValueError("binary relations require subject and object roles")
        if (
            self.kind == FrameKind.NARY_RELATION
            and len({argument.role for argument in self.arguments}) < 3
        ):
            raise ValueError("n-ary relations require at least three distinct named roles")
        return self


class FactualityDegree(StrEnum):
    CERTAIN = "certain"
    PROBABLE = "probable"
    POSSIBLE = "possible"
    UNCOMMITTED = "uncommitted"
    UNKNOWN = "unknown"
    OTHER = "other_unspecified"


class Polarity(StrEnum):
    POSITIVE = "positive"
    NEGATIVE = "negative"
    UNDERSPECIFIED = "underspecified"


class HolderReference(ContractModel):
    kind: Literal["entity_mention", "entity_reference", "source"]
    text: NonEmpty | None = None
    entity_id: NonEmpty | None = None
    source_id: NonEmpty | None = None

    @model_validator(mode="after")
    def fields_match_reference_kind(self) -> HolderReference:
        if self.kind == "entity_mention" and (self.text is None or self.source_id is not None):
            raise ValueError("entity mention holder requires text and cannot carry source_id")
        if self.kind == "entity_reference" and self.entity_id is None:
            raise ValueError("entity reference holder requires entity_id")
        if self.kind == "entity_reference" and self.source_id is not None:
            raise ValueError("entity reference holder cannot carry source_id")
        if self.kind == "source" and (self.source_id is None or self.entity_id is not None):
            raise ValueError("source holder requires source_id and cannot carry entity_id")
        return self


class FactualityAssessment(ContractModel):
    holder_ref: HolderReference
    factuality_degree: FactualityDegree
    polarity: Polarity
    evidence_locator: Locator | None = None


class WorldMode(StrEnum):
    ACTUAL_WORLD = "actual_world"
    INTENDED = "intended"
    HYPOTHETICAL = "hypothetical"
    CONDITIONAL = "conditional"
    COUNTERFACTUAL = "counterfactual"
    UNKNOWN = "unknown"


class DiscourseAct(StrEnum):
    ASSERTION = "assertion"
    QUESTION = "question"
    REQUEST = "request"
    INSTRUCTION = "instruction"
    PROPOSAL = "proposal"
    REPORT = "report"


class ClaimLinkKind(StrEnum):
    REPORTS = "reports"
    BELIEVES = "believes"
    DENIES = "denies"
    ASKS_ABOUT = "asks_about"


class ClaimLink(ContractModel):
    kind: ClaimLinkKind
    target_claim_id: NonEmpty


class FactClaimPayload(ContractModel):
    proposition: SemanticFrame
    factuality_assessments: tuple[FactualityAssessment, ...] = Field(min_length=1)
    world_mode: WorldMode
    discourse_act: DiscourseAct | None = None
    claim_links: tuple[ClaimLink, ...] = ()


class EventRelationKind(StrEnum):
    BEFORE = "before"
    AFTER = "after"
    PART_OF = "part_of"
    CAUSES = "causes"


class EventParticipant(ContractModel):
    role: NonEmpty
    value: ArgumentValue


class EventRelation(ContractModel):
    kind: EventRelationKind
    target_event_id: NonEmpty
    evidence_refs: tuple[NonEmpty, ...] = Field(min_length=1)


class EventPayload(ContractModel):
    event_kind: NonEmpty
    participants: tuple[EventParticipant, ...] = Field(min_length=1)
    occurrence_time: ValidTime
    claim_refs: tuple[NonEmpty, ...] = ()
    location: ArgumentValue | None = None
    attributes: tuple[Qualifier, ...] = ()
    event_relations: tuple[EventRelation, ...] = ()


class PreferencePersistence(StrEnum):
    ONE_TIME = "one_time"
    CONTEXTUAL = "contextual"
    ONGOING = "ongoing"
    UNKNOWN = "unknown"


class PreferencePayload(ContractModel):
    holder_ref: HolderReference
    target: NamedArgument
    preferred_value: ArgumentValue
    context: NonEmpty | None = None
    source_wording: NonEmpty
    persistence: PreferencePersistence


class PlanStatus(StrEnum):
    PROPOSED = "proposed"
    INTENDED = "intended"
    SCHEDULED = "scheduled"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"


class GoalOrPlanPayload(ContractModel):
    owner_ref: HolderReference
    action: NonEmpty
    target: ArgumentValue | None = None
    status: PlanStatus
    timeframe: ValidTime | None = None
    blocker: NonEmpty | None = None
    completion_record_id: NonEmpty | None = None

    @model_validator(mode="after")
    def completed_plan_has_outcome_record(self) -> GoalOrPlanPayload:
        if self.status == PlanStatus.COMPLETED and self.completion_record_id is None:
            raise ValueError("completed plans require a linked completion event or claim record")
        if self.status != PlanStatus.COMPLETED and self.completion_record_id is not None:
            raise ValueError("completion record can only be linked to a completed plan")
        return self


class GenericReason(StrEnum):
    UNSUPPORTED_TYPE = "unsupported_type"
    AMBIGUOUS_SEMANTICS = "ambiguous_semantics"
    PARTIAL_PROCESSING = "partial_processing"
    SOURCE_ONLY = "source_only"
    UNKNOWN = "unknown"


class GenericRecordPayload(ContractModel):
    reason: GenericReason
    candidate_type: NonEmpty | None = None
    interpreted_content: JsonValue = None
    processing_notes: tuple[NonEmpty, ...] = ()


PayloadModel = (
    FactClaimPayload | EventPayload | PreferencePayload | GoalOrPlanPayload | GenericRecordPayload
)

SchemaKey = tuple[str, str]
SchemaRegistry = Mapping[SchemaKey, type[BaseModel]]

DEFAULT_SCHEMA_REGISTRY: SchemaRegistry = MappingProxyType(
    {
        (record_type.value, CURRENT_RECORD_SCHEMA_VERSION): model
        for record_type, model in (
            (RecordType.FACT_CLAIM, FactClaimPayload),
            (RecordType.EVENT, EventPayload),
            (RecordType.PREFERENCE, PreferencePayload),
            (RecordType.GOAL_OR_PLAN, GoalOrPlanPayload),
            (RecordType.GENERIC, GenericRecordPayload),
        )
    }
)


def extend_schema_registry(
    registry: SchemaRegistry,
    record_type: str,
    schema_version: str,
    model: type[BaseModel],
) -> SchemaRegistry:
    """Return a new registry snapshot while retaining every earlier reader."""
    key = (record_type, schema_version)
    if not record_type.strip() or not schema_version.strip():
        raise ValueError("record type and schema version are required")
    if not isinstance(model, type) or not issubclass(model, BaseModel):
        raise TypeError("record schema must be a Pydantic model class")
    if not issubclass(model, ContractModel):
        raise TypeError("record schema must inherit the strict immutable ContractModel")
    if key in registry:
        raise ValueError(f"schema {record_type!r} version {schema_version!r} already exists")
    updated = dict(registry)
    updated[key] = model
    return MappingProxyType(updated)


class SchemaError(ValueError):
    """A record type or schema version is not supported or its payload is invalid."""


def parse_record_payload(
    record_type: str,
    schema_version: str,
    payload: Any,
    *,
    schema_registry: SchemaRegistry = DEFAULT_SCHEMA_REGISTRY,
) -> PayloadModel:
    """Parse using an explicit type/version key; never guess or relabel a version."""
    normalized_type = record_type.strip()
    if not normalized_type:
        raise SchemaError("record type is required")
    schema_model = schema_registry.get((normalized_type, schema_version))
    if schema_model is None:
        if any(known_type == normalized_type for known_type, _ in schema_registry):
            raise SchemaError(f"unsupported {normalized_type!r} schema version {schema_version!r}")
        raise SchemaError(f"unsupported record type {normalized_type!r}")
    try:
        return TypeAdapter(schema_model).validate_python(payload)
    except ValidationError as exc:
        raise SchemaError(f"invalid {normalized_type} payload: {exc}") from exc


def parse_memory_record(
    record: MemoryRecord,
    *,
    schema_registry: SchemaRegistry = DEFAULT_SCHEMA_REGISTRY,
) -> PayloadModel:
    """Validate a common M2 record envelope's payload without writing or mutating it."""
    return parse_record_payload(
        record.record_type,
        record.schema_version,
        record.payload,
        schema_registry=schema_registry,
    )


def json_payload(model: PayloadModel) -> dict[str, Any]:
    """Return a JSON-compatible payload for storage or provider-neutral handoff."""
    return model.model_dump(mode="json")


def registered_record_types(
    schema_registry: SchemaRegistry = DEFAULT_SCHEMA_REGISTRY,
) -> tuple[str, ...]:
    """Expose the active M3 payload type names in deterministic order."""
    return tuple(sorted({record_type for record_type, _ in schema_registry}))
