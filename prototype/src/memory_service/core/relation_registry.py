"""Immutable relation definitions and fail-closed predicate resolution."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from pydantic import Field, StringConstraints, model_validator

from memory_service.core.contracts import ContractModel, NonEmpty


class EndpointFamily(StrEnum):
    ENTITY = "entity"
    LITERAL = "literal"
    MEMORY_RECORD = "memory_record"
    UNKNOWN = "unknown"


class TemporalBehavior(StrEnum):
    TIME_INDEPENDENT = "time_independent"
    VALID_TIME = "valid_time"
    EVENT_TIME = "event_time"
    UNSPECIFIED = "unspecified"


class RelationStatus(StrEnum):
    ACTIVE = "active"
    DEPRECATED = "deprecated"


class ResolutionState(StrEnum):
    RESOLVED = "resolved"
    PENDING = "pending"
    REJECTED = "rejected"
    DEPRECATED = "deprecated"


class RelationDefinition(ContractModel):
    """One reviewed predicate definition; never generated directly from model text."""

    predicate_id: NonEmpty
    canonical_name: Annotated[
        str,
        StringConstraints(
            min_length=1,
            pattern=r"^[A-Z][A-Z0-9_]*$",
            strip_whitespace=True,
        ),
    ]
    definition: NonEmpty
    source_role: NonEmpty
    target_role: NonEmpty
    allowed_source_families: tuple[EndpointFamily, ...] = Field(min_length=1)
    allowed_target_families: tuple[EndpointFamily, ...] = Field(min_length=1)
    aliases: tuple[NonEmpty, ...] = ()
    symmetric: bool = False
    single_valued: bool = False
    inverse_predicate_id: NonEmpty | None = None
    allowed_qualifier_kinds: tuple[NonEmpty, ...] = ()
    temporal_behavior: TemporalBehavior
    positive_examples: tuple[NonEmpty, ...] = Field(min_length=1)
    counterexamples: tuple[NonEmpty, ...] = Field(min_length=1)
    status: RelationStatus = RelationStatus.ACTIVE
    decision_reference: NonEmpty


class RelationRegistrySnapshot(ContractModel):
    """One immutable registry version with unambiguous names and aliases."""

    registry_version: NonEmpty
    relations: tuple[RelationDefinition, ...]

    @model_validator(mode="after")
    def entries_are_unambiguous(self) -> RelationRegistrySnapshot:
        ids: set[str] = set()
        canonical_names: set[str] = set()
        alias_to_id: dict[str, str] = {}
        for relation in self.relations:
            if relation.predicate_id in ids:
                raise ValueError(f"duplicate predicate ID {relation.predicate_id!r}")
            ids.add(relation.predicate_id)
            canonical_key = _normalize(relation.canonical_name)
            if canonical_key in canonical_names:
                raise ValueError(f"duplicate canonical relation {relation.canonical_name!r}")
            canonical_names.add(canonical_key)
            for label in (relation.canonical_name, *relation.aliases):
                key = _normalize(label)
                previous_id = alias_to_id.get(key)
                if previous_id is not None and previous_id != relation.predicate_id:
                    raise ValueError(f"relation label {label!r} maps to multiple predicates")
                alias_to_id[key] = relation.predicate_id
        known_ids = ids
        for relation in self.relations:
            if (
                relation.inverse_predicate_id is not None
                and relation.inverse_predicate_id not in known_ids
            ):
                raise ValueError("inverse predicate must reference an entry in the same snapshot")
        return self

    def resolve(
        self,
        label: str,
        *,
        source_family: EndpointFamily | None = None,
        target_family: EndpointFamily | None = None,
    ) -> RelationResolution:
        """Resolve an exact canonical name/approved alias; never infer a synonym."""
        normalized = _normalize(label)
        matches = [
            relation
            for relation in self.relations
            if normalized
            in {
                _normalize(relation.canonical_name),
                *(_normalize(alias) for alias in relation.aliases),
            }
        ]
        if not matches:
            return RelationResolution(
                requested_label=label,
                registry_version=self.registry_version,
                state=ResolutionState.PENDING,
                reason="unknown_predicate_requires_review",
            )
        relation = matches[0]
        if relation.status == RelationStatus.DEPRECATED:
            return RelationResolution(
                requested_label=label,
                registry_version=self.registry_version,
                state=ResolutionState.DEPRECATED,
                predicate_id=relation.predicate_id,
                canonical_name=relation.canonical_name,
                reason="deprecated_predicate_not_allowed_for_new_projection",
            )
        if source_family is not None and source_family not in relation.allowed_source_families:
            return RelationResolution(
                requested_label=label,
                registry_version=self.registry_version,
                state=ResolutionState.REJECTED,
                predicate_id=relation.predicate_id,
                canonical_name=relation.canonical_name,
                reason="source_endpoint_family_not_allowed",
            )
        if target_family is not None and target_family not in relation.allowed_target_families:
            return RelationResolution(
                requested_label=label,
                registry_version=self.registry_version,
                state=ResolutionState.REJECTED,
                predicate_id=relation.predicate_id,
                canonical_name=relation.canonical_name,
                reason="target_endpoint_family_not_allowed",
            )
        return RelationResolution(
            requested_label=label,
            registry_version=self.registry_version,
            state=ResolutionState.RESOLVED,
            predicate_id=relation.predicate_id,
            canonical_name=relation.canonical_name,
            reason="canonical_or_approved_alias",
        )

    def resolve_extraction_candidate(
        self,
        label: str,
        *,
        extraction_registry_version: str,
        source_family: EndpointFamily | None = None,
        target_family: EndpointFamily | None = None,
    ) -> RelationResolution:
        """Hold candidates produced under a stale registry snapshot for revalidation."""
        if extraction_registry_version != self.registry_version:
            return RelationResolution(
                requested_label=label,
                registry_version=self.registry_version,
                state=ResolutionState.PENDING,
                reason="stale_registry_version_requires_revalidation",
            )
        return self.resolve(
            label,
            source_family=source_family,
            target_family=target_family,
        )


class EventKindStatus(StrEnum):
    ACTIVE = "active"
    DEPRECATED = "deprecated"


class EventKindDefinition(ContractModel):
    """Reviewed event type; an extractor string alone cannot create one."""

    event_kind_id: NonEmpty
    canonical_name: Annotated[
        str,
        StringConstraints(
            min_length=1,
            pattern=r"^[A-Z][A-Z0-9_]*$",
            strip_whitespace=True,
        ),
    ]
    definition: NonEmpty
    aliases: tuple[NonEmpty, ...] = ()
    status: EventKindStatus = EventKindStatus.ACTIVE
    decision_reference: NonEmpty


class EventKindResolution(ContractModel):
    requested_label: NonEmpty
    registry_version: NonEmpty
    state: ResolutionState
    event_kind_id: NonEmpty | None = None
    canonical_name: NonEmpty | None = None
    reason: NonEmpty

    @model_validator(mode="after")
    def resolved_states_require_canonical_identity(self) -> EventKindResolution:
        has_identity = self.event_kind_id is not None and self.canonical_name is not None
        if (
            self.state in {ResolutionState.RESOLVED, ResolutionState.DEPRECATED}
            and not has_identity
        ):
            raise ValueError("resolved/deprecated event kinds require canonical identity")
        if self.state == ResolutionState.PENDING and has_identity:
            raise ValueError("pending event kinds cannot claim canonical identity")
        return self


class EventKindRegistrySnapshot(ContractModel):
    """Immutable, separately versioned vocabulary for event instance types."""

    registry_version: NonEmpty
    event_kinds: tuple[EventKindDefinition, ...]

    @model_validator(mode="after")
    def entries_are_unambiguous(self) -> EventKindRegistrySnapshot:
        ids: set[str] = set()
        labels: dict[str, str] = {}
        for item in self.event_kinds:
            if item.event_kind_id in ids:
                raise ValueError(f"duplicate event kind ID {item.event_kind_id!r}")
            ids.add(item.event_kind_id)
            for label in (item.canonical_name, *item.aliases):
                key = _normalize(label)
                previous = labels.get(key)
                if previous is not None and previous != item.event_kind_id:
                    raise ValueError(f"event kind label {label!r} maps to multiple entries")
                labels[key] = item.event_kind_id
        return self

    def resolve_extraction_candidate(
        self, label: str, *, extraction_registry_version: str
    ) -> EventKindResolution:
        if extraction_registry_version != self.registry_version:
            return EventKindResolution(
                requested_label=label,
                registry_version=self.registry_version,
                state=ResolutionState.PENDING,
                reason="stale_event_kind_registry_requires_revalidation",
            )
        key = _normalize(label)
        item = next(
            (
                entry
                for entry in self.event_kinds
                if key
                in {
                    _normalize(entry.canonical_name),
                    *(_normalize(alias) for alias in entry.aliases),
                }
            ),
            None,
        )
        if item is None:
            return EventKindResolution(
                requested_label=label,
                registry_version=self.registry_version,
                state=ResolutionState.PENDING,
                reason="unknown_event_kind_requires_review",
            )
        if item.status == EventKindStatus.DEPRECATED:
            return EventKindResolution(
                requested_label=label,
                registry_version=self.registry_version,
                state=ResolutionState.DEPRECATED,
                event_kind_id=item.event_kind_id,
                canonical_name=item.canonical_name,
                reason="deprecated_event_kind_not_allowed_for_new_projection",
            )
        return EventKindResolution(
            requested_label=label,
            registry_version=self.registry_version,
            state=ResolutionState.RESOLVED,
            event_kind_id=item.event_kind_id,
            canonical_name=item.canonical_name,
            reason="canonical_or_approved_alias",
        )


class RelationResolution(ContractModel):
    requested_label: NonEmpty
    registry_version: NonEmpty
    state: ResolutionState
    predicate_id: NonEmpty | None = None
    canonical_name: NonEmpty | None = None
    reason: NonEmpty

    @model_validator(mode="after")
    def resolved_states_require_canonical_identity(self) -> RelationResolution:
        has_identity = self.predicate_id is not None and self.canonical_name is not None
        if (
            self.state in {ResolutionState.RESOLVED, ResolutionState.DEPRECATED}
            and not has_identity
        ):
            raise ValueError("resolved/deprecated relation results require canonical identity")
        if self.state == ResolutionState.PENDING and has_identity:
            raise ValueError("pending relation results cannot claim canonical identity")
        return self


class MemoryHistoryLinkKind(StrEnum):
    UPDATES = "UPDATES"
    EXTENDS = "EXTENDS"


class QueryDerivationLinkKind(StrEnum):
    DERIVES = "DERIVES"


def _normalize(label: str) -> str:
    return " ".join(label.strip().casefold().split())


DEFAULT_RELATION_REGISTRY = RelationRegistrySnapshot(
    registry_version="1.0.0",
    relations=(
        RelationDefinition(
            predicate_id="rel:works_on",
            canonical_name="WORKS_ON",
            definition="An entity works on a project, task, or work area.",
            source_role="subject",
            target_role="object",
            allowed_source_families=(EndpointFamily.ENTITY,),
            allowed_target_families=(EndpointFamily.ENTITY,),
            aliases=("works on",),
            allowed_qualifier_kinds=("valid_time", "context"),
            temporal_behavior=TemporalBehavior.VALID_TIME,
            positive_examples=("Raihan works on Project Atlas.",),
            counterexamples=("Raihan mentioned Project Atlas.",),
            decision_reference=(
                "06_main_architecture.md; 22_extraction_schema_interface_proposal.md"
            ),
        ),
        RelationDefinition(
            predicate_id="rel:uses",
            canonical_name="USES",
            definition="An entity or project uses a tool, technology, resource, or method.",
            source_role="subject",
            target_role="object",
            allowed_source_families=(EndpointFamily.ENTITY,),
            allowed_target_families=(EndpointFamily.ENTITY,),
            aliases=("uses",),
            allowed_qualifier_kinds=("valid_time", "context"),
            temporal_behavior=TemporalBehavior.VALID_TIME,
            positive_examples=("Project Atlas uses Python.",),
            counterexamples=("Project Atlas is compared with Python.",),
            decision_reference=(
                "06_main_architecture.md; 22_extraction_schema_interface_proposal.md"
            ),
        ),
        RelationDefinition(
            predicate_id="rel:friend_of",
            canonical_name="FRIEND_OF",
            definition="One person is described as a friend of another person.",
            source_role="subject",
            target_role="object",
            allowed_source_families=(EndpointFamily.ENTITY,),
            allowed_target_families=(EndpointFamily.ENTITY,),
            aliases=("friend of",),
            symmetric=True,
            allowed_qualifier_kinds=("valid_time", "context"),
            temporal_behavior=TemporalBehavior.VALID_TIME,
            positive_examples=("Raihan is a friend of Saadik.",),
            counterexamples=("Raihan met Saadik once.",),
            decision_reference=(
                "06_main_architecture.md; 22_extraction_schema_interface_proposal.md"
            ),
        ),
    ),
)


DEFAULT_EVENT_KIND_REGISTRY = EventKindRegistrySnapshot(
    registry_version="1.0.0",
    event_kinds=(
        EventKindDefinition(
            event_kind_id="event:money_transfer",
            canonical_name="MONEY_TRANSFER",
            definition="A transfer of money between participants.",
            decision_reference="15_event_memory_record_proposal.md",
        ),
        EventKindDefinition(
            event_kind_id="event:meeting",
            canonical_name="MEETING",
            definition="A meeting involving one or more participants.",
            decision_reference="15_event_memory_record_proposal.md",
        ),
        EventKindDefinition(
            event_kind_id="event:migration",
            canonical_name="MIGRATION",
            definition="A migration or move involving an entity or system.",
            decision_reference="15_event_memory_record_proposal.md",
        ),
        EventKindDefinition(
            event_kind_id="event:decision",
            canonical_name="DECISION",
            definition="A decision event or recorded decision occurrence.",
            decision_reference="15_event_memory_record_proposal.md",
        ),
    ),
)
