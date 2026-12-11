"""Verify that approved offline identity judgments still refer to original M5 bytes."""

from collections.abc import Iterable
from dataclasses import dataclass
from hashlib import sha256
from time import monotonic

from memory_service.core.contracts import CallerContext
from memory_service.core.entity_resolution.identity_evidence import (
    CandidateEvidence,
    IdentityAnchor,
    MentionReview,
    ReviewRequest,
)
from memory_service.core.entity_resolution.models import Candidate
from memory_service.core.source_intake import SourceIntakeService


@dataclass(frozen=True)
class ApprovedPassage:
    anchor: IdentityAnchor
    passage_sha256: str


@dataclass(frozen=True)
class ApprovedFinding:
    generation: int
    mention_id: str
    candidate: Candidate
    evidence: CandidateEvidence


@dataclass(frozen=True)
class OfflineReviewLedger:
    """Internal, reviewed input. The comparator cannot add or modify its approvals."""

    reviewer_id: str
    version: str
    intake: SourceIntakeService
    mentions: tuple[MentionReview, ...]
    findings: tuple[ApprovedFinding, ...]
    passages: tuple[ApprovedPassage, ...]
    max_source_bytes: int = 4 * 1024 * 1024

    def __post_init__(self) -> None:
        if not self.reviewer_id.strip() or not self.version.strip() or self.max_source_bytes < 1:
            raise ValueError("review ledger requires a reviewer, version and positive byte limit")

    def verify_mention(
        self, caller: CallerContext, review: MentionReview, *, timeout: float
    ) -> bool:
        # Approval covers the full judgment, including distinctness and reference time.
        approved = tuple(item for item in self.mentions if item.mention_id == review.mention_id)
        return approved == (review,) and self.verify_passages(
            caller, (review.anchor,), timeout=timeout
        )

    def verify_candidates(
        self,
        caller: CallerContext,
        request: ReviewRequest,
        findings: tuple[CandidateEvidence, ...],
        *,
        timeout: float,
    ) -> bool:
        candidates = {item.entity.entity_id: item for item in request.candidates}
        anchors = []
        for finding in findings:
            candidate = candidates.get(finding.entity_id)
            approved = tuple(
                item
                for item in self.findings
                if item.generation == request.generation
                and item.mention_id == request.mention.mention_id
                and item.candidate == candidate
            )
            if candidate is None or approved != (
                ApprovedFinding(request.generation, request.mention.mention_id, candidate, finding),
            ):
                return False
            anchors.extend(
                anchor
                for anchor in (
                    finding.identifier,
                    finding.alias.anchor if finding.alias else None,
                    finding.distinguishing,
                    *finding.contradictions,
                )
                if anchor is not None
            )
        return self.verify_passages(caller, anchors, timeout=timeout)

    def verify_passages(
        self,
        caller: CallerContext,
        anchors: Iterable[IdentityAnchor],
        *,
        timeout: float,
    ) -> bool:
        deadline = monotonic() + timeout
        originals = {}
        remaining_bytes = self.max_source_bytes
        for anchor in anchors:
            passage = [item for item in self.passages if item.anchor == anchor]
            if len(passage) != 1 or monotonic() >= deadline:
                return False
            (approved,) = passage
            key = (anchor.target.scope_id, anchor.source_id)
            if key not in originals:
                source = self.intake.read_source(
                    caller=caller, scope_id=anchor.target.scope_id, source_id=anchor.source_id
                )
                with source.stream as stream:
                    digest = source.item.content_digest
                    if (source.item.scope_id, source.item.source_id) != key or digest is None:
                        return False
                    data = stream.read(remaining_bytes + 1)
                if len(data) > remaining_bytes or sha256(data).hexdigest() != digest.value:
                    return False
                remaining_bytes -= len(data)
                originals[key] = (data, digest.value)
            data, digest = originals[key]
            start = anchor.locator.coordinates.get("byte_start")
            end = anchor.locator.coordinates.get("byte_end")
            if (
                digest != anchor.sha256
                or type(start) is not int
                or type(end) is not int
                or not 0 <= start < end <= len(data)
                or sha256(data[start:end]).hexdigest() != approved.passage_sha256
            ):
                return False
        return monotonic() < deadline
