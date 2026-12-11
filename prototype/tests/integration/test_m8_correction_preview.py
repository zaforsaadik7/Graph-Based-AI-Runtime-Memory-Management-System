"""Read-only identity correction previews and M4 live-scope safety holds."""

from __future__ import annotations

import os
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
from uuid import uuid4

import pytest
from neo4j import GraphDatabase

from memory_service.core.contracts import (
    AuthorizationOutcome,
    EffectiveAccess,
    LifecycleState,
    Locator,
    Operation,
    ValidTime,
)
from memory_service.core.entity_resolution.correction import (
    CorrectionPlanner,
    CorrectionReviewLedger,
    correction_intent_digest,
    correction_snapshot_digest,
)
from memory_service.core.entity_resolution.correction_models import (
    CorrectionIntent,
    CorrectionRead,
    CorrectionReview,
    CorrectionSnapshot,
    CorrectionStamp,
    Disposition,
    EntityRevision,
    IdentityReference,
    PreviewStatus,
    PriorCorrection,
    PriorMove,
    ReferenceKey,
    ReferenceKind,
    ReferenceReview,
    SourceRevision,
    ViewImpact,
    ViewKind,
    ViewObject,
)
from memory_service.core.entity_resolution.identity_evidence import IdentityAnchor
from memory_service.core.entity_resolution.models import Identifier, ScopedGraph
from memory_service.core.entity_resolution.neo4j_catalog import Neo4jEntityCatalog
from memory_service.core.entity_resolution.neo4j_correction_catalog import Neo4jCorrectionCatalog
from memory_service.core.entity_resolution.review_ledger import (
    ApprovedPassage,
    OfflineReviewLedger,
)
from memory_service.core.neo4j_target import is_local_bolt_uri
from memory_service.core.source_intake import IntakeDeniedError

from .test_m7_evidence_verification import _READ, _accept
from .test_m7_evidence_verification import pipeline as pipeline
from .test_neo4j_source_intake import _caller

_TARGET = ScopedGraph("scope:m6", "graph:identity")
_SPLIT_ID = Identifier("northstar:staff-id", "EMP-208")
_ROLE = ReferenceKey(kind=ReferenceKind.ROLE, owner_id="record:purchase-1", path=("buyer", 0))
_ROLE_2 = ReferenceKey(kind=ReferenceKind.ROLE, owner_id="record:meeting-2", path=("attendees", 1))


class _Catalog:
    def __init__(self, snapshot: CorrectionSnapshot, *, issue: str | None = None):
        self.snapshot = snapshot
        self.issue = issue
        self.reads = 0

    def read(self, target, intent, *, limit, timeout):
        assert target == self.snapshot.target
        assert limit > 0 and timeout > 0
        self.reads += 1
        return CorrectionRead(
            target=target,
            generation=self.snapshot.generation,
            snapshot=self.snapshot,
            issue=self.issue,
        )


def _authorization(caller, _target, operation, _purpose):
    return EffectiveAccess(
        outcome=AuthorizationOutcome.ALLOW,
        principal=caller.principal,
        operation=operation,
        allowed_scope_ids=frozenset({_TARGET.scope_id}),
        policy_version=caller.access.policy_version,
        grant_epoch=caller.access.grant_epoch,
        evaluated_at=caller.access.evaluated_at,
        reason_code="test_allow",
    )


def _denied_authorization(caller, _target, operation, _purpose):
    return EffectiveAccess(
        outcome=AuthorizationOutcome.DENY,
        principal=caller.principal,
        operation=operation,
        allowed_scope_ids=frozenset(),
        evaluated_at=caller.access.evaluated_at,
        reason_code="test_denied",
    )


def _source_anchor(source_id, digest, data, phrase, *, suffix=""):
    start = data.index(phrase.encode("utf-8"))
    return IdentityAnchor(
        target=_TARGET,
        source_id=source_id,
        sha256=digest,
        origin_id=f"origin:{source_id}{suffix}",
        locator=Locator(
            kind="source_byte_range",
            coordinates={"byte_start": start, "byte_end": start + len(phrase.encode("utf-8"))},
        ),
        selector_version="m8-correction-test.v1",
    )


def _snapshot(source_id, digest, data, *, lifecycle=LifecycleState.ACTIVE):
    original_evidence = _source_anchor(source_id, digest, data, "EMP-104")
    destination_evidence = _source_anchor(source_id, digest, data, "EMP-208")
    role_proof = _source_anchor(source_id, digest, data, "buyer is EMP-208")
    references = (
        IdentityReference(
            target=_TARGET,
            key=_ROLE,
            version="role-v1",
            entity_id="employee:merged",
            lifecycle=lifecycle,
            original_evidence=original_evidence,
        ),
        IdentityReference(
            target=_TARGET,
            key=_ROLE_2,
            version="role-v1",
            entity_id="employee:merged",
            lifecycle=lifecycle,
            original_evidence=original_evidence,
        ),
    )
    views = tuple(
        ViewImpact(
            target=_TARGET,
            view=view,
            state="disabled" if view == ViewKind.SUMMARY else "enumerated",
            version="view-v1",
            objects=()
            if view == ViewKind.SUMMARY
            else (ViewObject(object_id=f"{view}:record:purchase-1", version="view-object-v1"),),
        )
        for view in ViewKind
    )
    snapshot = CorrectionSnapshot(
        target=_TARGET,
        generation=21,
        stamp=CorrectionStamp(
            restore_epoch="restore-1",
            lifecycle_version="lifecycle-1",
            reference_inventory_version="references-1",
            identifier_inventory_version="identifiers-1",
            schema_version="schema-1",
            registry_version="registry-1",
        ),
        original=EntityRevision(
            target=_TARGET,
            entity_id="employee:merged",
            version="entity-v1",
            entity_type="person",
            lifecycle=LifecycleState.ACTIVE,
        ),
        free_identifier=_SPLIT_ID,
        inventory_complete=True,
        references=references,
        sources=(
            SourceRevision(
                source_id=source_id,
                version="source-v1",
                sha256=digest,
                lifecycle=LifecycleState.ACTIVE,
            ),
        ),
        views=views,
    )
    return snapshot, original_evidence, destination_evidence, role_proof


def _make_review(snapshot, intent, anchors, *, decisions=None):
    (original, destination, role_proof) = anchors
    return CorrectionReview(
        reviewer_id="reviewer:one",
        version="review-ledger-v1",
        intent_digest=correction_intent_digest(_TARGET, intent),
        snapshot_digest=correction_snapshot_digest(snapshot),
        original_identity=original,
        destination_identity=destination,
        decisions=decisions
        if decisions is not None
        else (
            ReferenceReview(
                reference=_ROLE,
                expected_version="role-v1",
                disposition=Disposition.MOVE,
                proof=role_proof,
            ),
            ReferenceReview(
                reference=_ROLE_2,
                expected_version="role-v1",
                disposition=Disposition.UNRESOLVED,
            ),
        ),
    )


def _planner(intake, snapshot, review, anchors, *, catalog=None, authorize=_authorization):
    supplied = (*anchors, *(ref.original_evidence for ref in snapshot.references))
    unique_by_key = {}
    for anchor in supplied:
        if anchor is None:
            continue
        key = (
            anchor.target.scope_id,
            anchor.target.graph_id,
            anchor.source_id,
            anchor.sha256,
            anchor.origin_id,
            anchor.locator.model_dump_json(),
            anchor.selector_version,
        )
        unique_by_key[key] = anchor
    unique = tuple(unique_by_key.values())
    # Every approved passage is tied to its exact source slice and M5 hash check.
    passages = tuple(
        ApprovedPassage(
            anchor,
            sha256(
                _SOURCE_BYTES[
                    anchor.locator.coordinates["byte_start"] : anchor.locator.coordinates[
                        "byte_end"
                    ]
                ]
            ).hexdigest(),
        )
        for anchor in unique
    )
    proof_ledger = OfflineReviewLedger(
        reviewer_id="reviewer:one",
        version="review-ledger-v1",
        intake=intake,
        mentions=(),
        findings=(),
        passages=passages,
    )
    ledger = CorrectionReviewLedger(proofs=proof_ledger, approvals=(review,))
    return CorrectionPlanner(catalog or _Catalog(snapshot), authorize=authorize, ledger=ledger)


_SOURCE_BYTES = b"Original identity EMP-104; destination identity EMP-208; buyer is EMP-208."


@pytest.fixture
def correction_case(pipeline):
    intake, _ = pipeline
    receipt = _accept(intake, _SOURCE_BYTES, filename="identity-correction.txt")
    digest = sha256(_SOURCE_BYTES).hexdigest()
    snapshot, original, destination, role_proof = _snapshot(
        receipt.source_id, digest, _SOURCE_BYTES
    )
    intent = CorrectionIntent(
        request_key="request:split-1",
        entity_id="employee:merged",
        reason="Two employees were combined",
        proposed_identifier=_SPLIT_ID,
        proposed_entity_type="person",
    )
    anchors = (original, destination, role_proof)
    review = _make_review(snapshot, intent, anchors)
    return intake, snapshot, intent, review, anchors


def test_preview_splits_only_source_supported_roles_and_preserves_history(correction_case):
    intake, snapshot, intent, review, anchors = correction_case
    before = snapshot.model_dump(mode="json")
    result = _planner(intake, snapshot, review, anchors).preview(
        caller=_READ, target=_TARGET, intent=intent, review=review
    )
    assert result.status == PreviewStatus.REVIEWABLE
    assert result.destination_id is not None
    assert result.destination_id.startswith("m8-split-destination_")
    assert len(result.changes) == 2
    by_reference = {change.before.key: change for change in result.changes}
    moved, unresolved = by_reference[_ROLE], by_reference[_ROLE_2]
    assert (moved.before.key, moved.disposition, moved.proposed_entity_id) == (
        _ROLE,
        Disposition.MOVE,
        result.destination_id,
    )
    assert moved.proposed_binding_version is not None
    assert (unresolved.before.key, unresolved.disposition, unresolved.proposed_entity_id) == (
        _ROLE_2,
        Disposition.UNRESOLVED,
        None,
    )
    assert result.requires_withholding
    assert {item.view: item for item in result.affected_views} == {
        item.view: item for item in snapshot.views
    }
    assert {item.view for item in result.view_repairs} == set(ViewKind) - {ViewKind.SUMMARY}
    assert {item.action for item in result.view_repairs} == {
        "reproject",
        "refresh_directory",
        "reindex",
        "invalidate",
    }
    assert result.read_set.expected_free_identifier == _SPLIT_ID
    assert (
        result.review.reviewer_id == review.reviewer_id
        and result.correction_reason == intent.reason
    )
    assert snapshot.model_dump(mode="json") == before


def test_split_distinguishes_repeated_roles_aliases_and_identifier_occurrences(correction_case):
    intake, snapshot, intent, _, anchors = correction_case
    original, _, role_proof = anchors
    factual_time = ValidTime(start=datetime(2026, 1, 3, tzinfo=UTC), precision="exact")
    definitions = (
        (ReferenceKind.ROLE, "event", ("participants", 0), Disposition.KEEP),
        (ReferenceKind.ROLE, "event", ("participants", 1), Disposition.MOVE),
        (ReferenceKind.ROLE, "follow-up", ("subject",), Disposition.UNRESOLVED),
        (ReferenceKind.ALIAS, "employee:merged", ("aliases", 0), Disposition.MOVE),
        (ReferenceKind.IDENTIFIER, "employee:merged", ("identifiers", 0), Disposition.MOVE),
    )
    refs = tuple(
        IdentityReference(
            target=_TARGET,
            key=ReferenceKey(kind=kind, owner_id=owner, path=path),
            version=f"binding-{index}",
            entity_id=intent.entity_id,
            lifecycle=LifecycleState.ACTIVE,
            valid_time=factual_time,
            original_evidence=original,
        )
        for index, (kind, owner, path, _) in enumerate(definitions)
    )
    snapshot = snapshot.model_copy(update={"references": refs})
    decisions = tuple(
        ReferenceReview(
            reference=ref.key,
            expected_version=ref.version,
            disposition=definition[-1],
            proof=role_proof if definition[-1] != Disposition.UNRESOLVED else None,
        )
        for ref, definition in zip(refs, definitions, strict=True)
    )
    review = _make_review(snapshot, intent, anchors, decisions=decisions)
    planner = _planner(intake, snapshot, review, anchors)
    result = planner.preview(caller=_READ, target=_TARGET, intent=intent, review=review)
    assert result.status == PreviewStatus.REVIEWABLE and result.requires_withholding
    actual = {item.before.key: item for item in result.changes}
    for ref, expected in zip(refs, decisions, strict=True):
        item = actual[ref.key]
        assert item.before == ref and item.before.valid_time == factual_time
        assert item.disposition == expected.disposition
        if expected.disposition == Disposition.MOVE:
            assert item.proposed_entity_id == result.destination_id
            assert item.proposed_binding_version != ref.version
        elif expected.disposition == Disposition.KEEP:
            assert (
                item.proposed_entity_id == intent.entity_id
                and item.proposed_binding_version is None
            )
        else:
            assert item.proposed_entity_id is None
    assert planner.is_current(result, caller=_READ, intent=intent, review=review)
    assert not planner.is_current(
        result.model_copy(update={"destination_id": "forged"}),
        caller=_READ,
        intent=intent,
        review=review,
    )
    raw = intake.read_source(caller=_READ, source_id=original.source_id, scope_id=_TARGET.scope_id)
    with raw.stream as stream:
        assert stream.read() == _SOURCE_BYTES


@pytest.mark.parametrize("mode", ["timeout", "late", "limit", "lookup_error"])
def test_budget_or_catalog_failure_holds_without_a_partial_proposal(correction_case, mode):
    intake, snapshot, intent, review, anchors = correction_case
    clock = 0.0

    class LimitedCatalog(_Catalog):
        def read(self, target, intent, *, limit, timeout):
            nonlocal clock
            if mode == "timeout":
                raise TimeoutError
            if mode == "lookup_error":
                raise LookupError
            result = super().read(target, intent, limit=limit, timeout=timeout)
            if mode == "late":
                clock += timeout + 1
            return result

    catalog = LimitedCatalog(snapshot)
    ledger = _planner(intake, snapshot, review, anchors)._ledger
    planner = CorrectionPlanner(
        catalog,
        authorize=_authorization,
        ledger=ledger,
        item_limit=2 if mode == "limit" else 512,
        clock=lambda: clock,
    )
    result = planner.preview(caller=_READ, target=_TARGET, intent=intent, review=review)
    assert result.status == PreviewStatus.HELD and not result.changes and not result.approval_digest
    assert (
        result.reason
        == {
            "timeout": "correction_timeout",
            "late": "correction_timeout",
            "limit": "inventory_limit",
            "lookup_error": "impact_inventory_unavailable",
        }[mode]
    )


@pytest.mark.parametrize("cause", ["restore", "source", "lifecycle", "alias", "view", "new_role"])
def test_mutation_between_reads_rejects_preview_and_old_approval(correction_case, cause):
    intake, snapshot, intent, review, anchors = correction_case
    first, *refs = snapshot.references
    view, *views = snapshot.views
    source, *sources = snapshot.sources
    changed = snapshot.model_copy(
        update={
            "restore": {
                "stamp": snapshot.stamp.model_copy(update={"restore_epoch": "restored-v2"})
            },
            "source": {"sources": (source.model_copy(update={"version": "source-v2"}), *sources)},
            "lifecycle": {"sources": (source.model_copy(update={"suppressed": True}), *sources)},
            "alias": {
                "stamp": snapshot.stamp.model_copy(
                    update={"identifier_inventory_version": "aliases-v2"}
                )
            },
            "view": {"views": (view.model_copy(update={"version": "view-v2"}), *views)},
            "new_role": {
                "references": (
                    *snapshot.references,
                    first.model_copy(
                        update={
                            "key": first.key.model_copy(update={"owner_id": "new-record"}),
                        }
                    ),
                )
            },
        }[cause]
    )

    class ChangingCatalog(_Catalog):
        def read(self, target, intent, *, limit, timeout):
            result = super().read(target, intent, limit=limit, timeout=timeout)
            if self.reads > 1:
                return result.model_copy(update={"snapshot": changed})
            return result

    original = _planner(intake, snapshot, review, anchors).preview(
        caller=_READ,
        target=_TARGET,
        intent=intent,
        review=review,
    )
    planner = _planner(intake, snapshot, review, anchors, catalog=ChangingCatalog(snapshot))
    result = planner.preview(caller=_READ, target=_TARGET, intent=intent, review=review)
    assert result.status == PreviewStatus.STALE and not result.changes
    assert not planner.is_current(original, caller=_READ, intent=intent, review=review)


@pytest.mark.parametrize(
    ("mutation", "reason"),
    [
        (
            lambda s: s.model_copy(update={"inventory_complete": False}),
            "reference_inventory_incomplete",
        ),
        (
            lambda s: s.model_copy(update={"views": s.views[:-1]}),
            "dependent_view_coverage_incomplete",
        ),
        (
            lambda s: s.model_copy(
                update={
                    "original": s.original.model_copy(update={"lifecycle": LifecycleState.ARCHIVED})
                }
            ),
            "inactive_identity_or_reference",
        ),
        (
            lambda s: s.model_copy(
                update={
                    "references": (
                        s.references[0].model_copy(
                            update={"lifecycle": LifecycleState.DELETE_PENDING}
                        ),
                        s.references[1],
                    )
                }
            ),
            "inactive_identity_or_reference",
        ),
    ],
)
def test_incomplete_or_inactive_snapshot_is_held(correction_case, mutation, reason):
    intake, snapshot, intent, review, anchors = correction_case
    changed = mutation(snapshot)
    result = _planner(intake, changed, review, anchors).preview(
        caller=_READ, target=_TARGET, intent=intent, review=review
    )
    assert result.status == PreviewStatus.HELD
    assert result.reason == reason
    assert not result.changes


@pytest.mark.parametrize(
    "fault", ["cross_scope_reference", "unknown_view", "suppressed_source", "unsupported_role"]
)
def test_scope_coverage_and_source_lifecycle_invalidations_fail_closed(correction_case, fault):
    intake, snapshot, intent, review, anchors = correction_case
    first, *others = snapshot.references
    view, *views = snapshot.views
    source, *sources = snapshot.sources
    changes = {
        "cross_scope_reference": {
            "references": (
                first.model_copy(
                    update={
                        "target": ScopedGraph("foreign", _TARGET.graph_id),
                    }
                ),
                *others,
            )
        },
        "unknown_view": {"views": (view.model_copy(update={"state": "unknown"}), *views)},
        "suppressed_source": {
            "sources": (source.model_copy(update={"suppressed": True}), *sources)
        },
        "unsupported_role": {},
    }
    snapshot = snapshot.model_copy(update=changes[fault])
    decisions = review.decisions
    if fault == "unsupported_role":
        unsupported = decisions[0].model_copy(
            update={
                "reference": decisions[0].reference.model_copy(update={"path": ("unknown-role",)}),
            }
        )
        decisions = (unsupported, *decisions[1:])
    review = _make_review(snapshot, intent, anchors, decisions=decisions)
    result = _planner(intake, snapshot, review, anchors).preview(
        caller=_READ,
        target=_TARGET,
        intent=intent,
        review=review,
    )
    assert (result.status, result.reason) == (
        PreviewStatus.HELD,
        {
            "cross_scope_reference": "invalid_impact_inventory",
            "unknown_view": "dependent_view_coverage_incomplete",
            "suppressed_source": "source_unavailable_for_correction",
            "unsupported_role": "review_reference_mismatch",
        }[fault],
    )
    assert not result.changes and result.review is None


def test_access_denial_happens_before_catalog_read(correction_case):
    intake, snapshot, intent, review, anchors = correction_case
    catalog = _Catalog(snapshot)
    planner = _planner(
        intake, snapshot, review, anchors, catalog=catalog, authorize=_denied_authorization
    )
    with pytest.raises(IntakeDeniedError):
        planner.preview(caller=_READ, target=_TARGET, intent=intent, review=review)
    assert catalog.reads == 0


def test_changed_authorization_epoch_is_denied_before_preview_returns(correction_case):
    intake, snapshot, intent, review, anchors = correction_case
    calls = 0

    def changing_authorization(caller, target, operation, purpose):
        nonlocal calls
        calls += 1
        result = _authorization(caller, target, operation, purpose)
        if calls >= 3:
            return result.model_copy(update={"grant_epoch": "new-grant-epoch"})
        return result

    planner = _planner(intake, snapshot, review, anchors, authorize=changing_authorization)
    with pytest.raises(IntakeDeniedError):
        planner.preview(caller=_READ, target=_TARGET, intent=intent, review=review)


def test_independent_correction_grant_is_bound_and_rechecked(correction_case):
    intake, snapshot, intent, review, anchors = correction_case
    correction_epoch = "independent-write-grant"

    def authorize(caller, target, operation, purpose):
        result = _authorization(caller, target, operation, purpose)
        if operation == Operation.MEMORY_WRITE:
            result = result.model_copy(update={"grant_epoch": correction_epoch})
        return result

    planner = _planner(intake, snapshot, review, anchors, authorize=authorize)
    preview = planner.preview(caller=_READ, target=_TARGET, intent=intent, review=review)
    assert preview.status == PreviewStatus.REVIEWABLE
    assert preview.read_set.authorization_versions[1][0] == correction_epoch
    correction_epoch = "replacement-write-grant"
    assert not planner.is_current(preview, caller=_READ, intent=intent, review=review)


def test_preview_detects_stale_generation_and_is_idempotent_for_same_request(correction_case):
    intake, snapshot, intent, review, anchors = correction_case
    catalog = _Catalog(snapshot)
    planner = _planner(intake, snapshot, review, anchors, catalog=catalog)
    first = planner.preview(caller=_READ, target=_TARGET, intent=intent, review=review)
    replay = planner.preview(
        caller=_READ,
        target=_TARGET,
        intent=intent,
        review=review,
        previous_key=first.key,
    )
    assert replay == first

    class StaleCatalog(_Catalog):
        def read(self, target, intent, *, limit, timeout):
            result = super().read(target, intent, limit=limit, timeout=timeout)
            if self.reads == 2:
                changed = self.snapshot.model_copy(
                    update={"generation": self.snapshot.generation + 1}
                )
                return result.model_copy(
                    update={"generation": changed.generation, "snapshot": changed}
                )
            return result

    stale = CorrectionPlanner(
        StaleCatalog(snapshot), authorize=_authorization, ledger=planner._ledger
    ).preview(caller=_READ, target=_TARGET, intent=intent, review=review)
    assert stale.status == PreviewStatus.STALE
    assert stale.reason == "impact_snapshot_changed"


def test_changed_request_under_same_key_conflicts(correction_case):
    intake, snapshot, intent, review, anchors = correction_case
    planner = _planner(intake, snapshot, review, anchors)
    first = planner.preview(caller=_READ, target=_TARGET, intent=intent, review=review)
    changed = intent.model_copy(update={"reason": "Different correction"})
    conflict = planner.preview(
        caller=_READ,
        target=_TARGET,
        intent=changed,
        review=review,
        previous_key=first.key,
    )
    assert conflict.status == PreviewStatus.CONFLICT


def test_compensation_reverses_only_prior_moves_and_holds_stale_versions(correction_case):
    intake, base, _, _, anchors = correction_case
    prior = PriorCorrection(
        correction_id="correction:prior",
        from_entity="employee:original",
        to_entity="employee:merged",
        moves=(PriorMove(reference=_ROLE, assigned_version="role-v2"),),
    )
    snapshot = base.model_copy(
        update={
            "references": (
                base.references[0].model_copy(update={"version": "role-v2"}),
                base.references[1],
            ),
            "destination": EntityRevision(
                target=_TARGET,
                entity_id="employee:original",
                version="entity-v2",
                entity_type="person",
                lifecycle=LifecycleState.ACTIVE,
            ),
            "free_identifier": None,
            "prior": prior,
        }
    )
    intent = CorrectionIntent(
        request_key="request:compensate-1",
        entity_id="employee:merged",
        reason="Reverse only the reviewed earlier move",
        existing_destination="employee:original",
        compensates="correction:prior",
    )
    review = _make_review(
        snapshot,
        intent,
        anchors,
        decisions=(
            ReferenceReview(
                reference=_ROLE,
                expected_version="role-v2",
                disposition=Disposition.MOVE,
                proof=anchors[2],
            ),
        ),
    )
    result = _planner(intake, snapshot, review, anchors).preview(
        caller=_READ, target=_TARGET, intent=intent, review=review
    )
    changes = {change.before.key: change for change in result.changes}
    assert result.status == PreviewStatus.REVIEWABLE
    assert changes[_ROLE].disposition == Disposition.MOVE
    assert changes[_ROLE].proposed_entity_id == "employee:original"
    assert changes[_ROLE_2].disposition == Disposition.KEEP
    assert changes[_ROLE_2].proposed_entity_id == "employee:merged"

    changed = snapshot.model_copy(
        update={
            "references": (
                snapshot.references[0].model_copy(update={"version": "role-v3"}),
                snapshot.references[1],
            )
        }
    )
    stale_review = _make_review(changed, intent, anchors, decisions=review.decisions)
    stale = _planner(intake, changed, stale_review, anchors).preview(
        caller=_READ, target=_TARGET, intent=intent, review=stale_review
    )
    assert stale.status == PreviewStatus.HELD
    assert stale.reason == "compensation_conflict"


@pytest.mark.parametrize("failure", ["missing", "wrong_hash", "out_of_bounds"])
def test_m5_source_verification_blocks_untrusted_correction_proofs(correction_case, failure):
    intake, snapshot, intent, review, anchors = correction_case
    corrupt = review
    if failure == "wrong_hash":
        corrupt = review.model_copy(
            update={"destination_identity": replace(review.destination_identity, sha256="0" * 64)}
        )
    elif failure == "out_of_bounds":
        corrupt = review.model_copy(
            update={
                "destination_identity": replace(
                    review.destination_identity,
                    locator=Locator(
                        kind="source_byte_range",
                        coordinates={"byte_start": 0, "byte_end": len(_SOURCE_BYTES) + 1},
                    ),
                )
            }
        )
    if failure == "missing":
        corrupt = review.model_copy(
            update={
                "destination_identity": replace(
                    review.destination_identity, source_id="missing-source"
                )
            }
        )
    result = _planner(intake, snapshot, corrupt, anchors).preview(
        caller=_READ, target=_TARGET, intent=intent, review=corrupt
    )
    assert result.status == PreviewStatus.HELD


def test_live_m4_checks_scope_history_and_freshness_without_writing(correction_case):
    uri = os.environ.get("NEO4J_URI", "bolt://127.0.0.1:7687")
    if os.name != "nt" or not os.environ.get("NEO4J_PASSWORD") or not is_local_bolt_uri(uri):
        pytest.skip("requires the configured local Neo4j on Windows")
    database = os.environ.get("NEO4J_DATABASE", "neo4j")
    _, _, intent, _, _ = correction_case
    target = ScopedGraph(_TARGET.scope_id, uuid4().hex)
    other_graph = uuid4().hex
    with (
        GraphDatabase.driver(
            uri,
            auth=(os.getenv("NEO4J_USERNAME", "neo4j"), os.environ["NEO4J_PASSWORD"]),
            telemetry_disabled=True,
        ) as driver,
        driver.session(database=database) as session,
    ):
        catalog = Neo4jCorrectionCatalog(Neo4jEntityCatalog(driver, database=database))

        def inventory():
            nodes = session.run(
                "MATCH (n) WHERE n.graph_id IN $ids "
                "RETURN elementId(n) AS id, properties(n) AS p ORDER BY id",
                ids=[target.graph_id, other_graph],
            ).data()
            links = session.run(
                "MATCH (a:MemoryRecord)-[r]->(b:MemoryRecord) WHERE a.graph_id=$id "
                "RETURN a.memory_id AS source, b.memory_id AS target, type(r) AS relation "
                "ORDER BY source, target, relation",
                id=target.graph_id,
            ).data()
            return nodes, links

        session.run(
            "UNWIND $graphs AS g CREATE (:MemoryGraph {scope_id:g.scope, graph_id:g.id, "
            "directory_generation:7,lifecycle_state:'ACTIVE',topic_key:g.id})",
            graphs=[
                {"id": target.graph_id, "scope": target.scope_id},
                {"id": other_graph, "scope": "foreign"},
            ],
        ).consume()
        try:
            session.run(
                "CREATE (a:MemoryRecord {memory_id:$id+'-past',scope_id:$scope,graph_id:$id}), "
                "(b:MemoryRecord {memory_id:$id+'-current',scope_id:$scope,graph_id:$id}), "
                "(c:MemoryRecord {memory_id:$id+'-extension',scope_id:$scope,graph_id:$id}), "
                "(a)-[:UPDATES]->(b), (b)-[:EXTENDS]->(c)",
                id=target.graph_id,
                scope=target.scope_id,
            ).consume()
            before = inventory()
            assert {row["relation"] for row in before[1]} == {"UPDATES", "EXTENDS"}
            planner = CorrectionPlanner(catalog, authorize=_authorization)
            held = planner.preview(caller=_READ, target=target, intent=intent)
            assert (held.status, held.reason) == (PreviewStatus.HELD, "impact_coverage_unavailable")
            assert not held.changes and not held.approval_digest
            foreign = _caller(frozenset({"foreign"}), Operation.RECORD_READ)
            with pytest.raises(IntakeDeniedError):
                planner.preview(caller=foreign, target=target, intent=intent)
            outside = planner.preview(
                caller=_READ,
                target=ScopedGraph(target.scope_id, other_graph),
                intent=intent,
            )
            assert outside.reason == "target_unavailable"
            assert inventory() == before

            class GenerationChanged:
                def read(self, graph, request, *, limit, timeout):
                    result = catalog.read(graph, request, limit=limit, timeout=timeout)
                    session.run(
                        "MATCH (g:MemoryGraph {graph_id:$id,scope_id:$scope}) "
                        "SET g.directory_generation=8",
                        id=graph.graph_id,
                        scope=graph.scope_id,
                    ).consume()
                    return result

            stale = CorrectionPlanner(GenerationChanged(), authorize=_authorization).preview(
                caller=_READ,
                target=target,
                intent=intent,
            )
            assert stale.status == PreviewStatus.STALE and not stale.changes
            assert inventory()[1] == before[1]
        finally:
            session.run(
                "MATCH (n) WHERE n.graph_id IN $ids AND n.scope_id IN $scopes DETACH DELETE n",
                ids=[target.graph_id, other_graph],
                scopes=[target.scope_id, "foreign"],
            ).consume()
