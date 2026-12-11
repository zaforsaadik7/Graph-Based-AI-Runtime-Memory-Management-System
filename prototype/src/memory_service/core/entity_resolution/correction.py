"""Prepare and recheck a source-backed identity correction without writing graph state."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from math import isfinite
from time import monotonic

from memory_service.core.contracts import (
    CallerContext,
    ContractModel,
    EffectiveAccess,
    LifecycleState,
    Operation,
)
from memory_service.core.entity_resolution.correction_models import (
    CorrectionCatalog,
    CorrectionIntent,
    CorrectionKey,
    CorrectionPreview,
    CorrectionRead,
    CorrectionReadSet,
    CorrectionReview,
    CorrectionSnapshot,
    Disposition,
    PreviewStatus,
    ReferenceChange,
    ViewKind,
    ViewRepair,
)
from memory_service.core.entity_resolution.identity_evidence import IdentityAnchor
from memory_service.core.entity_resolution.models import ScopedGraph
from memory_service.core.entity_resolution.review_ledger import OfflineReviewLedger
from memory_service.core.neo4j_storage import canonical_json, stable_application_id
from memory_service.core.source_intake import IntakeDeniedError

_PURPOSE = "identity-correction-preview"
_POLICY = "m8-correction-preview.v1"
_READ_FAILURES = (LookupError, OSError, RuntimeError, ValueError)
_VIEW_ACTION = {
    ViewKind.SEMANTIC: "reproject",
    ViewKind.DIRECTORY: "refresh_directory",
    ViewKind.LEXICAL: "reindex",
    ViewKind.VECTOR: "reindex",
    ViewKind.CACHE: "invalidate",
    ViewKind.SUMMARY: "rebuild_from_source",
}


def _json(model: ContractModel) -> str:
    return canonical_json(model.model_dump(mode="json"))


def _ordered(records: tuple) -> tuple:
    return tuple(sorted(records, key=_json))


def _normalize(snapshot: CorrectionSnapshot) -> CorrectionSnapshot:
    views = tuple(
        view.model_copy(update={"objects": _ordered(view.objects)}) for view in snapshot.views
    )
    prior = snapshot.prior
    if prior is not None:
        prior = prior.model_copy(update={"moves": _ordered(prior.moves)})
    return snapshot.model_copy(
        update={
            "references": _ordered(snapshot.references),
            "sources": _ordered(snapshot.sources),
            "views": _ordered(views),
            "prior": prior,
        }
    )


def correction_intent_digest(target: ScopedGraph, intent: CorrectionIntent) -> str:
    return stable_application_id(
        "m8-correction-intent", target.scope_id, target.graph_id, _json(intent)
    )


def correction_snapshot_digest(snapshot: CorrectionSnapshot) -> str:
    return stable_application_id("m8-correction-snapshot", _json(_normalize(snapshot)))


@dataclass(frozen=True)
class CorrectionReviewLedger:
    """A trusted offline approval list separate from a correction request."""

    proofs: OfflineReviewLedger
    approvals: tuple[CorrectionReview, ...]

    def verify(
        self,
        caller: CallerContext,
        review: CorrectionReview,
        anchors: tuple[IdentityAnchor, ...],
        *,
        timeout: float,
    ) -> bool:
        approved = tuple(
            item
            for item in self.approvals
            if (item.intent_digest, item.snapshot_digest)
            == (review.intent_digest, review.snapshot_digest)
        )
        return (
            (review.reviewer_id, review.version) == (self.proofs.reviewer_id, self.proofs.version)
            and len(approved) == 1
            and _normalized_review(approved[0]) == review
            and self.proofs.verify_passages(caller, anchors, timeout=timeout)
        )


def _normalized_review(review: CorrectionReview) -> CorrectionReview:
    return review.model_copy(update={"decisions": _ordered(review.decisions)})


def _inventory_issue(snapshot: CorrectionSnapshot, intent: CorrectionIntent) -> str | None:
    if not snapshot.inventory_complete:
        return "reference_inventory_incomplete"
    target = snapshot.target
    if (
        snapshot.original.target != target
        or snapshot.original.entity_id != intent.entity_id
        or any(
            ref.target != target or ref.entity_id != intent.entity_id for ref in snapshot.references
        )
        or any(view.target != target for view in snapshot.views)
        or len({_json(ref.key) for ref in snapshot.references}) != len(snapshot.references)
        or len({item.source_id for item in snapshot.sources}) != len(snapshot.sources)
    ):
        return "invalid_impact_inventory"
    if (
        snapshot.original.lifecycle != LifecycleState.ACTIVE
        or snapshot.original.suppressed
        or any(
            ref.lifecycle != LifecycleState.ACTIVE or ref.suppressed for ref in snapshot.references
        )
    ):
        return "inactive_identity_or_reference"
    if len(snapshot.views) != len(ViewKind) or {view.view for view in snapshot.views} != set(
        ViewKind
    ):
        return "dependent_view_coverage_incomplete"
    for view in snapshot.views:
        if view.state == "unknown" or (view.state == "disabled" and view.objects):
            return "dependent_view_coverage_incomplete"
        if len({obj.object_id for obj in view.objects}) != len(view.objects):
            return "invalid_impact_inventory"
    destination = snapshot.destination
    if intent.existing_destination is not None:
        if (
            destination is None
            or destination.target != target
            or destination.entity_id != intent.existing_destination
            or destination.lifecycle != LifecycleState.ACTIVE
            or destination.suppressed
            or destination.entity_type != snapshot.original.entity_type
        ):
            return "existing_destination_unverified"
    elif (
        destination is not None
        or snapshot.free_identifier != intent.proposed_identifier
        or snapshot.original.entity_type != intent.proposed_entity_type
    ):
        return "destination_identity_unverified"
    return None


def _active_anchors(snapshot: CorrectionSnapshot, anchors: tuple[IdentityAnchor, ...]) -> bool:
    sources = {item.source_id: item for item in snapshot.sources}
    return all(
        anchor.target == snapshot.target
        and (source := sources.get(anchor.source_id)) is not None
        and source.lifecycle == LifecycleState.ACTIVE
        and not source.suppressed
        and source.sha256 == anchor.sha256
        for anchor in anchors
    )


def _compensation_refs(
    snapshot: CorrectionSnapshot,
    intent: CorrectionIntent,
) -> dict[str, str] | None:
    prior = snapshot.prior
    if intent.compensates is None:
        return {} if prior is None else None
    if (
        prior is None
        or prior.correction_id != intent.compensates
        or prior.to_entity != intent.entity_id
        or prior.from_entity != intent.existing_destination
    ):
        return None
    expected = {_json(move.reference): move.assigned_version for move in prior.moves}
    actual = {_json(ref.key): (ref.version, ref.entity_id) for ref in snapshot.references}
    if len(expected) != len(prior.moves) or any(
        actual.get(key) != (version, prior.to_entity) for key, version in expected.items()
    ):
        return None
    return expected


@dataclass(frozen=True)
class _Proposal:
    changes: tuple[ReferenceChange, ...]
    anchors: tuple[IdentityAnchor, ...]


def _propose(
    snapshot: CorrectionSnapshot,
    intent: CorrectionIntent,
    review: CorrectionReview,
    destination: str,
    binding_seed: str,
) -> _Proposal | str:
    expected = _compensation_refs(snapshot, intent)
    if expected is None:
        return "compensation_conflict"
    decisions = {_json(item.reference): item for item in review.decisions}
    available = {_json(ref.key) for ref in snapshot.references}
    allowed = set(expected) if intent.compensates else available
    if len(decisions) != len(review.decisions) or decisions.keys() - allowed:
        return "review_reference_mismatch"

    changes = []
    anchors = [review.original_identity, review.destination_identity]
    for ref in snapshot.references:
        key = _json(ref.key)
        decision = decisions.get(key)
        if intent.compensates and key not in expected:
            # Only reverse the affected assignments from the prior correction.
            changes.append(
                ReferenceChange(
                    before=ref,
                    disposition=Disposition.KEEP,
                    reason="outside_prior_correction",
                    proposed_entity_id=ref.entity_id,
                )
            )
            continue
        if decision and decision.expected_version != ref.version:
            return "review_reference_version_changed"
        if decision is None or decision.disposition == Disposition.UNRESOLVED:
            if decision is not None and decision.proof is not None:
                return "review_reference_mismatch"
            changes.append(
                ReferenceChange(
                    before=ref,
                    disposition=Disposition.UNRESOLVED,
                    reason="role_evidence_unresolved",
                    proposed_entity_id=None,
                    proposed_binding_version=stable_application_id("m8-binding", binding_seed, key),
                )
            )
            continue
        if ref.original_evidence is None or decision.proof is None:
            return "review_role_proof_missing"
        anchors.extend((ref.original_evidence, decision.proof))
        moving = decision.disposition == Disposition.MOVE
        changes.append(
            ReferenceChange(
                before=ref,
                disposition=decision.disposition,
                reason="reviewed_source_evidence",
                proposed_entity_id=destination if moving else ref.entity_id,
                proposed_binding_version=stable_application_id("m8-binding", binding_seed, key)
                if moving
                else None,
                proof=decision.proof,
            )
        )
    if not any(item.disposition == Disposition.MOVE for item in changes):
        return "no_evidence_backed_move"
    if intent.compensates and any(item.disposition == Disposition.UNRESOLVED for item in changes):
        return "compensation_role_unresolved"
    # Even unresolved roles can carry old citations in the preview. Respect deletion/suppression.
    anchors.extend(ref.original_evidence for ref in snapshot.references if ref.original_evidence)
    return _Proposal(tuple(changes), tuple(anchors))


class CorrectionPlanner:
    """Preview only. M10 owns durable request replay, locking and atomic publication."""

    def __init__(
        self,
        catalog: CorrectionCatalog,
        *,
        authorize: Callable[[CallerContext, ScopedGraph, Operation, str], EffectiveAccess],
        ledger: CorrectionReviewLedger | None = None,
        item_limit: int = 512,
        seconds: float = 2.0,
        clock: Callable[[], float] = monotonic,
        utcnow: Callable[[], datetime] | None = None,
    ) -> None:
        if type(item_limit) is not int or item_limit < 1 or not isfinite(seconds) or seconds <= 0:
            raise ValueError("correction preview requires positive limits and a finite deadline")
        self._catalog = catalog
        self._authorize = authorize
        self._ledger = ledger
        self._item_limit = item_limit
        self._seconds = seconds
        self._clock = clock
        self._utcnow = utcnow or (lambda: datetime.now(UTC))

    def _access(
        self, caller: CallerContext, target: ScopedGraph, intent: CorrectionIntent
    ) -> tuple[EffectiveAccess, EffectiveAccess]:
        principal = caller.principal
        expiry = principal.delegation_expires_at if principal else None
        if (
            principal is None
            or not caller.access.permits(Operation.RECORD_READ, target.scope_id)
            or (expiry is not None and expiry <= self._utcnow())
        ):
            raise IntakeDeniedError("identity correction preview is not authorized")
        operation = Operation.ROLLBACK if intent.compensates else Operation.MEMORY_WRITE
        read = self._authorize(caller, target, Operation.RECORD_READ, _PURPOSE)
        review = self._authorize(caller, target, operation, _PURPOSE)
        if (
            read.principal != principal
            or not read.permits(Operation.RECORD_READ, target.scope_id)
            or (read.grant_epoch, read.policy_version)
            != (caller.access.grant_epoch, caller.access.policy_version)
            or review.principal != principal
            or not review.permits(operation, target.scope_id)
            or (expiry is not None and expiry <= self._utcnow())
        ):
            raise IntakeDeniedError(
                "identity correction preview authorization changed or was denied"
            )
        return read, review

    def _read(
        self, target: ScopedGraph, intent: CorrectionIntent, deadline: float
    ) -> CorrectionRead:
        timeout = deadline - self._clock()
        if timeout <= 0:
            return CorrectionRead(target=target, generation=None, issue="correction_timeout")
        try:
            observed = self._catalog.read(target, intent, limit=self._item_limit, timeout=timeout)
            if self._clock() >= deadline:
                return CorrectionRead(target=target, generation=None, issue="correction_timeout")
            if type(observed) is not CorrectionRead or observed.target != target:
                return CorrectionRead(
                    target=target, generation=None, issue="invalid_impact_inventory"
                )
            snapshot = observed.snapshot
            if snapshot is not None:
                if snapshot.target != target or observed.generation != snapshot.generation:
                    return CorrectionRead(
                        target=target, generation=None, issue="invalid_impact_inventory"
                    )
                if snapshot.bounded_size() > self._item_limit:
                    return CorrectionRead(
                        target=target, generation=observed.generation, issue="inventory_limit"
                    )
                observed = observed.model_copy(update={"snapshot": _normalize(snapshot)})
            return observed
        except IntakeDeniedError:
            raise
        except TimeoutError:
            return CorrectionRead(target=target, generation=None, issue="correction_timeout")
        except _READ_FAILURES:
            return CorrectionRead(
                target=target, generation=None, issue="impact_inventory_unavailable"
            )

    def preview(
        self,
        *,
        caller: CallerContext,
        target: ScopedGraph,
        intent: CorrectionIntent,
        review: CorrectionReview | None = None,
        previous_key: CorrectionKey | None = None,
    ) -> CorrectionPreview:
        deadline = self._clock() + self._seconds
        access = self._access(caller, target, intent)
        grants = tuple((item.grant_epoch, item.policy_version) for item in access)
        assert caller.principal is not None
        operation = stable_application_id(
            "m8-correction",
            _json(caller.principal),
            target.scope_id,
            target.graph_id,
            intent.request_key,
        )
        key = CorrectionKey(
            operation_id=operation, intent_digest=correction_intent_digest(target, intent)
        )
        if previous_key is not None and previous_key != key:
            return CorrectionPreview(
                target=target, key=key, status=PreviewStatus.CONFLICT, reason="request_key_conflict"
            )
        observed = self._read(target, intent, deadline)
        self._recheck_access(caller, target, intent, grants)
        result = self._prepare(caller, intent, key, observed, review, grants, deadline)
        self._recheck_access(caller, target, intent, grants)
        current = (
            self._read(target, intent, deadline) if observed.generation is not None else observed
        )
        self._recheck_access(caller, target, intent, grants)
        if self._clock() >= deadline or current.issue == "correction_timeout":
            return self._hold(target, key, "correction_timeout")
        if current != observed:
            return CorrectionPreview(
                target=target, key=key, status=PreviewStatus.STALE, reason="impact_snapshot_changed"
            )
        return result

    def _recheck_access(self, caller, target, intent, grants) -> None:
        fresh = self._access(caller, target, intent)
        if grants != tuple((item.grant_epoch, item.policy_version) for item in fresh):
            raise IntakeDeniedError("identity correction preview authorization changed")

    def is_current(
        self,
        prepared: CorrectionPreview,
        *,
        caller: CallerContext,
        intent: CorrectionIntent,
        review: CorrectionReview,
    ) -> bool:
        """Compare an approved digest to a fresh preview. Apply still requires M10 guards."""
        if prepared.status != PreviewStatus.REVIEWABLE or prepared.approval_digest is None:
            return False
        current = self.preview(
            caller=caller,
            target=prepared.target,
            intent=intent,
            review=review,
            previous_key=prepared.key,
        )
        return current.status == PreviewStatus.REVIEWABLE and current == prepared

    @staticmethod
    def _hold(target: ScopedGraph, key: CorrectionKey, reason: str) -> CorrectionPreview:
        return CorrectionPreview(target=target, key=key, status=PreviewStatus.HELD, reason=reason)

    def _prepare(
        self,
        caller: CallerContext,
        intent: CorrectionIntent,
        key: CorrectionKey,
        observed: CorrectionRead,
        review: CorrectionReview | None,
        grants: tuple,
        deadline: float,
    ) -> CorrectionPreview:
        target, snapshot = observed.target, observed.snapshot
        if observed.issue or snapshot is None:
            return self._hold(target, key, observed.issue or "impact_coverage_unavailable")
        if issue := _inventory_issue(snapshot, intent):
            return self._hold(target, key, issue)
        if review is None or self._ledger is None:
            return self._hold(target, key, "reviewed_identity_evidence_unavailable")
        snapshot_id = correction_snapshot_digest(snapshot)
        if review.intent_digest != key.intent_digest:
            return self._hold(target, key, "review_snapshot_mismatch")
        if review.snapshot_digest != snapshot_id:
            return CorrectionPreview(
                target=target,
                key=key,
                status=PreviewStatus.STALE,
                reason="review_snapshot_changed",
            )
        if len(review.decisions) > len(snapshot.references):
            return self._hold(target, key, "review_reference_mismatch")
        review = _normalized_review(review)
        destination = intent.existing_destination or stable_application_id(
            "m8-split-destination", key.operation_id, key.intent_digest
        )
        if destination == intent.entity_id:
            return self._hold(target, key, "destination_identity_unverified")
        binding_seed = stable_application_id(
            "m8-correction-revision", key.operation_id, snapshot_id, _json(review)
        )
        proposed = _propose(snapshot, intent, review, destination, binding_seed)
        if isinstance(proposed, str):
            return self._hold(target, key, proposed)
        if not _active_anchors(snapshot, proposed.anchors):
            return self._hold(target, key, "source_unavailable_for_correction")
        try:
            if not self._ledger.verify(
                caller, review, proposed.anchors, timeout=deadline - self._clock()
            ):
                return self._hold(target, key, "correction_review_not_verified")
        except IntakeDeniedError:
            raise
        except _READ_FAILURES:
            return self._hold(target, key, "correction_review_not_verified")

        proposal = CorrectionPreview(
            target=target,
            key=key,
            status=PreviewStatus.REVIEWABLE,
            reason="checked_preview",
            generation=snapshot.generation,
            stamp=snapshot.stamp,
            read_set=CorrectionReadSet(
                original=snapshot.original,
                destination=snapshot.destination,
                expected_free_identifier=snapshot.free_identifier,
                source_versions=snapshot.sources,
                authorization_versions=grants,
                prior=snapshot.prior,
            ),
            snapshot_digest=snapshot_id,
            correction_reason=intent.reason,
            review=review,
            destination_id=destination,
            changes=proposed.changes,
            affected_views=snapshot.views,
            view_repairs=tuple(
                ViewRepair(
                    view=view.view,
                    action=_VIEW_ACTION[view.view],
                    expected_view_version=view.version,
                    objects=view.objects,
                )
                for view in snapshot.views
                if view.state == "enumerated"
            ),
            requires_withholding=any(
                change.disposition == Disposition.UNRESOLVED for change in proposed.changes
            ),
        )
        approval = stable_application_id(
            "m8-correction-approval", _POLICY, binding_seed, _json(proposal)
        )
        return proposal.model_copy(update={"approval_digest": approval})
