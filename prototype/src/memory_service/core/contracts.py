"""Shared typed contracts for authorized memory operations.

These types describe trusted application state and durable record envelopes. They
do not authenticate callers, decide policy, or perform graph operations.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    StrictBool,
    StrictInt,
    StrictStr,
    StringConstraints,
    field_serializer,
    field_validator,
    model_validator,
)

NonEmpty = Annotated[str, StringConstraints(min_length=1, strip_whitespace=True)]
Confidence = Annotated[float, Field(ge=0.0, le=1.0)]
type JsonScalar = StrictStr | StrictInt | FiniteFloat | StrictBool | None
type JsonValue = JsonScalar | list[JsonValue] | dict[str, JsonValue]


class FrozenDict(dict[str, Any]):
    """A JSON-serializable dictionary that rejects ordinary in-place edits."""

    def __init__(self, values: dict[str, Any]) -> None:
        dict.__init__(self, values)

    @staticmethod
    def _reject_mutation(*args: Any, **kwargs: Any) -> None:
        raise TypeError("contract JSON data is immutable")

    __setitem__ = _reject_mutation
    __delitem__ = _reject_mutation
    clear = _reject_mutation
    pop = _reject_mutation
    popitem = _reject_mutation
    setdefault = _reject_mutation
    update = _reject_mutation
    __ior__ = _reject_mutation


class FrozenList(list[Any]):
    """A JSON-serializable list that rejects ordinary in-place edits."""

    def __init__(self, values: list[Any]) -> None:
        list.__init__(self, values)

    @staticmethod
    def _reject_mutation(*args: Any, **kwargs: Any) -> None:
        raise TypeError("contract JSON data is immutable")

    __setitem__ = _reject_mutation
    __delitem__ = _reject_mutation
    __iadd__ = _reject_mutation
    __imul__ = _reject_mutation
    append = _reject_mutation
    clear = _reject_mutation
    extend = _reject_mutation
    insert = _reject_mutation
    pop = _reject_mutation
    remove = _reject_mutation
    reverse = _reject_mutation
    sort = _reject_mutation


def _freeze_nested(value: Any) -> Any:
    if isinstance(value, dict):
        return FrozenDict({key: _freeze_nested(item) for key, item in value.items()})
    if isinstance(value, list):
        return FrozenList([_freeze_nested(item) for item in value])
    if isinstance(value, tuple):
        return tuple(_freeze_nested(item) for item in value)
    if isinstance(value, set):
        return frozenset(_freeze_nested(item) for item in value)
    return value


def _thaw_json(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _thaw_json(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_thaw_json(item) for item in value]
    return value


class ContractModel(BaseModel):
    """Reject unknown contract fields while allowing explicit extension objects."""

    model_config = ConfigDict(extra="forbid", frozen=True, validate_assignment=True)

    @model_validator(mode="after")
    def freeze_nested_values(self) -> ContractModel:
        for field_name, value in self.__dict__.items():
            object.__setattr__(self, field_name, _freeze_nested(value))
        return self


class Operation(StrEnum):
    """Capabilities checked by the authorization policy."""

    DIRECTORY_SEARCH = "directory.search"
    RECORD_READ = "record.read"
    GRAPH_TRAVERSE = "graph.traverse"
    MEMORY_WRITE = "memory.write"
    ARCHIVE = "memory.archive"
    RESTORE = "memory.restore"
    ROLLBACK = "memory.rollback"
    DELETE = "memory.delete"
    GRANT = "scope.grant"
    REVOKE = "scope.revoke"
    BULK_LIST = "memory.bulk_list"
    EXPORT = "memory.export"
    AUDIT_READ = "audit.read"


class AuthorizationOutcome(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    INDETERMINATE = "indeterminate"


class PrincipalContext(ContractModel):
    """Verified principal and registered client identities from a trusted boundary."""

    principal_id: NonEmpty
    client_id: NonEmpty
    issuer: NonEmpty
    tenant_id: NonEmpty | None = None
    delegated_by_principal_id: NonEmpty | None = None
    delegation_id: NonEmpty | None = None
    delegation_expires_at: datetime | None = None

    @field_validator("delegation_expires_at")
    @classmethod
    def delegation_time_is_aware(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.utcoffset() is None:
            raise ValueError("delegation expiry must include a timezone")
        return value

    @model_validator(mode="after")
    def delegation_fields_are_consistent(self) -> PrincipalContext:
        delegation_values = (
            self.delegated_by_principal_id,
            self.delegation_id,
            self.delegation_expires_at,
        )
        if any(value is not None for value in delegation_values) and not all(
            value is not None for value in delegation_values
        ):
            raise ValueError("delegation identity, ID, and expiry must be supplied together")
        return self


class EffectiveAccess(ContractModel):
    """Server-computed access result; never populate this from query arguments."""

    outcome: AuthorizationOutcome
    principal: PrincipalContext | None
    operation: Operation
    allowed_scope_ids: frozenset[NonEmpty] = frozenset()
    policy_version: NonEmpty | None = None
    grant_epoch: NonEmpty | None = None
    evaluated_at: datetime
    reason_code: NonEmpty

    @field_validator("evaluated_at")
    @classmethod
    def evaluated_time_is_aware(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError("evaluated_at must include a timezone")
        return value

    @model_validator(mode="after")
    def allow_requires_verified_context_and_policy(self) -> EffectiveAccess:
        if self.outcome == AuthorizationOutcome.ALLOW:
            if self.principal is None or not self.policy_version or not self.grant_epoch:
                raise ValueError("allow requires verified principal and policy/grant versions")
            if not self.allowed_scope_ids:
                raise ValueError("allow requires at least one server-authorized scope")
        elif self.allowed_scope_ids:
            raise ValueError("deny/indeterminate decisions cannot carry usable scopes")
        return self

    def permits(self, operation: Operation, scope_id: str) -> bool:
        """Return true only for an explicit allow matching both operation and scope."""
        return (
            self.outcome == AuthorizationOutcome.ALLOW
            and self.operation == operation
            and scope_id in self.allowed_scope_ids
        )


class CallerContext(ContractModel):
    """One operation's trusted caller identity and matching policy evaluation."""

    request_id: NonEmpty
    principal: PrincipalContext | None
    access: EffectiveAccess

    @model_validator(mode="after")
    def identity_matches_policy_evaluation(self) -> CallerContext:
        if self.access.principal != self.principal:
            raise ValueError("caller identity must match the identity evaluated by policy")
        return self


class Provenance(ContractModel):
    kind: NonEmpty
    actor_id: NonEmpty | None = None
    client_id: NonEmpty | None = None
    conversation_id: NonEmpty | None = None
    turn_id: NonEmpty | None = None
    source_system: NonEmpty | None = None
    details: dict[str, JsonValue] = Field(default_factory=dict)

    @field_serializer("details")
    def serialize_details(self, value: dict[str, JsonValue]) -> dict[str, JsonValue]:
        return _thaw_json(value)


class ContentDigest(ContractModel):
    algorithm: Literal["sha256"]
    value: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class Locator(ContractModel):
    """Extensible, source-relative pointer such as a span, row/cell, or page region."""

    kind: NonEmpty
    coordinates: dict[str, JsonValue] = Field(default_factory=dict)
    original_label: str | None = None

    @field_serializer("coordinates")
    def serialize_coordinates(self, value: dict[str, JsonValue]) -> dict[str, JsonValue]:
        return _thaw_json(value)


class SourceItem(ContractModel):
    """Immutable original input envelope; interpretations never replace its payload."""

    source_id: NonEmpty
    scope_id: NonEmpty
    payload: JsonValue = None
    payload_ref: NonEmpty | None = None
    declared_media_type: NonEmpty = "unknown"
    recorded_at: datetime
    provenance: Provenance
    content_digest: ContentDigest | None = None
    source_metadata: dict[str, JsonValue] = Field(default_factory=dict)
    parent_source_id: NonEmpty | None = None
    container_locator: Locator | None = None
    supersedes_source_id: NonEmpty | None = None

    @field_serializer("payload", "source_metadata")
    def serialize_source_json(self, value: Any) -> Any:
        return _thaw_json(value)

    @field_validator("recorded_at")
    @classmethod
    def recorded_time_is_aware(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError("recorded_at must include a timezone")
        return value

    @model_validator(mode="after")
    def exactly_one_payload_location(self) -> SourceItem:
        has_inline = "payload" in self.model_fields_set
        has_reference = self.payload_ref is not None
        if has_inline == has_reference:
            raise ValueError("provide exactly one of payload or payload_ref")
        if self.payload_ref is not None and self.payload_ref.strip() == "":
            raise ValueError("payload_ref cannot be empty")
        return self


class ProcessingState(StrEnum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    FAILED = "failed"
    UNSUPPORTED = "unsupported"
    RUNNING = "running"


class ProcessingRun(ContractModel):
    """One append-only parser/extractor attempt for a source item."""

    run_id: NonEmpty
    source_id: NonEmpty
    tool_name: NonEmpty
    tool_version: NonEmpty
    configuration_version: NonEmpty
    started_at: datetime
    finished_at: datetime | None = None
    status: ProcessingState
    warnings: tuple[str, ...] = ()
    output_ids: tuple[NonEmpty, ...] = ()

    @field_validator("started_at", "finished_at")
    @classmethod
    def run_times_are_aware(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.utcoffset() is None:
            raise ValueError("processing timestamps must include a timezone")
        return value

    @model_validator(mode="after")
    def finish_cannot_precede_start(self) -> ProcessingRun:
        if self.finished_at is not None and self.finished_at < self.started_at:
            raise ValueError("finished_at cannot precede started_at")
        if self.status == ProcessingState.RUNNING and self.finished_at is not None:
            raise ValueError("a running processing record cannot have finished_at")
        if self.status != ProcessingState.RUNNING and self.finished_at is None:
            raise ValueError("a completed processing attempt requires finished_at")
        return self


class IntakeState(StrEnum):
    RECEIVED = "received"
    PROCESSING = "processing"
    RETRYABLE = "retryable"
    COMPLETE = "complete"
    COMPLETE_EMPTY = "complete_empty"
    PARTIAL_WITH_ERRORS = "partial_with_errors"
    REJECTED = "rejected"
    FAILED_FINAL = "failed_final"


class IntakeReceipt(ContractModel):
    """Durable request receipt; distinct from an individual parser/extractor attempt."""

    intake_id: NonEmpty
    source_id: NonEmpty
    processing_run_id: NonEmpty
    scope_id: NonEmpty
    request_fingerprint: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    status: IntakeState = IntakeState.RECEIVED
    received_at: datetime
    status_updated_at: datetime

    @field_validator("received_at", "status_updated_at")
    @classmethod
    def intake_times_are_aware(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError("intake timestamps must include a timezone")
        return value

    @model_validator(mode="after")
    def receipt_starts_in_received_state(self) -> IntakeReceipt:
        if self.status == IntakeState.RECEIVED and self.status_updated_at < self.received_at:
            raise ValueError("received status cannot predate the intake receipt")
        return self

    def transition(self, target: IntakeState, *, at: datetime) -> IntakeReceipt:
        allowed = {
            IntakeState.RECEIVED: {
                IntakeState.PROCESSING,
                IntakeState.REJECTED,
                IntakeState.FAILED_FINAL,
            },
            IntakeState.PROCESSING: {
                IntakeState.RETRYABLE,
                IntakeState.COMPLETE,
                IntakeState.COMPLETE_EMPTY,
                IntakeState.PARTIAL_WITH_ERRORS,
                IntakeState.REJECTED,
                IntakeState.FAILED_FINAL,
            },
            IntakeState.RETRYABLE: {
                IntakeState.PROCESSING,
                IntakeState.REJECTED,
                IntakeState.FAILED_FINAL,
            },
            IntakeState.COMPLETE: set(),
            IntakeState.COMPLETE_EMPTY: set(),
            IntakeState.PARTIAL_WITH_ERRORS: set(),
            IntakeState.REJECTED: set(),
            IntakeState.FAILED_FINAL: set(),
        }
        if target not in allowed[self.status]:
            raise ValueError(f"invalid intake state transition: {self.status} -> {target}")
        if at.utcoffset() is None or at < self.status_updated_at:
            raise ValueError("intake status time must be aware and cannot move backward")
        return self.model_copy(update={"status": target, "status_updated_at": at})


class InterpretationKind(StrEnum):
    DIRECT = "direct"
    DERIVED = "derived"


class ValidationState(StrEnum):
    CANDIDATE = "candidate"
    VALIDATED = "validated"
    NEEDS_REVIEW = "needs_review"
    REJECTED = "rejected"


class LifecycleState(StrEnum):
    ACTIVE = "ACTIVE"
    ARCHIVED = "ARCHIVED"
    DELETE_PENDING = "DELETE_PENDING"
    DELETED = "DELETED"


class TimePrecision(StrEnum):
    EXACT = "exact"
    APPROXIMATE = "approximate"
    OPEN = "open"
    UNKNOWN = "unknown"


class ValidTime(ContractModel):
    start: datetime | None = None
    end: datetime | None = None
    precision: TimePrecision

    @field_validator("start", "end")
    @classmethod
    def valid_time_is_aware(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.utcoffset() is None:
            raise ValueError("valid-time boundaries must include a timezone")
        return value

    @model_validator(mode="after")
    def boundaries_are_consistent(self) -> ValidTime:
        if self.start is not None and self.end is not None and self.end < self.start:
            raise ValueError("valid-time end cannot precede start")
        if self.precision == TimePrecision.UNKNOWN and (
            self.start is not None or self.end is not None
        ):
            raise ValueError("unknown valid time cannot contain guessed boundaries")
        if self.precision == TimePrecision.EXACT and self.start is None:
            raise ValueError("exact valid time requires a start")
        return self


class EvidenceRef(ContractModel):
    source_id: NonEmpty
    memory_id: NonEmpty | None = None
    locator: Locator | None = None


class MemoryRecord(ContractModel):
    """Approved common wrapper; type-specific semantic payload is defined in M3."""

    memory_id: NonEmpty
    record_type: NonEmpty
    schema_version: NonEmpty
    payload: dict[str, JsonValue] | list[JsonValue] | JsonScalar
    source_refs: tuple[EvidenceRef, ...] = Field(min_length=1)
    interpretation_kind: InterpretationKind
    recorded_at: datetime
    valid_time: ValidTime
    validation_state: ValidationState
    confidence: Confidence | None = None
    lifecycle_state: LifecycleState
    scope_id: NonEmpty

    @field_serializer("payload")
    def serialize_memory_payload(self, value: Any) -> Any:
        return _thaw_json(value)

    @field_validator("recorded_at")
    @classmethod
    def memory_recorded_time_is_aware(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError("recorded_at must include a timezone")
        return value


class EntityKey(ContractModel):
    entity_id: NonEmpty | None = None
    canonical_name: NonEmpty
    aliases: tuple[NonEmpty, ...] = ()


class GraphDirectoryEntry(ContractModel):
    """Routing metadata only; never authoritative evidence or an authorization grant."""

    graph_id: NonEmpty
    scope_id: NonEmpty
    topic_label: NonEmpty
    summary: str = ""
    key_entities: tuple[EntityKey, ...] = ()
    relation_labels: tuple[NonEmpty, ...] = ()
    topic_labels: tuple[NonEmpty, ...] = ()
    time_coverage: ValidTime
    lifecycle_state: LifecycleState
    generation: Annotated[int, Field(ge=0)]
    updated_at: datetime

    @field_validator("updated_at")
    @classmethod
    def directory_timestamp_is_aware(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError("updated_at must include a timezone")
        return value


class PolicyDecision(ContractModel):
    outcome: AuthorizationOutcome
    operation: Operation
    scope_id: NonEmpty | None = None
    reason_code: NonEmpty
    policy_version: NonEmpty | None = None


class ValidationResult(ContractModel):
    valid: bool
    code: NonEmpty
    message: NonEmpty
    field_path: str | None = None
    related_ids: tuple[NonEmpty, ...] = ()


class OperationState(StrEnum):
    ACCEPTED = "accepted"
    RUNNING = "running"
    COMPLETE = "complete"
    PARTIAL = "partial"
    FAILED = "failed"
    REJECTED = "rejected"


class OperationStatus(ContractModel):
    request_id: NonEmpty
    state: OperationState
    created_at: datetime
    updated_at: datetime
    result_ids: tuple[NonEmpty, ...] = ()
    reason_code: NonEmpty | None = None

    @field_validator("created_at", "updated_at")
    @classmethod
    def operation_times_are_aware(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError("operation timestamps must include a timezone")
        return value

    @model_validator(mode="after")
    def update_cannot_precede_creation(self) -> OperationStatus:
        if self.updated_at < self.created_at:
            raise ValueError("updated_at cannot precede created_at")
        return self


def directory_entries_for_access(
    entries: tuple[GraphDirectoryEntry, ...], access: EffectiveAccess
) -> tuple[GraphDirectoryEntry, ...]:
    """Filter routing cards by the already-authorized directory-search scopes."""
    if (
        access.outcome != AuthorizationOutcome.ALLOW
        or access.operation != Operation.DIRECTORY_SEARCH
    ):
        return ()
    return tuple(entry for entry in entries if entry.scope_id in access.allowed_scope_ids)


def record_scope_matches_sources(record_scope_id: str, source_scope_ids: tuple[str, ...]) -> bool:
    """Apply the conservative M2 scope rule until an explicit narrowing policy exists.

    A record must match every source scope it derives from. This prevents an
    implicit union of access scopes. A future policy may allow a demonstrably
    narrower scope, but must do so explicitly and with its own tests.
    """
    return bool(source_scope_ids) and all(
        scope_id == record_scope_id for scope_id in source_scope_ids
    )
