"""Versioned inputs and review-only outputs for a graph-local identity correction."""

from enum import StrEnum
from typing import Literal, Protocol

from pydantic import Field, NonNegativeInt, model_validator

from memory_service.core.contracts import ContractModel, LifecycleState, NonEmpty, ValidTime
from memory_service.core.entity_resolution.identity_evidence import IdentityAnchor
from memory_service.core.entity_resolution.models import Identifier, ScopedGraph


class ReferenceKind(StrEnum):
    ROLE = "record_role"
    ALIAS = "alias"
    IDENTIFIER = "identifier"


class ViewKind(StrEnum):
    SEMANTIC = "semantic_projection"
    DIRECTORY = "graph_directory"
    LEXICAL = "lexical_index"
    VECTOR = "vector_index"
    CACHE = "retrieval_cache"
    SUMMARY = "summary"


class Disposition(StrEnum):
    KEEP = "keep"
    MOVE = "move"
    UNRESOLVED = "unresolved"


class PreviewStatus(StrEnum):
    REVIEWABLE = "ready_for_review"
    HELD = "held"
    STALE = "stale"
    CONFLICT = "conflict"


class CorrectionIntent(ContractModel):
    request_key: NonEmpty = Field(max_length=255)
    entity_id: NonEmpty = Field(max_length=255)
    reason: NonEmpty = Field(max_length=1000, repr=False)
    existing_destination: NonEmpty | None = Field(default=None, max_length=255)
    proposed_identifier: Identifier | None = Field(default=None, repr=False)
    proposed_entity_type: NonEmpty | None = Field(default=None, max_length=255)
    compensates: NonEmpty | None = Field(default=None, max_length=255)

    @model_validator(mode="after")
    def validate_destination(self) -> "CorrectionIntent":
        if self.existing_destination is not None:
            if (
                self.existing_destination == self.entity_id
                or self.proposed_identifier is not None
                or self.proposed_entity_type is not None
            ):
                raise ValueError("an existing split destination must be a different entity")
        elif (
            self.compensates is not None
            or self.proposed_identifier is None
            or self.proposed_entity_type is None
        ):
            raise ValueError("a proposed identity requires a type and a stable identifier")
        return self


class ReferenceKey(ContractModel):
    kind: ReferenceKind
    owner_id: NonEmpty
    # A path identifies one occurrence in the typed record, including repeated roles.
    path: tuple[NonEmpty | NonNegativeInt, ...] = Field(min_length=1, max_length=24)


class IdentityReference(ContractModel):
    target: ScopedGraph
    key: ReferenceKey
    version: NonEmpty
    entity_id: NonEmpty
    lifecycle: LifecycleState
    suppressed: bool = False
    original_evidence: IdentityAnchor | None = Field(default=None, repr=False)
    valid_time: ValidTime | None = None


class EntityRevision(ContractModel):
    target: ScopedGraph
    entity_id: NonEmpty
    version: NonEmpty
    entity_type: NonEmpty
    lifecycle: LifecycleState
    suppressed: bool = False


class SourceRevision(ContractModel):
    source_id: NonEmpty
    version: NonEmpty
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    lifecycle: LifecycleState
    suppressed: bool = False


class ViewObject(ContractModel):
    object_id: NonEmpty
    version: NonEmpty


class ViewImpact(ContractModel):
    target: ScopedGraph
    view: ViewKind
    state: Literal["enumerated", "disabled", "unknown"]
    version: NonEmpty
    objects: tuple[ViewObject, ...] = ()


class CorrectionStamp(ContractModel):
    restore_epoch: NonEmpty
    lifecycle_version: NonEmpty
    reference_inventory_version: NonEmpty
    identifier_inventory_version: NonEmpty
    schema_version: NonEmpty
    registry_version: NonEmpty


class PriorMove(ContractModel):
    reference: ReferenceKey
    assigned_version: NonEmpty


class PriorCorrection(ContractModel):
    correction_id: NonEmpty
    from_entity: NonEmpty
    to_entity: NonEmpty
    moves: tuple[PriorMove, ...] = Field(min_length=1)


class CorrectionSnapshot(ContractModel):
    target: ScopedGraph
    generation: NonNegativeInt
    stamp: CorrectionStamp
    original: EntityRevision
    destination: EntityRevision | None = None
    # Certified absence must come from the authoritative namespace inventory.
    free_identifier: Identifier | None = Field(default=None, repr=False)
    inventory_complete: bool
    references: tuple[IdentityReference, ...]
    sources: tuple[SourceRevision, ...]
    views: tuple[ViewImpact, ...]
    prior: PriorCorrection | None = None

    def bounded_size(self) -> int:
        return (
            len(self.references)
            + len(self.sources)
            + len(self.views)
            + sum(len(view.objects) for view in self.views)
            + (len(self.prior.moves) if self.prior else 0)
        )


class CorrectionRead(ContractModel):
    target: ScopedGraph
    generation: NonNegativeInt | None
    snapshot: CorrectionSnapshot | None = None
    issue: NonEmpty | None = None


class CorrectionCatalog(Protocol):
    def read(
        self, target: ScopedGraph, intent: CorrectionIntent, *, limit: int, timeout: float
    ) -> CorrectionRead: ...


class ReferenceReview(ContractModel):
    reference: ReferenceKey
    expected_version: NonEmpty
    disposition: Disposition
    proof: IdentityAnchor | None = Field(default=None, repr=False)


class CorrectionReview(ContractModel):
    reviewer_id: NonEmpty
    version: NonEmpty
    intent_digest: NonEmpty
    snapshot_digest: NonEmpty
    original_identity: IdentityAnchor = Field(repr=False)
    destination_identity: IdentityAnchor = Field(repr=False)
    decisions: tuple[ReferenceReview, ...]


class ReferenceChange(ContractModel):
    before: IdentityReference
    disposition: Disposition
    reason: NonEmpty
    proposed_entity_id: NonEmpty | None
    proposed_binding_version: NonEmpty | None = None
    proof: IdentityAnchor | None = Field(default=None, repr=False)


class CorrectionKey(ContractModel):
    operation_id: NonEmpty
    intent_digest: NonEmpty


class CorrectionReadSet(ContractModel):
    original: EntityRevision
    destination: EntityRevision | None
    expected_free_identifier: Identifier | None = Field(repr=False)
    source_versions: tuple[SourceRevision, ...] = Field(repr=False)
    authorization_versions: tuple[tuple[NonEmpty, NonEmpty], ...] = Field(repr=False)
    prior: PriorCorrection | None = None


class ViewRepair(ContractModel):
    view: ViewKind
    action: Literal[
        "reproject", "refresh_directory", "reindex", "invalidate", "rebuild_from_source"
    ]
    expected_view_version: NonEmpty
    objects: tuple[ViewObject, ...]


class CorrectionPreview(ContractModel):
    target: ScopedGraph
    key: CorrectionKey
    status: PreviewStatus
    reason: NonEmpty
    generation: NonNegativeInt | None = None
    stamp: CorrectionStamp | None = None
    read_set: CorrectionReadSet | None = Field(default=None, repr=False)
    snapshot_digest: NonEmpty | None = None
    approval_digest: NonEmpty | None = None
    correction_reason: NonEmpty | None = Field(default=None, repr=False)
    review: CorrectionReview | None = Field(default=None, repr=False)
    destination_id: NonEmpty | None = None
    changes: tuple[ReferenceChange, ...] = ()
    affected_views: tuple[ViewImpact, ...] = ()
    view_repairs: tuple[ViewRepair, ...] = ()
    requires_withholding: bool = False
