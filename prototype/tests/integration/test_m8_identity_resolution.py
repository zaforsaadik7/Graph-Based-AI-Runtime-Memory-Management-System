"""Deterministic identity judgments over M7 evidence and scoped catalog fixtures."""

from dataclasses import fields, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest

from memory_service.core.contracts import Locator, ValidTime
from memory_service.core.entity_resolution.identity_evidence import (
    IDENTITY_COMPARISON_PURPOSE,
    CandidateEvidence,
    ComparatorConfig,
    ComparisonReply,
    IdentityAnchor,
    MentionReview,
    ReviewedAlias,
    ReviewReply,
)
from memory_service.core.entity_resolution.mentions import mentions_from_report
from memory_service.core.entity_resolution.models import (
    CatalogUnavailable,
    Identifier,
    ScopedGraph,
    SearchAlias,
    SearchLimits,
)
from memory_service.core.entity_resolution.resolution import IdentityOutcome, IdentityResolver
from memory_service.core.entity_resolution.review_ledger import (
    ApprovedFinding,
    ApprovedPassage,
    OfflineReviewLedger,
)
from memory_service.core.entity_resolution.search import CandidateSearch
from memory_service.core.extraction.adapter import FinishStatus
from memory_service.core.source_intake import IntakeDeniedError

from .test_m7_evidence_verification import _accept, _turn, _verify
from .test_m7_evidence_verification import pipeline as pipeline
from .test_m7_offline_extraction import _FACT, _PLAN, _body, _extract, _fact_payload, _propose
from .test_m7_provider_recovery import (
    _Clock,
    _rate,
    _recovery,
    _response,
    _Script,
    _service,
    _start,
)
from .test_m8_candidate_search import _READ, _TARGET, _Catalog, _entry, _fact, _found

_EMPLOYEE_ID = Identifier("northstar:staff-id", "EMP-731")
_OTHER_ID_SYSTEM = Identifier("fieldnote:staff-id", "EMP-731")
_MATCH = IdentityOutcome.MATCH_EXISTING
_PROPOSE = IdentityOutcome.PROPOSE_NEW
_HOLD = IdentityOutcome.UNRESOLVED


def _catalog(entries=(), **kwargs):
    catalog = _Catalog(entries, **kwargs)
    catalog.slice = replace(
        catalog.slice,
        covered_entity_types=frozenset({"test"}),
        stable_namespaces=frozenset({_EMPLOYEE_ID.namespace, _OTHER_ID_SYSTEM.namespace}),
    )
    return catalog


def _subject(report):
    return next(mention for mention in mentions_from_report(report) if mention.role == "subject")


def _review(report, **kwargs):
    mention = _subject(report)
    anchor = IdentityAnchor(
        _TARGET,
        mention.source_id,
        mention.source_digest,
        "source:original-origin",
        mention.locator,
        mention.selector_version,
    )
    return MentionReview(mention.mention_id, anchor, "test", **kwargs)


def _anchor(mention, key):
    return IdentityAnchor(
        _TARGET,
        f"source:{key}",
        sha256(key.encode()).hexdigest(),
        f"origin:{key}",
        mention.locator,
        mention.selector_version,
    )


class _Reviewed:
    def __init__(self, findings):
        self.findings = findings
        self.requests = []

    def review(self, request, *, timeout):
        assert timeout > 0
        self.requests.append(request)
        return ReviewReply(request.review_id, tuple(self.findings(request)))


class _Comparator:
    def __init__(self, reply):
        self.reply = reply
        self.requests = []

    def compare(self, request, *, timeout):
        assert timeout > 0
        self.requests.append(request)
        return self.reply(request)


class _FixtureAuthority:
    """Synthetic policy fixtures. M5 approval and readback are exercised separately."""

    reviewer_id = "unit-test-fixture"
    version = "v1"

    def verify_mention(self, caller, review, *, timeout):
        return True

    def verify_candidates(self, caller, request, findings, *, timeout):
        return True


_FIXTURE_AUTHORITY = _FixtureAuthority()


def _resolver(
    catalog,
    *,
    refresh=None,
    recovery=None,
    search_limits=None,
    utcnow=None,
    evidence_authority=_FIXTURE_AUTHORITY,
    **kwargs,
):
    return IdentityResolver(
        CandidateSearch(
            catalog,
            refresh_access=refresh or (lambda caller, target: caller.access),
            recovery=recovery,
            limits=search_limits,
            utcnow=utcnow,
        ),
        evidence_authority=evidence_authority,
        **kwargs,
    )


def _resolve(resolver, report, review=None, *, caller=_READ, target=_TARGET, recovery_handle=None):
    return resolver.resolve(
        report=report,
        target=target,
        caller=caller,
        recovery_handle=recovery_handle,
        reviewed_mentions={review.mention_id: review} if review is not None else None,
    )


def _decision(batch, role="subject"):
    (decision,) = [item for item in batch.decisions if item.mention.role == role]
    return decision


def _time(year, month=1, day=1, **kwargs):
    return ValidTime(start=datetime(year, month, day, tzinfo=UTC), precision="exact", **kwargs)


def _alias_case(*, competing=True, alias=None, reference_time=None, claim_time=None):
    alias = alias or SearchAlias(
        "Mira", datetime(2025, 1, 1, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC)
    )
    report = _fact("Mira")
    if claim_time:
        report = replace(report, outcomes=(replace(report.outcomes[0], valid_time=claim_time),))
    review = _review(report, reference_time=reference_time, distinct_named_entity=True)
    entities = [_entry("first", "Maya", aliases=(alias,))]
    if competing:
        entities.append(_entry("namesake", "Mira"))
    catalog = _catalog(entities)

    def findings(request):
        for item in request.candidates:
            if item.entity.entity_id == "first":
                yield CandidateEvidence(
                    "first",
                    alias=ReviewedAlias(alias, _anchor(request.mention, "alias")),
                    distinguishing=_anchor(request.mention, "independent"),
                )
            else:
                yield CandidateEvidence(item.entity.entity_id)

    return catalog, report, review, findings


def test_same_name_different_issuers_and_ids_resolve_only_the_attested_binding():
    report = _fact(_EMPLOYEE_ID.value)
    catalog = _catalog(
        (
            _entry("arif", "Arif Chowdhury", identifiers=(_EMPLOYEE_ID,)),
            _entry(
                "arman",
                "Arif Chowdhury",
                identifiers=(Identifier(_EMPLOYEE_ID.namespace, "EMP-846"),),
            ),
            _entry("another-issuer", "Arif Chowdhury", identifiers=(_OTHER_ID_SYSTEM,)),
        )
    )
    assert _decision(_resolve(_resolver(catalog), report)).outcome == _HOLD
    reviewer = _Reviewed(
        lambda request: (
            CandidateEvidence("arif", identifier=_anchor(request.mention, "staff-register")),
        )
    )
    resolver = _resolver(catalog, reviewer=reviewer)
    review = _review(report, identifier=_EMPLOYEE_ID)
    batch = _resolve(resolver, report, review)
    decision = _decision(batch)
    assert (decision.outcome, decision.entity_id) == (_MATCH, "arif")
    assert batch.fence.target == _TARGET and batch.fence.generation == 7
    assert batch.fence.grant_epoch == _READ.access.grant_epoch
    assert batch.fence.source_digest == report.evidence.source_digest.value
    assert batch.fence.extraction_id == report.request_id
    assert batch.fence.parser_configuration_version == "v1"
    assert (
        decision.candidate_snapshot
        and decision.source_anchors[1].source_id == "source:staff-register"
    )
    assert decision.mention.locator.coordinates["byte_end"] == 7
    assert decision == _decision(_resolve(resolver, report, review))
    assert resolver.is_current(_READ, batch.fence)


@pytest.mark.parametrize("duplicate_state", ["resolved", "pending"])
def test_same_identifier_appearing_twice_is_held(duplicate_state):
    catalog = _catalog(
        (
            _entry("first", "Arif", identifiers=(_EMPLOYEE_ID,)),
            _entry("second", "Arman", identifiers=(_EMPLOYEE_ID,), state=duplicate_state),
        )
    )
    report = _fact(_EMPLOYEE_ID.value)
    decision = _decision(
        _resolve(_resolver(catalog), report, _review(report, identifier=_EMPLOYEE_ID))
    )
    assert (decision.outcome, decision.reason) == (_HOLD, "identifier_collision")


@pytest.mark.parametrize("scenario", ["untrusted_namespace", "pending", "wrong_type", "copied_id"])
def test_identifier_requires_issuer_type_resolved_status_and_independent_evidence(scenario):
    report = _fact(_EMPLOYEE_ID.value)
    source_review = _review(report, identifier=_EMPLOYEE_ID)
    entry = _entry(
        "first",
        "Arif",
        identifiers=(_EMPLOYEE_ID,),
        state=("pending" if scenario == "pending" else "resolved"),
    )
    if scenario == "wrong_type":
        entry = replace(entry, node=entry.node.model_copy(update={"entity_type": "project"}))
    catalog = _catalog((entry,))
    if scenario == "untrusted_namespace":
        catalog.slice = replace(catalog.slice, stable_namespaces=frozenset())
    proof = source_review.anchor if scenario == "copied_id" else _anchor(_subject(report), "id")
    resolver = _resolver(
        catalog, reviewer=_Reviewed(lambda _: (CandidateEvidence("first", identifier=proof),))
    )
    assert _decision(_resolve(resolver, report, source_review)).outcome == _HOLD


@pytest.mark.parametrize(
    ("reference", "expected"),
    [
        (None, _HOLD),
        (_time(2025), _MATCH),
        (_time(2026), _MATCH),
        (_time(2027), _HOLD),
        (_time(2026, end=datetime(2027, 1, 1, tzinfo=UTC)), _HOLD),
        (ValidTime(start=datetime(2026, 1, 1, tzinfo=UTC), precision="approximate"), _HOLD),
    ],
)
def test_alias_uses_reviewed_reference_date_and_half_open_interval(reference, expected):
    catalog, report, review, findings = _alias_case(
        reference_time=reference, claim_time=_time(2023), competing=False
    )
    decision = _decision(_resolve(_resolver(catalog, reviewer=_Reviewed(findings)), report, review))
    assert decision.outcome == expected
    assert decision.mention.valid_time == _time(2023)


@pytest.mark.parametrize(
    "scenario",
    [
        "same_origin",
        "same_source",
        "copied_bytes",
        "wrong_graph",
        "foreign_scope",
        "wrong_alias_interval",
        "wrong_review",
        "contradiction",
        "missing_candidate",
    ],
)
def test_alias_proof_cannot_be_copied_forged_incomplete_or_conflicting(scenario):
    catalog, report, review, base = _alias_case(reference_time=_time(2026))

    class Review:
        def review(self, request, *, timeout):
            findings = list(base(request))
            first = next(item for item in findings if item.entity_id == "first")
            index = findings.index(first)
            if scenario in {
                "same_origin",
                "same_source",
                "copied_bytes",
                "wrong_graph",
                "foreign_scope",
            }:
                changes = {
                    "same_origin": {"origin_id": review.anchor.origin_id},
                    "same_source": {"source_id": review.anchor.source_id},
                    "copied_bytes": {"sha256": review.anchor.sha256},
                    "wrong_graph": {"target": ScopedGraph(_TARGET.scope_id, "other")},
                    "foreign_scope": {"target": ScopedGraph("foreign", _TARGET.graph_id)},
                }
                findings[index] = replace(
                    first, distinguishing=replace(first.distinguishing, **changes[scenario])
                )
            elif scenario == "wrong_alias_interval":
                findings[index] = replace(
                    first, alias=replace(first.alias, alias=SearchAlias("Mira", timeless=True))
                )
            elif scenario == "contradiction":
                findings[index] = replace(
                    first, contradictions=(_anchor(request.mention, "conflict"),)
                )
            elif scenario == "missing_candidate":
                findings = [first]
            return ReviewReply(
                "another-observation" if scenario == "wrong_review" else request.review_id,
                tuple(findings),
            )

    decision = _decision(_resolve(_resolver(catalog, reviewer=Review()), report, review))
    assert (decision.outcome, decision.entity_id) == (_HOLD, None)
    if scenario == "contradiction":
        assert decision.reason == "conflicting_identity_evidence"


@pytest.mark.parametrize(
    ("scenario", "expected"),
    [
        ("empty", _PROPOSE),
        ("capped", _HOLD),
        ("stale", _HOLD),
        ("unavailable", _HOLD),
        ("timeout", _HOLD),
        ("metadata", _HOLD),
        ("type_coverage", _HOLD),
        ("partial", _HOLD),
        ("weak_alternative", _HOLD),
        ("pending_alternative", _HOLD),
        ("legacy_alias", _HOLD),
        ("unreviewed", _HOLD),
        ("exact_name", _HOLD),
        ("identifier_not_in_source", _HOLD),
    ],
)
def test_creation_requires_positive_distinction_and_fresh_authoritative_absence(scenario, expected):
    report = _fact()
    catalog = _catalog(capped=scenario == "capped", current=8 if scenario == "stale" else 7)
    if scenario == "partial":
        report = replace(report, evidence=replace(report.evidence, status="partial"))
    review = _review(
        report,
        distinct_named_entity=scenario != "unreviewed",
        identifier=_EMPLOYEE_ID if scenario == "identifier_not_in_source" else None,
    )
    if scenario == "metadata":
        catalog.slice = replace(catalog.slice, has_identity_metadata=False)
    elif scenario == "type_coverage":
        catalog.slice = replace(catalog.slice, covered_entity_types=frozenset({"different"}))
    elif scenario == "weak_alternative":
        catalog.slice = replace(catalog.slice, entries=(_entry("a", "Project Altas"),))
    elif scenario == "pending_alternative":
        catalog.slice = replace(
            catalog.slice, entries=(_entry("a", "Project Atlas", state="pending"),)
        )
    elif scenario == "legacy_alias":
        catalog.slice = replace(
            catalog.slice, entries=(_entry("a", "Old project", names=("Project Atlas",)),)
        )
    elif scenario == "exact_name":
        catalog.slice = replace(catalog.slice, entries=(_entry("a", "Project Atlas"),))
    elif scenario in {"timeout", "unavailable"}:

        def fail(*_args, **_kwargs):
            raise TimeoutError if scenario == "timeout" else CatalogUnavailable

        catalog.fetch = fail
    decision = _decision(_resolve(_resolver(catalog), report, review))
    assert decision.outcome == expected and decision.entity_id is None
    if expected == _PROPOSE:
        assert decision.source_anchors == (review.anchor,)


def test_no_usable_mentions_means_no_decisions_or_catalog_lookup():
    catalog = _catalog()
    report = replace(_fact(), status="complete_empty", outcomes=())
    batch = _resolve(_resolver(catalog), report)
    assert not batch.decisions and batch.fence.generation is None and not catalog.calls


def test_report_can_hold_one_role_while_preserving_verified_sibling_evidence():
    report = _fact(_EMPLOYEE_ID.value, object_name=_EMPLOYEE_ID.value)
    assert len(tuple(mentions_from_report(report))) == 2
    assert all(item.locator is None for item in mentions_from_report(report))
    batch = _resolve(_resolver(_catalog()), report)
    assert len(batch.decisions) == 2
    assert {item.mention.role for item in batch.decisions} == {"subject", "object"}
    assert len({item.operation_id for item in batch.decisions}) == 2
    assert all(item.outcome == _HOLD for item in batch.decisions)

    report = _fact(_EMPLOYEE_ID.value)
    report = replace(report, evidence=replace(report.evidence, status="partial"))
    catalog = _catalog((_entry("first", "Arif", identifiers=(_EMPLOYEE_ID,)),))
    resolver = _resolver(
        catalog,
        reviewer=_Reviewed(
            lambda request: (CandidateEvidence("first", identifier=_anchor(request.mention, "id")),)
        ),
    )
    review = _review(report, identifier=_EMPLOYEE_ID)
    batch = _resolve(resolver, report, review)
    assert _decision(batch).outcome == _MATCH
    assert _decision(batch, role="object").outcome == _HOLD
    assert batch.issues == ("extraction_coverage_incomplete",)


def test_recovered_child_requires_complete_parent_to_propose_a_new_identity():
    clock = _Clock()
    fact = _propose("fact_claim", _FACT, _fact_payload())
    runner = _recovery(
        _Script(
            _response(FinishStatus.INCOMPLETE),
            _response(body=_body(fact)),
            _rate("6"),
            _response(),
        ),
        clock=clock,
        independent=lambda _: frozenset({"u0", "u1"}),
    )
    partial = _start(runner, _FACT, _PLAN)
    report = partial.results[0].report
    review = _review(report, distinct_named_entity=True)
    resolver = _resolver(_catalog(), recovery=runner)
    assert _decision(_resolve(resolver, report, review)).outcome == _HOLD
    assert _decision(
        _resolve(resolver, report, review, recovery_handle=partial.handle)
    ).outcome == (_HOLD)
    forged = replace(
        partial,
        handle=replace(partial.handle, evidence_manifest=partial.handle.evidence_manifest[:1]),
        status="complete",
        terminal=True,
        remaining_units=(),
    )
    assert forged.source_coverage == "complete"
    with pytest.raises(IntakeDeniedError, match="recovery handle does not match"):
        _resolve(resolver, report, review, recovery_handle=forged)
    assert _decision(_resolve(resolver, report, review, recovery_handle=forged.handle)).outcome == (
        _HOLD
    )

    clock.now = 6
    runner.resume(partial.handle, caller=_READ)
    complete = runner.observe(partial.handle, caller=_READ)
    assert complete.source_coverage == "complete"
    assert _decision(
        _resolve(resolver, report, review, recovery_handle=partial.handle)
    ).outcome == (_PROPOSE)
    assert runner.observe(partial.handle, caller=_READ).attempts == complete.attempts

    with pytest.raises(IntakeDeniedError, match="does not contain"):
        _resolve(resolver, replace(report), review, recovery_handle=partial.handle)
    with pytest.raises(IntakeDeniedError, match="recovery handle does not match"):
        _resolve(resolver, report, review, recovery_handle=complete)
    wrong_digest = replace(partial.handle, source_digest="0" * 64)
    assert _decision(_resolve(resolver, report, review, recovery_handle=wrong_digest)).outcome == (
        _HOLD
    )


def test_windows_partial_recovery_keeps_verified_match_without_justifying_a_new_entity(pipeline):
    intake, _ = pipeline
    text = f"{_EMPLOYEE_ID.value} uses Python."
    receipt = _accept(
        intake,
        _turn(text) + b'\n{"text":"escaped\\nassertion"}',
        filename="identity-recovery-partial.jsonl",
        media="application/jsonl",
    )

    def respond(request, context):
        (unit,) = request.units
        fact = _propose(
            "fact_claim", text, _fact_payload(subject=_EMPLOYEE_ID.value), unit_id=unit.unit_id
        )
        return _response(body=_body(fact))(request, context)

    runner = _recovery(_Script(respond), evidence=_service(intake))
    recovery = runner.start(caller=_READ, intake_id=receipt.intake_id, scope_id=_TARGET.scope_id)
    report = recovery.results[0].report
    assert report.status == "eligible" and recovery.source_coverage == "incomplete"
    catalog = _catalog((_entry("first", "Arif", identifiers=(_EMPLOYEE_ID,)),))
    resolver = _resolver(
        catalog,
        recovery=runner,
        reviewer=_Reviewed(
            lambda request: (CandidateEvidence("first", identifier=_anchor(request.mention, "id")),)
        ),
    )
    match = _resolve(
        resolver, report, _review(report, identifier=_EMPLOYEE_ID), recovery_handle=recovery.handle
    )
    assert _decision(match).outcome == _MATCH
    assert match.issues == ("extraction_coverage_incomplete",)
    new = _resolve(
        _resolver(_catalog(), recovery=runner),
        report,
        _review(report, distinct_named_entity=True),
        recovery_handle=recovery.handle,
    )
    assert _decision(new).outcome == _HOLD


def test_reparse_preserves_logical_source_operation_and_binds_new_observation():
    report = _fact()
    resolver = _resolver(_catalog())
    first = _decision(_resolve(resolver, report, _review(report, distinct_named_entity=True)))
    evidence = replace(
        report.evidence,
        parser_run=report.evidence.parser_run.model_copy(update={"run_id": "reparse"}),
    )
    reparsed = replace(report, evidence=evidence, request_id="re-extract")
    second = _decision(_resolve(resolver, reparsed, _review(reparsed, distinct_named_entity=True)))
    assert first.outcome == second.outcome == _PROPOSE
    assert first.operation_id == second.operation_id
    assert first.mention.mention_id != second.mention.mention_id
    assert first.decision_id != second.decision_id
    changed = _decision(_resolve(resolver, report, _review(report, distinct_named_entity=False)))
    assert first.operation_id == changed.operation_id and first.decision_id != changed.decision_id


@pytest.mark.parametrize(
    ("mode", "outcome"),
    [
        ("valid", _MATCH),
        ("malformed", _HOLD),
        ("out_of_set", _HOLD),
        ("disagrees", _HOLD),
        ("invented_citation", _HOLD),
        ("wrong_observation", _HOLD),
        ("timeout", _HOLD),
        ("denied", _HOLD),
        ("revoked", _HOLD),
        ("revoked_at_release", _HOLD),
        ("abstains", _HOLD),
    ],
)
def test_offline_comparator_can_only_confirm_supplied_evidence(mode, outcome):
    catalog, report, review, findings = _alias_case(reference_time=_time(2026))

    def respond(request):
        assert {item.name for item in fields(request)} == {
            "review_id",
            "wording",
            "role",
            "reference_time",
            "candidates",
            "supported_entity_id",
            "allowed_evidence_ids",
        }
        if mode == "timeout":
            raise TimeoutError
        if mode == "malformed":
            return {"entity_id": request.supported_entity_id}
        result = ComparisonReply(
            request.review_id, request.supported_entity_id, request.allowed_evidence_ids
        )
        if mode == "out_of_set":
            return replace(result, entity_id="outside")
        if mode == "disagrees":
            return replace(result, entity_id="namesake")
        if mode == "abstains":
            return replace(result, entity_id=None)
        if mode == "invented_citation":
            return replace(result, evidence_ids=("invented", *result.evidence_ids[1:]))
        if mode == "wrong_observation":
            return replace(result, review_id="another-review")
        return result

    model = _Comparator(respond)
    authorization_checks = 0

    def authorize(caller, target, recipient, purpose):
        nonlocal authorization_checks
        authorization_checks += 1
        assert (target, recipient, purpose) == (
            _TARGET,
            "offline-fixture",
            IDENTITY_COMPARISON_PURPOSE,
        )
        if mode == "revoked_at_release":
            return authorization_checks < 3
        return mode != "denied" and not (mode == "revoked" and model.requests)

    config = ComparatorConfig(
        model, authorize, "offline-fixture", "fixture-model.v1", "local-only.v1"
    )
    batch = _resolve(
        _resolver(catalog, reviewer=_Reviewed(findings), comparator=config),
        report,
        review,
    )
    assert _decision(batch).outcome == outcome
    assert batch.fence.comparator_versions == ("fixture-model.v1", "local-only.v1")
    assert batch.fence.comparator_destination == ("offline-fixture", IDENTITY_COMPARISON_PURPOSE)
    assert len(model.requests) == (0 if mode == "denied" else 1)


def test_candidate_cap_and_scope_block_comparison():
    catalog, report, review, findings = _alias_case(reference_time=_time(2026))
    model = _Comparator(lambda request: pytest.fail("must not compare"))
    config = ComparatorConfig(model, lambda *args: True, "offline-fixture", "fixture", "policy")
    resolver = _resolver(
        catalog,
        reviewer=_Reviewed(findings),
        comparator=config,
        search_limits=SearchLimits(candidates_per_mention=1),
    )
    assert _decision(_resolve(resolver, report, review)).issues == ("candidate_limit",)
    catalog.slice = replace(
        catalog.slice,
        entries=(_entry("foreign", "Mira", target=ScopedGraph("elsewhere", "another-graph")),),
    )
    assert "invalid_catalog_boundary" in _resolve(resolver, report, review).issues
    assert not model.requests


def test_alias_change_during_review_blocks_comparator_dispatch():
    catalog, report, review, findings = _alias_case(reference_time=_time(2026))

    def change_snapshot(request):
        catalog.current += 1
        return findings(request)

    comparator = _Comparator(lambda _: pytest.fail("a stale search must not reach comparison"))
    config = ComparatorConfig(
        comparator, lambda *args: True, "offline-fixture", "fixture", "policy"
    )
    resolver = _resolver(catalog, reviewer=_Reviewed(change_snapshot), comparator=config)
    decision = _decision(_resolve(resolver, report, review))
    assert (decision.outcome, decision.reason) == (_HOLD, "resolution_snapshot_stale")
    assert not comparator.requests


@pytest.mark.parametrize(
    ("failure", "reason"),
    [(TimeoutError, "candidate_review_timeout"), (OSError, "candidate_review_unavailable")],
)
def test_missing_review_backend_keeps_possible_match_unresolved(failure, reason):
    catalog, report, review, _ = _alias_case(reference_time=_time(2026))

    def fail(_request):
        raise failure

    batch = _resolve(_resolver(catalog, reviewer=_Reviewed(fail)), report, review)
    assert (_decision(batch).outcome, _decision(batch).reason) == (_HOLD, reason)


@pytest.mark.parametrize(
    "change", ["concurrent_identity_change", "lost_catalog", "grant_revocation", "late"]
)
def test_change_after_review_discards_prepared_decision(change):
    catalog, report, review, findings = _alias_case(reference_time=_time(2026), competing=False)
    current_time = 0.0
    revoked = False

    def review_findings(request):
        nonlocal current_time, revoked
        if change == "concurrent_identity_change":
            catalog.current += 1
        elif change == "lost_catalog":
            catalog.current = None
        elif change == "grant_revocation":
            revoked = True
        else:
            current_time = 30
        return findings(request)

    resolver = _resolver(
        catalog,
        reviewer=_Reviewed(review_findings),
        clock=lambda: current_time,
        refresh=lambda caller, target: (
            caller.access.model_copy(update={"grant_epoch": "new-epoch"})
            if revoked
            else caller.access
        ),
    )
    if change == "grant_revocation":
        with pytest.raises(IntakeDeniedError):
            _resolve(resolver, report, review)
    else:
        decision = _decision(_resolve(resolver, report, review))
        assert decision.outcome == _HOLD and not decision.source_anchors
        expected = "resolution_timeout" if change == "late" else "resolution_snapshot_stale"
        assert decision.reason == expected


def test_prepared_proposal_cannot_be_reused_after_concurrent_insertion_or_grant_change():
    report = _fact()
    catalog = _catalog()
    resolver = _resolver(catalog)
    initial = _resolve(resolver, report, _review(report, distinct_named_entity=True))
    assert _decision(initial).outcome == _PROPOSE
    catalog.current += 1
    catalog.slice = replace(
        catalog.slice, generation=catalog.current, entries=(_entry("created", "Project Atlas"),)
    )
    assert not resolver.is_current(_READ, initial.fence)
    assert (
        _decision(_resolve(resolver, report, _review(report, distinct_named_entity=True))).outcome
        == _HOLD
    )
    changed = _READ.model_copy(
        update={"access": _READ.access.model_copy(update={"grant_epoch": "changed"})}
    )
    with pytest.raises(IntakeDeniedError):
        resolver.is_current(changed, initial.fence)


def test_expired_delegation_cannot_dispatch_search_or_review():
    now = datetime(2026, 1, 1, tzinfo=UTC)
    principal = _READ.principal.model_copy(
        update={
            "delegated_by_principal_id": "delegator",
            "delegation_id": "delegation",
            "delegation_expires_at": now - timedelta(seconds=1),
        }
    )
    caller = _READ.model_copy(
        update={
            "principal": principal,
            "access": _READ.access.model_copy(update={"principal": principal}),
        }
    )
    catalog = _catalog()
    resolver = _resolver(catalog, utcnow=lambda: now)
    with pytest.raises(IntakeDeniedError):
        _resolve(resolver, _fact(), caller=caller)
    assert not catalog.calls


@pytest.fixture
def reviewed_original(pipeline):
    intake, parse = pipeline
    source = b"EMP-731 uses Python."
    verified = _verify(intake, parse(source))
    (block,) = verified.blocks
    report = _extract(
        verified,
        _propose(
            "fact_claim",
            source.decode(),
            _fact_payload(subject=_EMPLOYEE_ID.value),
            unit_id=block.unit_id,
        ),
    )
    mention = _subject(report)
    review = _review(report, identifier=_EMPLOYEE_ID, distinct_named_entity=True)
    passage = ApprovedPassage(review.anchor, sha256(b"EMP-731").hexdigest())
    return intake, report, mention, review, passage


@pytest.mark.parametrize(
    ("change", "outcome"),
    [
        ("none", _PROPOSE),
        ("changed_distinctness", _HOLD),
        ("changed_time", _HOLD),
        ("wrong_passage_hash", _HOLD),
        ("no_ledger", _HOLD),
    ],
)
def test_distinctness_and_time_require_exact_review_and_original_m5_bytes(
    reviewed_original, change, outcome
):
    intake, report, _, review, passage = reviewed_original
    approved = (
        replace(review, distinct_named_entity=False) if change == "changed_distinctness" else review
    )
    proposed = replace(review, reference_time=_time(2025)) if change == "changed_time" else review
    if change == "wrong_passage_hash":
        passage = replace(passage, passage_sha256=sha256(b"other words").hexdigest())
    authority = OfflineReviewLedger("reviewer-01", "review.v1", intake, (approved,), (), (passage,))
    resolver = _resolver(
        _catalog(),
        evidence_authority=None if change == "no_ledger" else authority,
    )
    batch = _resolve(resolver, report, proposed)
    assert _decision(batch).outcome == outcome
    if outcome == _PROPOSE:
        assert batch.fence.evidence_authority == ("reviewer-01", "review.v1")
        assert _decision(batch).source_anchors == (review.anchor,)


@pytest.mark.parametrize(
    ("change", "outcome"),
    [
        ("none", _MATCH),
        ("missing_source", _HOLD),
        ("incorrect_digest", _HOLD),
        ("out_of_range", _HOLD),
        ("unsupported_claim", _HOLD),
        ("wrong_generation", _HOLD),
    ],
)
def test_candidate_judgment_must_be_approved_and_point_to_real_m5_source(
    reviewed_original, change, outcome
):
    intake, report, mention, review, passage = reviewed_original
    register = b"Employee register: EMP-731 identifies Arif Chowdhury."
    receipt = _accept(intake, register, filename="staff-2026.txt")
    locator = Locator(
        kind="source_byte_range",
        coordinates={"byte_start": 0, "byte_end": len(register) + (change == "out_of_range")},
    )
    digest = sha256(b"wrong" if change == "incorrect_digest" else register).hexdigest()
    anchor = IdentityAnchor(
        _TARGET,
        "nonexistent" if change == "missing_source" else receipt.source_id,
        digest,
        "independent-register-origin",
        locator,
        mention.selector_version,
    )
    finding = CandidateEvidence("arif", identifier=anchor)
    catalog = _catalog((_entry("arif", "Arif Chowdhury", identifiers=(_EMPLOYEE_ID,)),))
    search = CandidateSearch(catalog, refresh_access=lambda caller, target: caller.access)
    result = search.search(
        caller=_READ,
        target=_TARGET,
        report=report,
        identifiers={review.mention_id: _EMPLOYEE_ID},
        identity_lookup=True,
    )
    _, candidates = _found(result)
    authority = OfflineReviewLedger(
        "reviewer-01",
        "review.v1",
        intake,
        (review,),
        (
            ApprovedFinding(
                6 if change == "wrong_generation" else 7,
                mention.mention_id,
                candidates["arif"],
                CandidateEvidence("arif") if change == "unsupported_claim" else finding,
            ),
        ),
        (passage, ApprovedPassage(anchor, sha256(register).hexdigest())),
    )
    resolver = _resolver(
        catalog, evidence_authority=authority, reviewer=_Reviewed(lambda _: (finding,))
    )
    assert _decision(_resolve(resolver, report, review)).outcome == outcome
