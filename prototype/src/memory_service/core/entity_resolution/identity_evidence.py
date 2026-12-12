"""Trusted offline evidence and the narrower interface for an optional comparator."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Protocol

from memory_service.core.contracts import CallerContext, Locator, ValidTime
from memory_service.core.entity_resolution.models import (
    Candidate,
    Identifier,
    Mention,
    ScopedGraph,
    SearchAlias,
)
from memory_service.core.neo4j_storage import canonical_json, stable_application_id


@dataclass(frozen=True)
class IdentityAnchor:
    """A reviewed reference to original evidence, issued inside the trusted boundary."""

    target: ScopedGraph
    source_id: str
    sha256: str
    origin_id: str
    locator: Locator
    selector_version: str

    @property
    def evidence_id(self) -> str:
        return stable_application_id(
            "m8-evidence",
            self.target.scope_id,
            self.target.graph_id,
            self.source_id,
            self.sha256,
            canonical_json(self.locator.model_dump(mode="json")),
            self.selector_version,
        )

    def independent_of(self, other: "IdentityAnchor") -> bool:
        return (
            self.origin_id != other.origin_id
            and self.source_id != other.source_id
            and self.sha256 != other.sha256
        )


@dataclass(frozen=True)
class MentionReview:
    """Review of one source role, including an optional date for the name reference."""

    mention_id: str
    anchor: IdentityAnchor
    entity_type: str
    distinct_named_entity: bool = False
    identifier: Identifier | None = None
    reference_time: ValidTime | None = None


@dataclass(frozen=True)
class ReviewedAlias:
    alias: SearchAlias
    anchor: IdentityAnchor


@dataclass(frozen=True)
class CandidateEvidence:
    """Attestations about a candidate for this specific mention and snapshot."""

    entity_id: str
    identifier: IdentityAnchor | None = None
    alias: ReviewedAlias | None = None
    distinguishing: IdentityAnchor | None = None
    contradictions: tuple[IdentityAnchor, ...] = ()


def finding_anchors(findings: Iterable[CandidateEvidence]) -> tuple[IdentityAnchor, ...]:
    return tuple(
        anchor
        for finding in findings
        for anchor in (
            finding.identifier,
            finding.alias.anchor if finding.alias else None,
            finding.distinguishing,
            *finding.contradictions,
        )
        if anchor is not None
    )


IdentityReadGuard = Callable[[tuple[str, ...], tuple[IdentityAnchor, ...]], bool]


@dataclass(frozen=True)
class ReviewRequest:
    review_id: str
    target: ScopedGraph
    generation: int
    mention: Mention = field(repr=False)
    candidates: tuple[Candidate, ...] = field(repr=False)


@dataclass(frozen=True)
class ReviewReply:
    review_id: str
    findings: tuple[CandidateEvidence, ...]


class CandidateReviewer(Protocol):
    def review(self, request: ReviewRequest, *, timeout: float) -> ReviewReply: ...


class EvidenceAuthority(Protocol):
    reviewer_id: str
    version: str

    def verify_mention(
        self, caller: CallerContext, review: MentionReview, *, timeout: float
    ) -> bool: ...

    def verify_candidates(
        self,
        caller: CallerContext,
        request: ReviewRequest,
        findings: tuple[CandidateEvidence, ...],
        *,
        timeout: float,
    ) -> bool: ...


IDENTITY_COMPARISON_PURPOSE = "identity-comparison"


@dataclass(frozen=True)
class ComparisonRequest:
    review_id: str
    wording: str = field(repr=False)
    role: str
    reference_time: ValidTime | None
    # ID and display name only. Source context and locators stay in the resolver.
    candidates: tuple[tuple[str, str], ...] = field(repr=False)
    supported_entity_id: str
    allowed_evidence_ids: tuple[str, ...]


@dataclass(frozen=True)
class ComparisonReply:
    review_id: str
    entity_id: str | None
    evidence_ids: tuple[str, ...] = ()


class OfflineComparator(Protocol):
    def compare(self, request: ComparisonRequest, *, timeout: float) -> ComparisonReply: ...


@dataclass(frozen=True)
class ComparatorConfig:
    adapter: OfflineComparator = field(repr=False)
    # This callback authorizes the specific local recipient for identity comparison.
    authorize: Callable[[CallerContext, ScopedGraph, str, str], bool] = field(repr=False)
    recipient_id: str
    model_version: str
    policy_version: str

    def __post_init__(self) -> None:
        if any(
            not item.strip()
            for item in (self.recipient_id, self.model_version, self.policy_version)
        ):
            raise ValueError("comparator recipient, model and policy versions are required")

    def permits(self, caller: CallerContext, target: ScopedGraph) -> bool:
        return (
            self.authorize(caller, target, self.recipient_id, IDENTITY_COMPARISON_PURPOSE) is True
        )
