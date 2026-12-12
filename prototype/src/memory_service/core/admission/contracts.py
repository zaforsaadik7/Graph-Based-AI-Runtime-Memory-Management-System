"""Authority inputs and content-minimal results for preliminary admission."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from memory_service.core.admission.shadow import ShadowEvaluation

from memory_service.core.contracts import (
    CallerContext,
    EffectiveAccess,
    EvidenceRef,
    LifecycleState,
    Locator,
    MemoryRecord,
    Operation,
    PrincipalContext,
)
from memory_service.core.entity_resolution.identity_evidence import MentionReview
from memory_service.core.entity_resolution.models import Mention, ScopedGraph

ADMISSION_PURPOSE = "memory-write-admission"
ADMISSION_POLICY_VERSION = "m9-preliminary-admission.v2"
HISTORY_ADMISSION_POLICY_VERSION = "m9-history-admission.v1"

Disposition = Literal["eligible", "hold", "source_only"]
SourceRole = Literal["user", "imported", "tool", "assistant", "quoted", "summary"]
HistoryAction = Literal[
    "new_record",
    "link_evidence",
    "update_prior",
    "extend_prior",
    "historical_record",
    "disputed_record",
    "hold",
    "source_only",
]
CorroborationKind = Literal[
    "same_origin_duplicate",
    "identical_bytes_unverified_origin",
    "summary_unverified_origin",
    "independent_origin",
]


class AuthorizeAdmission(Protocol):
    def __call__(
        self,
        caller: CallerContext,
        target: ScopedGraph,
        operation: Operation,
        purpose: str,
        *,
        timeout: float,
    ) -> EffectiveAccess: ...


@dataclass(frozen=True)
class LifecycleSubject:
    kind: Literal["source", "graph", "entity", "record"]
    item_id: str


@dataclass(frozen=True)
class LifecycleDecision:
    target: ScopedGraph
    subject: LifecycleSubject
    version: str
    coverage: Literal["complete", "incomplete", "unknown"]
    state: LifecycleState
    readable: bool
    retainable: bool
    suppressed: bool


class LifecyclePolicy(Protocol):
    def __call__(
        self,
        caller: CallerContext,
        target: ScopedGraph,
        subject: LifecycleSubject,
        *,
        timeout: float,
    ) -> LifecycleDecision | None: ...


@dataclass(frozen=True)
class AuthorshipKey:
    scope_id: str
    source_id: str
    source_digest: str
    locator: Locator = field(repr=False)
    selector_version: str


@dataclass(frozen=True)
class AuthorshipDecision:
    key: AuthorshipKey
    role: SourceRole
    version: str
    author: PrincipalContext | None = field(default=None, repr=False)
    source_system: str | None = None
    turn_id: str | None = None


class AuthorshipAuthority(Protocol):
    def __call__(
        self, caller: CallerContext, key: AuthorshipKey, *, timeout: float
    ) -> AuthorshipDecision | None: ...


class PriorRecordAuthorship(Protocol):
    """Read-only authority verifying authorship of a stored record's supporting evidence."""

    def verify_record_authorship(
        self,
        caller: CallerContext,
        target: ScopedGraph,
        record: MemoryRecord,
        evidence: EvidenceRef,
        source_digest: str,
        *,
        timeout: float,
    ) -> AuthorshipDecision | None: ...


class ReviewMentions(Protocol):
    def __call__(
        self,
        caller: CallerContext,
        target: ScopedGraph,
        mentions: tuple[Mention, ...],
        *,
        timeout: float,
    ) -> Mapping[str, MentionReview]: ...


@dataclass(frozen=True)
class HistoryReadSet:
    """Versioned read-set captured during Step 2 for later M10/M15 guarded apply."""

    target: ScopedGraph
    graph_generation: int
    access_versions: tuple[str, str] = field(repr=False)
    lifecycle_versions: tuple[tuple[str, str, str], ...] = field(repr=False)
    registry_versions: tuple[tuple[str, str], ...]
    admission_policy_version: str
    source_digest: str
    snapshot_digest: str
    record_versions: tuple[tuple[str, str], ...] = ()
    source_lineage_versions: tuple[tuple[str, str | None], ...] = ()
    conflict_domain_keys: tuple[str, ...] = ()
    prior_authorship_versions: tuple[tuple[str, str, str], ...] = ()


@dataclass(frozen=True)
class HistoryProposal:
    """Read-only Step 2 history disposition for one eligible candidate."""

    action: HistoryAction
    reason: str
    target_memory_id: str | None = None
    corroboration_kind: CorroborationKind | None = None
    conflict_memory_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class CandidateAdmission:
    extraction_id: str
    candidate_id: str | None
    disposition: Disposition
    reason: str
    authorship: AuthorshipDecision | None = field(default=None, repr=False)
    identities: tuple[str, ...] = ()
    graph_generation: int | None = None
    dependency_ids: tuple[str, ...] = ()
    durable_reference_ids: tuple[str, ...] = ()
    history: HistoryProposal | None = None


@dataclass(frozen=True)
class AdmissionResult:
    status: Literal["eligible", "partial", "hold", "source_only", "complete_empty"]
    reason: str
    target: ScopedGraph
    source_id: str | None = None
    source_digest: str | None = None
    source_coverage: Literal["incomplete", "complete", "complete_empty"] = "incomplete"
    decisions: tuple[CandidateAdmission, ...] = ()
    lifecycle: tuple[LifecycleDecision, ...] = field(default=(), repr=False)
    access_versions: tuple[str, str] | None = field(default=None, repr=False)
    policy_version: str = ADMISSION_POLICY_VERSION
    read_set: HistoryReadSet | None = field(default=None, repr=False)
    shadow: ShadowEvaluation | None = field(default=None, repr=False)
