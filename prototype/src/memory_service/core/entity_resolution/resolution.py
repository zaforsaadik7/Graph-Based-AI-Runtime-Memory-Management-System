"""Offline identity decisions over an authorized M7 report and current catalog."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field, replace
from enum import StrEnum
from math import isfinite
from time import monotonic

from pydantic import TypeAdapter

from memory_service.core.contracts import CallerContext, PrincipalContext, ValidTime
from memory_service.core.entity_resolution.identity_evidence import (
    IDENTITY_COMPARISON_PURPOSE,
    CandidateEvidence,
    CandidateReviewer,
    ComparatorConfig,
    ComparisonReply,
    ComparisonRequest,
    EvidenceAuthority,
    IdentityAnchor,
    IdentityReadGuard,
    MentionReview,
    ReviewedAlias,
    ReviewReply,
    ReviewRequest,
    finding_anchors,
)
from memory_service.core.entity_resolution.models import (
    Candidate,
    Channel,
    Mention,
    MentionResult,
    ScopedGraph,
    SearchResult,
)
from memory_service.core.entity_resolution.search import CandidateSearch, alias_status
from memory_service.core.extraction.recovery import RecoveryHandle
from memory_service.core.extraction.service import ExtractionReport
from memory_service.core.neo4j_storage import canonical_json, stable_application_id
from memory_service.core.relation_registry import ResolutionState
from memory_service.core.source_intake import IntakeDeniedError

_POLICY = "m8-identity-policy.v2"
_CONTRACT = "m8-identity-decision.v1"
_SHA256 = re.compile(r"[0-9a-f]{64}")
_CANDIDATE = TypeAdapter(Candidate)
_MENTION = TypeAdapter(Mention)
_REVIEW = TypeAdapter(MentionReview)
_ANCHORS = TypeAdapter(tuple[IdentityAnchor, ...])
_PARTIAL_EXTRACTION = "extraction_coverage_incomplete"
_REVIEW_FAILURES = (LookupError, OSError, RuntimeError, TypeError, ValueError)


class IdentityOutcome(StrEnum):
    MATCH_EXISTING = "match_existing"
    PROPOSE_NEW = "propose_new_within_scope"
    UNRESOLVED = "unresolved"


@dataclass(frozen=True)
class IdentityFence:
    target: ScopedGraph
    generation: int | None
    principal: PrincipalContext = field(repr=False)
    grant_epoch: str | None
    access_policy_version: str | None
    source_id: str
    source_digest: str
    parser_run_id: str
    parser_configuration_version: str
    extraction_id: str
    extraction_versions: tuple[tuple[str, str], ...]
    extraction_adapter: tuple[str, str, str]
    extraction_response_sha256: str | None
    covered_entity_types: tuple[str, ...]
    stable_namespaces: tuple[str, ...]
    decision_policy_version: str
    contract_version: str
    evidence_authority: tuple[str, str] | None
    comparator_versions: tuple[str, str] | None
    comparator_destination: tuple[str, str] | None


@dataclass(frozen=True)
class IdentityDecision:
    outcome: IdentityOutcome
    reason: str
    operation_id: str
    decision_id: str
    mention: Mention = field(repr=False)
    review_id: str
    entity_type: str | None = None
    entity_id: str | None = None
    candidate_snapshot: str | None = None
    reference_time: ValidTime | None = None
    source_anchors: tuple[IdentityAnchor, ...] = field(default=(), repr=False)
    issues: tuple[str, ...] = ()


@dataclass(frozen=True)
class IdentityBatch:
    fence: IdentityFence
    decisions: tuple[IdentityDecision, ...]
    issues: tuple[str, ...] = ()


_FENCE = TypeAdapter(IdentityFence)


@dataclass(frozen=True)
class _Judgment:
    outcome: IdentityOutcome
    reason: str
    candidate: Candidate | None = None
    anchors: tuple[IdentityAnchor, ...] = ()


def _hold(reason: str, anchors: tuple[IdentityAnchor, ...] = ()) -> _Judgment:
    return _Judgment(IdentityOutcome.UNRESOLVED, reason, anchors=anchors)


def _valid_anchor(anchor: IdentityAnchor, target: ScopedGraph) -> bool:
    coordinates = anchor.locator.coordinates
    start, end = coordinates.get("byte_start"), coordinates.get("byte_end")
    return (
        anchor.target == target
        and bool(anchor.source_id.strip() and anchor.origin_id.strip())
        and bool(anchor.selector_version.strip() and _SHA256.fullmatch(anchor.sha256))
        and type(start) is int
        and type(end) is int
        and 0 <= start < end
    )


def _valid_review(review: MentionReview, mention: Mention, target: ScopedGraph) -> bool:
    anchor = review.anchor
    return (
        mention.locator is not None
        and review.mention_id == mention.mention_id
        and bool(review.entity_type.strip())
        and _valid_anchor(anchor, target)
        and (anchor.source_id, anchor.sha256) == (mention.source_id, mention.source_digest)
        and anchor.locator in (mention.locator, mention.source_context_locator)
        and anchor.selector_version == mention.selector_version
        and (review.identifier is None or review.identifier.value == mention.wording)
    )


def _checked_findings(
    request: ReviewRequest, reply: ReviewReply
) -> dict[str, CandidateEvidence] | None:
    allowed = {candidate.entity.entity_id for candidate in request.candidates}
    if (
        type(reply) is not ReviewReply
        or reply.review_id != request.review_id
        or type(reply.findings) is not tuple
        or len(reply.findings) > len(allowed)
    ):
        return None
    findings = {}
    for item in reply.findings:
        if (
            type(item) is not CandidateEvidence
            or item.entity_id not in allowed
            or item.entity_id in findings
            or type(item.contradictions) is not tuple
            or len(item.contradictions) > 8
        ):
            return None
        if item.alias is not None and type(item.alias) is not ReviewedAlias:
            return None
        alias_anchor = item.alias.anchor if item.alias else None
        anchors = (item.identifier, alias_anchor, item.distinguishing, *item.contradictions)
        if (
            any(
                type(anchor) is not IdentityAnchor or not _valid_anchor(anchor, request.target)
                for anchor in anchors
                if anchor is not None
            )
            or any(anchor is None for anchor in item.contradictions)
            or (item.alias is not None and alias_anchor is None)
        ):
            return None
        findings[item.entity_id] = item
    return findings if findings.keys() == allowed else None


def _fingerprint_candidate(candidate: Candidate) -> str:
    return stable_application_id(
        "m8-candidate-snapshot", canonical_json(_CANDIDATE.dump_python(candidate, mode="json"))
    )


def _try_alias(
    candidate: Candidate, finding: CandidateEvidence, review: MentionReview
) -> tuple[IdentityAnchor, ...]:
    if finding.alias is None or finding.distinguishing is None:
        return ()
    if (
        finding.alias.alias not in candidate.matching_aliases
        or alias_status(finding.alias.alias, review.reference_time) != "valid"
    ):
        return ()
    if (
        not finding.alias.anchor.independent_of(review.anchor)
        or not finding.distinguishing.independent_of(finding.alias.anchor)
        or not finding.distinguishing.independent_of(review.anchor)
    ):
        return ()
    return (review.anchor, finding.alias.anchor, finding.distinguishing)


def _judge(
    search: SearchResult,
    result: MentionResult,
    review: MentionReview,
    findings: dict[str, CandidateEvidence],
) -> _Judgment:
    contradictions = tuple(
        sorted(
            (anchor for item in findings.values() for anchor in item.contradictions),
            key=lambda anchor: (anchor.evidence_id, anchor.origin_id),
        )
    )
    if contradictions:
        return _hold("conflicting_identity_evidence", (review.anchor, *contradictions))
    if review.identifier is not None:
        if review.identifier.namespace not in search.stable_namespaces:
            return _hold("identifier_authority_unavailable")
        hits = tuple(item for item in result.candidates if Channel.IDENTIFIER in item.channels)
        if len(hits) > 1:
            return _hold("identifier_collision")
        if hits:
            (candidate,) = hits
            finding = findings.get(candidate.entity.entity_id)
            if (
                finding is None
                or finding.identifier is None
                or not finding.identifier.independent_of(review.anchor)
                or candidate.entity.entity_type != review.entity_type
                or candidate.entity.resolution_state != ResolutionState.RESOLVED
            ):
                return _hold("identifier_binding_unverified")
            return _Judgment(
                IdentityOutcome.MATCH_EXISTING,
                "verified_stable_identifier",
                candidate,
                (review.anchor, finding.identifier),
            )
    else:
        matches = []
        for candidate in result.candidates:
            finding = findings.get(candidate.entity.entity_id)
            if (
                finding is not None
                and candidate.entity.entity_type == review.entity_type
                and candidate.entity.resolution_state == ResolutionState.RESOLVED
                and (anchors := _try_alias(candidate, finding, review))
            ):
                matches.append((candidate, anchors))
        if len(matches) > 1:
            return _hold("multiple_supported_identities")
        if matches:
            candidate, anchors = matches[0]
            return _Judgment(IdentityOutcome.MATCH_EXISTING, "verified_alias", candidate, anchors)

    if result.candidates or not review.distinct_named_entity or search.issues:
        return _hold("identity_unresolved")
    return _Judgment(
        IdentityOutcome.PROPOSE_NEW, "distinct_entity_with_covered_search", anchors=(review.anchor,)
    )


class IdentityResolver:
    """Bind decisions to source, caller and graph versions without writing graph state."""

    def __init__(
        self,
        search: CandidateSearch,
        *,
        evidence_authority: EvidenceAuthority | None = None,
        reviewer: CandidateReviewer | None = None,
        comparator: ComparatorConfig | None = None,
        seconds: float = 2.0,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        if not isfinite(seconds) or seconds <= 0:
            raise ValueError("identity resolution deadline must be finite and positive")
        self._search = search
        self._evidence_authority = evidence_authority
        self._reviewer = reviewer
        self._comparator = comparator
        self._seconds = seconds
        self._clock = clock

    def resolve(
        self,
        *,
        caller: CallerContext,
        target: ScopedGraph,
        report: ExtractionReport,
        recovery_handle: RecoveryHandle | None = None,
        candidate_ids: frozenset[str] | None = None,
        reviewed_mentions: Mapping[str, MentionReview] | None = None,
        read_guard: IdentityReadGuard | None = None,
        timeout: float | None = None,
    ) -> IdentityBatch:
        """Consume only trusted M7 reports and internally reviewed mention metadata."""
        deadline = self._clock() + (
            self._seconds if timeout is None else min(self._seconds, timeout)
        )
        self._search.recheck(caller, target)
        if caller.principal is None:
            raise IntakeDeniedError("identity resolution requires a verified principal")
        reviewed = reviewed_mentions if reviewed_mentions is not None else {}
        search = self._search.search(
            caller=caller,
            target=target,
            report=report,
            recovery_handle=recovery_handle,
            candidate_ids=candidate_ids,
            identifiers={key: item.identifier for key, item in reviewed.items() if item.identifier},
            identity_lookup=True,
            timeout=deadline - self._clock(),
        )
        run = report.evidence.parser_run
        comparator = self._comparator
        authority = self._evidence_authority
        fence = IdentityFence(
            target,
            search.generation,
            caller.principal,
            search.grant_epoch,
            search.policy_version,
            report.evidence.source_id,
            report.evidence.source_digest.value,
            run.run_id,
            run.configuration_version,
            report.request_id,
            tuple(sorted(asdict(report.versions).items())),
            (report.adapter_name, report.adapter_version, report.adapter_model),
            report.response_sha256,
            tuple(sorted(search.covered_entity_types)),
            tuple(sorted(search.stable_namespaces)),
            _POLICY,
            _CONTRACT,
            (authority.reviewer_id, authority.version) if authority else None,
            (comparator.model_version, comparator.policy_version) if comparator else None,
            (comparator.recipient_id, IDENTITY_COMPARISON_PURPOSE) if comparator else None,
        )
        decisions = []
        for result in search.mentions:
            review = reviewed.get(result.mention.mention_id)
            review_id = self._review_key(fence, search, result, review)
            judgment = self._evaluate(
                caller, search, result, review, review_id, deadline, read_guard
            )
            decisions.append(self._decision(fence, result, review_id, review, judgment))

        self._search.recheck(caller, target)
        if (
            comparator
            and any(item.reason == "verified_alias_confirmed_offline" for item in decisions)
            and not self._recipient_allowed(comparator, caller, target)
        ):
            decisions = [
                self._decision(
                    fence,
                    result,
                    item.review_id,
                    None,
                    _hold("comparison_recipient_not_authorized"),
                )
                if item.reason == "verified_alias_confirmed_offline"
                else item
                for result, item in zip(search.mentions, decisions, strict=True)
            ]
        issue = None
        if self._clock() >= deadline:
            issue = "resolution_timeout"
        elif fence.generation is not None and not self.is_current(
            caller, fence, timeout=deadline - self._clock()
        ):
            issue = "resolution_snapshot_stale"
        self._search.recheck(caller, target)
        if self._clock() >= deadline:
            issue = "resolution_timeout"
        if issue is not None:
            decisions = [
                self._decision(fence, result, prior.review_id, None, _hold(issue))
                for result, prior in zip(search.mentions, decisions, strict=True)
            ]
        return IdentityBatch(fence, tuple(decisions), search.issues + ((issue,) if issue else ()))

    def is_current(
        self, caller: CallerContext, fence: IdentityFence, *, timeout: float = 1
    ) -> bool:
        """Preflight only. A writer must check the fence again under transaction guards."""
        if (
            caller.principal != fence.principal
            or caller.access.grant_epoch != fence.grant_epoch
            or caller.access.policy_version != fence.access_policy_version
        ):
            raise IntakeDeniedError("identity decision belongs to a different authorization")
        return (
            fence.generation is not None
            and isfinite(timeout)
            and timeout > 0
            and self._search.recheck(
                caller, fence.target, generation=fence.generation, timeout=timeout
            )
        )

    def graph_generation(
        self, caller: CallerContext, target: ScopedGraph, *, timeout: float
    ) -> int | None:
        return self._search.graph_generation(caller, target, timeout=timeout)

    @staticmethod
    def _review_key(
        fence: IdentityFence,
        search: SearchResult,
        result: MentionResult,
        review: MentionReview | None,
    ) -> str:
        state = {
            "fence": _FENCE.dump_python(fence, mode="json"),
            "mention": _MENTION.dump_python(result.mention, mode="json"),
            "review": _REVIEW.dump_python(review, mode="json") if review else None,
            "candidates": [_fingerprint_candidate(item) for item in result.candidates],
            "has_identity_metadata": search.has_identity_metadata,
            "issues": [search.issues, result.issues],
        }
        return stable_application_id("m8-review", canonical_json(state))

    @staticmethod
    def _decision(
        fence: IdentityFence,
        result: MentionResult,
        review_id: str,
        review: MentionReview | None,
        judgment: _Judgment,
    ) -> IdentityDecision:
        mention = result.mention
        position = (
            mention.locator.model_dump(mode="json") if mention.locator else mention.mention_id
        )
        operation_id = stable_application_id(
            "m8-operation",
            fence.target.scope_id,
            fence.target.graph_id,
            canonical_json(fence.principal.model_dump(mode="json")),
            mention.source_id,
            mention.source_digest,
            mention.role,
            canonical_json(position),
        )
        candidate = judgment.candidate
        entity_id = candidate.entity.entity_id if candidate else None
        snapshot = _fingerprint_candidate(candidate) if candidate else None
        decision_id = stable_application_id(
            "m8-decision",
            review_id,
            judgment.outcome.value,
            judgment.reason,
            canonical_json(
                [entity_id, snapshot, _ANCHORS.dump_python(judgment.anchors, mode="json")]
            ),
        )
        return IdentityDecision(
            judgment.outcome,
            judgment.reason,
            operation_id,
            decision_id,
            mention,
            review_id,
            review.entity_type
            if review and judgment.outcome != IdentityOutcome.UNRESOLVED
            else None,
            entity_id,
            snapshot,
            review.reference_time if candidate and review else None,
            judgment.anchors,
            result.issues,
        )

    def _evaluate(
        self,
        caller: CallerContext,
        search: SearchResult,
        result: MentionResult,
        review: MentionReview | None,
        review_id: str,
        deadline: float,
        read_guard: IdentityReadGuard | None,
    ) -> _Judgment:
        if search.generation is None or result.issues or set(search.issues) - {_PARTIAL_EXTRACTION}:
            return _hold("search_incomplete")
        if review is None or not _valid_review(review, result.mention, search.target):
            return _hold("mention_identity_evidence_unreviewed")
        if (
            not search.has_identity_metadata
            or review.entity_type not in search.covered_entity_types
        ):
            return _hold("identity_coverage_unavailable")
        if (authority := self._evidence_authority) is None:
            return _hold("reviewed_source_authority_unavailable")
        self._search.recheck(caller, search.target)
        try:
            if read_guard is not None and not read_guard(
                tuple(item.entity.entity_id for item in result.candidates), (review.anchor,)
            ):
                return _hold("identity_evidence_lifecycle_unavailable")
            timeout = deadline - self._clock()
            if timeout <= 0:
                return _hold("resolution_timeout")
            if authority.verify_mention(caller, review, timeout=timeout) is not True:
                return _hold("mention_review_not_verified")
        except IntakeDeniedError:
            raise
        except _REVIEW_FAILURES:
            return _hold("mention_review_not_verified")
        findings = {}
        if self._reviewer is not None and result.candidates:
            self._search.recheck(caller, search.target)
            timeout = deadline - self._clock()
            if timeout <= 0:
                return _hold("resolution_timeout")
            request = ReviewRequest(
                review_id, search.target, search.generation, result.mention, result.candidates
            )
            try:
                reply = self._reviewer.review(request, timeout=timeout)
                findings = _checked_findings(request, reply)
                if findings is None:
                    return _hold("candidate_review_invalid")
                self._search.recheck(caller, search.target)
                if read_guard is not None and not read_guard(
                    (), finding_anchors(findings.values())
                ):
                    return _hold("identity_evidence_lifecycle_unavailable")
                timeout = deadline - self._clock()
                if timeout <= 0:
                    return _hold("resolution_timeout")
                if (
                    authority.verify_candidates(
                        caller, request, tuple(findings.values()), timeout=timeout
                    )
                    is not True
                ):
                    return _hold("candidate_review_not_verified")
            except IntakeDeniedError:
                raise
            except TimeoutError:
                return _hold("candidate_review_timeout")
            except _REVIEW_FAILURES:
                return _hold("candidate_review_unavailable")
        judgment = _judge(search, result, review, findings)
        if (
            self._comparator is not None
            and judgment.reason == "verified_alias"
            and len(result.candidates) > 1
        ):
            return self._compare(caller, search, result, review, review_id, judgment, deadline)
        return judgment

    def _compare(
        self,
        caller: CallerContext,
        search: SearchResult,
        result: MentionResult,
        review: MentionReview,
        review_id: str,
        judgment: _Judgment,
        deadline: float,
    ) -> _Judgment:
        config, winner = self._comparator, judgment.candidate
        assert config is not None and winner is not None and search.generation is not None
        self._search.recheck(caller, search.target)
        try:
            if not self._recipient_allowed(config, caller, search.target):
                return _hold("comparison_recipient_not_authorized")
            if not self._search.recheck(
                caller,
                search.target,
                generation=search.generation,
                timeout=deadline - self._clock(),
            ):
                return _hold("resolution_snapshot_stale")
            timeout = deadline - self._clock()
            if timeout <= 0:
                return _hold("resolution_timeout")
            evidence_ids = tuple(dict.fromkeys(anchor.evidence_id for anchor in judgment.anchors))
            request = ComparisonRequest(
                review_id,
                result.mention.wording,
                result.mention.role,
                review.reference_time,
                tuple(
                    (item.entity.entity_id, item.entity.canonical_name)
                    for item in result.candidates
                ),
                winner.entity.entity_id,
                evidence_ids,
            )
            reply = config.adapter.compare(request, timeout=timeout)
            if not self._recipient_allowed(config, caller, search.target):
                return _hold("comparison_recipient_not_authorized")
        except IntakeDeniedError:
            raise
        except TimeoutError:
            return _hold("comparison_timeout")
        except _REVIEW_FAILURES:
            return _hold("comparison_unavailable")
        if (
            type(reply) is not ComparisonReply
            or reply.review_id != review_id
            or reply.entity_id != winner.entity.entity_id
            or type(reply.evidence_ids) is not tuple
            or len(reply.evidence_ids) != len(evidence_ids)
            or any(type(item) is not str for item in reply.evidence_ids)
            or set(reply.evidence_ids) != set(evidence_ids)
        ):
            return _hold("comparison_unconfirmed")
        return replace(judgment, reason="verified_alias_confirmed_offline")

    @staticmethod
    def _recipient_allowed(
        config: ComparatorConfig, caller: CallerContext, target: ScopedGraph
    ) -> bool:
        try:
            return config.permits(caller, target)
        except _REVIEW_FAILURES:
            return False
