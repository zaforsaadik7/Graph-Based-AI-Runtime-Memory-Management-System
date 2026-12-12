"""Exercise the authorized source-to-admission boundary with deterministic offline proofs."""

from dataclasses import replace
from datetime import UTC, datetime
from io import BytesIO

import pytest

from memory_service.core.admission.contracts import AuthorshipDecision, LifecycleDecision
from memory_service.core.admission.service import AdmissionService
from memory_service.core.contracts import (
    AuthorizationOutcome,
    LifecycleState,
    Operation,
    Provenance,
)
from memory_service.core.entity_resolution.identity_evidence import (
    CandidateEvidence,
    IdentityAnchor,
    MentionReview,
)
from memory_service.core.extraction.adapter import AdapterReply, FinishStatus
from memory_service.core.extraction.evidence import EvidenceVerificationService
from memory_service.core.extraction.service import ExtractionService
from memory_service.core.parsing.registry import build_default_registry
from memory_service.core.parsing.service import ParserService
from memory_service.core.record_schemas import (
    EntityMentionValue,
    RecordReferenceValue,
    UnknownArgumentValue,
)
from memory_service.core.source_intake import IntakeDeniedError

from .test_m7_evidence_verification import _READ, _SCOPE, _WRITE, _turn
from .test_m7_evidence_verification import pipeline as pipeline
from .test_m7_offline_extraction import (
    _FACT,
    _PLAN,
    _PREFERENCE,
    _TRANSFER,
    _TRANSFER_REGISTRY,
    _body,
    _fact_payload,
    _plan,
    _preference,
    _propose,
    _transfer_fact,
)
from .test_m7_provider_recovery import _recovery, _response, _Script
from .test_m8_candidate_search import _TARGET, _entry
from .test_m8_identity_resolution import (
    _EMPLOYEE_ID,
    _anchor,
    _catalog,
    _FixtureAuthority,
    _resolver,
    _Reviewed,
)

_NOW = datetime(2026, 12, 11, tzinfo=UTC)
_AUTHOR = _WRITE.principal.model_copy(update={"principal_id": "user:maya"})


class _Adapter:
    name, version, model = "m9-test-extractor", "v1", "offline"

    def __init__(self, proposals):
        self.proposals = proposals
        self.calls = 0

    def extract(self, request):
        self.calls += 1
        return AdapterReply(FinishStatus.COMPLETE, _body(*self.proposals(request.units)))


def _fact(units):
    (unit,) = units
    return (_propose("fact_claim", unit.text, _fact_payload(), unit_id=unit.unit_id),)


def _review(caller, target, mentions, *, timeout):
    return {
        item.mention_id: MentionReview(
            item.mention_id,
            IdentityAnchor(
                target,
                item.source_id,
                item.source_digest,
                "fixture:origin",
                item.locator,
                item.selector_version,
            ),
            "test",
            distinct_named_entity=True,
        )
        for item in mentions
    }


class _Scenario:
    def __init__(
        self,
        intake,
        *,
        text=_FACT,
        additional_texts=(),
        real_windows=False,
        proposals=_fact,
        provenance=None,
        binary=False,
    ):
        self.intake = intake
        self.author = _AUTHOR
        self.author_role = "user"
        self.author_origin = "registered:chat-client"
        self.turn_id = "turn:4"
        self.proofs = []
        self.lifecycle_reads = []
        self.lifecycle_changes = {}
        self.authorization = []
        self.override_grant = None
        self.mutate_authorship = None
        self.receipt = intake.accept(
            caller=_WRITE,
            scope_id=_SCOPE,
            idempotency_key="m9-fixture",
            stream=BytesIO(
                b"\x00\xfe\x03"
                if binary
                else b"\n".join(
                    _turn(item, speaker="unverified display name")
                    for item in (text, *additional_texts)
                )
            ),
            declared_media_type="application/octet-stream" if binary else "application/jsonl",
            source_metadata={"filename": "input.bin" if binary else "input.jsonl"},
            provenance=provenance
            or Provenance(
                kind="conversation_turn",
                actor_id=_AUTHOR.principal_id,
                turn_id=self.turn_id,
                source_system=self.author_origin,
            ),
        )
        self.adapter = _Adapter(proposals)
        parser = ParserService(
            intake,
            build_default_registry(),
            test_adapter_executor=None
            if real_windows
            else (lambda adapter, body, context: adapter.parse(body, context)),
        )
        self.extractor = ExtractionService(
            EvidenceVerificationService(intake, parser), self.adapter
        )
        self.resolver = _resolver(_catalog())

    def authorize(self, caller, target, operation, purpose, *, timeout):
        assert target == _TARGET and purpose == "memory-write-admission" and timeout > 0
        self.authorization.append((operation, self.adapter.calls))
        result = caller.access.model_copy(update={"operation": operation})
        return self.override_grant(result) if self.override_grant else result

    def lifecycle(self, caller, target, subject, *, timeout):
        assert caller.access.operation == Operation.RECORD_READ and timeout > 0
        self.lifecycle_reads.append(subject)
        decision = LifecycleDecision(
            target, subject, "life:v1", "complete", LifecycleState.ACTIVE, True, True, False
        )
        change = self.lifecycle_changes.get((subject.kind, subject.item_id))
        return change(decision) if change else decision

    def authorship(self, caller, key, *, timeout):
        self.proofs.append(key)
        assert caller.access.operation == Operation.RECORD_READ and timeout > 0
        decision = AuthorshipDecision(
            key, self.author_role, "source-role:v1", self.author, self.author_origin, self.turn_id
        )
        return self.mutate_authorship(decision) if self.mutate_authorship else decision

    def run(self, *, caller=_WRITE, recovery_handle=None, **options):
        review = options.pop("review_mentions", _review)
        return AdmissionService(
            self.intake,
            self.extractor,
            self.resolver,
            authorize=self.authorize,
            lifecycle=self.lifecycle,
            authorship=self.authorship,
            review_mentions=review,
            utcnow=lambda: _NOW,
            **options,
        ).evaluate(
            caller=caller,
            target=_TARGET,
            intake_id=self.receipt.intake_id,
            recovery_handle=recovery_handle,
        )


def test_windows_valid_receipt_uses_reviewed_author_and_enters_preliminary_admission(pipeline):
    scenario = _Scenario(pipeline[0], real_windows=True)
    result = scenario.run()
    (decision,) = result.decisions
    assert result.status == decision.disposition == "eligible"
    assert decision.authorship.author == _AUTHOR != _WRITE.principal
    assert decision.authorship.role == "user" and len(decision.identities) == 2
    assert result.source_coverage == "complete" and result.policy_version.startswith("m9-")
    assert _FACT not in repr(result) and "unverified display name" not in repr(result)
    assert len(scenario.proofs) == 2 and scenario.proofs[0] == scenario.proofs[1]


@pytest.mark.parametrize(
    "kind", ["conversation_turn", "assistant_output", "tool_output", "upload", "summary"]
)
def test_intake_labels_cannot_prove_user_authorship(pipeline, kind):
    scenario = _Scenario(
        pipeline[0], provenance=Provenance(kind=kind, actor_id=_AUTHOR.principal_id)
    )
    scenario.mutate_authorship = lambda decision: None
    result = scenario.run()
    assert result.status == "hold" and result.decisions[0].reason == "source_authorship_unverified"


@pytest.mark.parametrize("role", ["assistant", "tool", "imported", "quoted"])
def test_attested_external_fact_keeps_its_source_role(pipeline, role):
    scenario = _Scenario(pipeline[0])
    scenario.author_role = role
    scenario.author = None
    decision = scenario.run().decisions[0]
    assert decision.disposition == "eligible"
    assert decision.authorship.role == role and decision.authorship.author is None


@pytest.mark.parametrize(
    "kind", ["author", "turn", "origin", "source_revision", "citation", "stale"]
)
def test_wrong_or_changed_authorship_holds(pipeline, kind):
    scenario = _Scenario(pipeline[0])

    def mutate(decision):
        if kind == "author":
            return replace(
                decision, author=decision.author.model_copy(update={"principal_id": "user:other"})
            )
        if kind == "turn":
            return replace(decision, turn_id="turn:other")
        if kind == "origin":
            return replace(decision, source_system="unrelated:origin")
        if kind == "source_revision":
            return replace(decision, key=replace(decision.key, source_digest="0" * 64))
        if kind == "citation":
            return replace(decision, key=replace(decision.key, selector_version="other"))
        return replace(decision, version="new") if len(scenario.proofs) == 2 else decision

    scenario.mutate_authorship = mutate
    result = scenario.run()
    assert result.status == "hold"
    if kind == "stale":
        assert result.reason == "source_authorship_changed"


@pytest.mark.parametrize("operation", [Operation.RECORD_READ, Operation.MEMORY_WRITE])
@pytest.mark.parametrize("change", ["deny", "epoch", "policy", "revoke_after_extract"])
def test_separate_permissions_and_revocation(pipeline, operation, change):
    scenario = _Scenario(pipeline[0])

    def alter(access):
        if access.operation != operation:
            return access
        if change == "epoch":
            return access.model_copy(update={"grant_epoch": "changed"})
        if change == "policy":
            return access.model_copy(update={"policy_version": "changed"})
        if change == "deny" or scenario.adapter.calls:
            return access.model_copy(
                update={"outcome": AuthorizationOutcome.DENY, "allowed_scope_ids": frozenset()}
            )
        return access

    scenario.override_grant = alter
    with pytest.raises(IntakeDeniedError, match="permission is unavailable"):
        scenario.run()
    assert scenario.adapter.calls == int(change == "revoke_after_extract")


def test_expired_delegation_stops_before_source_read(pipeline):
    scenario = _Scenario(pipeline[0])
    principal = _WRITE.principal.model_copy(
        update={
            "delegated_by_principal_id": "owner",
            "delegation_id": "task",
            "delegation_expires_at": _NOW,
        }
    )
    caller = _WRITE.model_copy(
        update={
            "principal": principal,
            "access": _WRITE.access.model_copy(update={"principal": principal}),
        }
    )
    with pytest.raises(IntakeDeniedError):
        scenario.run(caller=caller)
    assert not scenario.lifecycle_reads and not scenario.adapter.calls


@pytest.mark.parametrize(
    "problem",
    [
        "unknown",
        "incomplete_coverage",
        "unknown_coverage",
        "suppressed",
        "deleted",
        "deletion_pending",
        "unreadable",
        "not_retainable",
        "revision",
    ],
)
def test_source_lifecycle_fails_closed(pipeline, problem):
    scenario = _Scenario(pipeline[0])

    def mutate(decision):
        if problem == "unknown":
            return None
        if problem == "revision":
            return replace(decision, version="life:v2") if scenario.adapter.calls else decision
        changes = {
            "incomplete_coverage": {"coverage": "incomplete"},
            "unknown_coverage": {"coverage": "unknown"},
            "suppressed": {"suppressed": True},
            "deleted": {"state": LifecycleState.DELETED},
            "deletion_pending": {"state": LifecycleState.DELETE_PENDING},
            "unreadable": {"readable": False},
            "not_retainable": {"retainable": False},
        }
        return replace(decision, **changes[problem])

    scenario.lifecycle_changes["source", scenario.receipt.source_id] = mutate
    result = scenario.run()
    assert result.status == "hold" and result.reason.startswith("lifecycle_")
    assert scenario.adapter.calls == int(problem == "revision")
    assert not scenario.proofs


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"state": LifecycleState.ARCHIVED}, "lifecycle_inactive"),
        ({"coverage": "incomplete"}, "lifecycle_coverage_incomplete"),
    ],
)
def test_inactive_or_incompletely_checked_graph_holds_before_identity_resolution(
    pipeline, change, reason
):
    scenario = _Scenario(pipeline[0])
    scenario.lifecycle_changes["graph", _TARGET.graph_id] = lambda item: replace(item, **change)
    assert scenario.run().decisions[0].reason == reason
    assert not scenario.proofs


@pytest.mark.parametrize("kind", ["digest", "receipt_metadata", "budget"])
def test_readback_digest_receipt_binding_and_byte_budget(pipeline, monkeypatch, kind):
    scenario = _Scenario(pipeline[0])
    options = {}
    if kind == "budget":
        options["max_source_bytes"] = 4
    elif kind == "receipt_metadata":
        sources = scenario.intake.repository.sources
        item = sources[scenario.receipt.source_id]
        sources[item.source_id] = item.model_copy(update={"provenance": Provenance(kind="changed")})
    else:
        original = scenario.intake.read_receipted_source

        def changed(**kwargs):
            result = original(**kwargs)
            result.stream.close()
            return replace(result, stream=BytesIO(b"changed bytes"))

        monkeypatch.setattr(scenario.intake, "read_receipted_source", changed)
    result = scenario.run(**options)
    assert result.status == "hold"
    assert (
        result.reason
        == {
            "digest": "source_digest_mismatch",
            "receipt_metadata": "source_integrity_unverified",
            "budget": "admission_source_byte_limit",
        }[kind]
    )


@pytest.mark.parametrize(
    "fault",
    [
        "quote",
        "offset",
        "registry_version",
        "parser_run",
        "entity_id",
        "unknown",
        "external_ref",
        "derived",
    ],
)
def test_tampered_extraction_cannot_pass_the_gate(pipeline, monkeypatch, fault):
    scenario = _Scenario(pipeline[0])
    extract = scenario.extractor.extract_receipt

    def mutate(**kwargs):
        report = extract(**kwargs)
        (outcome,) = report.outcomes
        (evidence,) = outcome.citations
        if fault == "quote":
            outcome = replace(
                outcome, citations=(replace(evidence, quote="A different assertion."),)
            )
        elif fault == "offset":
            locator = evidence.locator.model_copy(
                update={"coordinates": {**evidence.locator.coordinates, "byte_start": 0}}
            )
            outcome = replace(outcome, citations=(replace(evidence, locator=locator),))
        elif fault == "registry_version":
            return replace(report, versions=replace(report.versions, relation_registry="changed"))
        elif fault == "parser_run":
            return replace(
                report,
                evidence=replace(
                    report.evidence,
                    parser_run=report.evidence.parser_run.model_copy(update={"run_id": "changed"}),
                ),
            )
        elif fault == "derived":
            outcome = replace(outcome, interpretation_kind="derived")
        else:
            first, second = outcome.payload.proposition.arguments
            value = {
                "entity_id": EntityMentionValue(text=first.value.text, entity_id="forged"),
                "unknown": UnknownArgumentValue(reason="unresolved"),
                "external_ref": RecordReferenceValue(record_id="foreign:record"),
            }[fault]
            first = first.model_copy(update={"value": value})
            frame = outcome.payload.proposition.model_copy(update={"arguments": (first, second)})
            outcome = replace(
                outcome, payload=outcome.payload.model_copy(update={"proposition": frame})
            )
        return replace(report, outcomes=(outcome,))

    monkeypatch.setattr(scenario.extractor, "extract_receipt", mutate)
    assert scenario.run().status == "hold"


@pytest.mark.parametrize("kind", ["absent", "duplicate", "wrong_fence", "wrong_mention"])
def test_identity_proof_must_bind_to_each_mention(pipeline, monkeypatch, kind):
    scenario = _Scenario(pipeline[0])
    resolve = scenario.resolver.resolve

    def mutate(**kwargs):
        batch = resolve(**kwargs)
        first, second = batch.decisions
        if kind == "absent":
            return replace(batch, decisions=(second,))
        if kind == "duplicate":
            return replace(batch, decisions=(first, first, second))
        if kind == "wrong_fence":
            return replace(batch, fence=replace(batch.fence, extraction_id="changed"))
        return replace(
            batch,
            decisions=(replace(first, mention=replace(first.mention, source_id="changed")), second),
        )

    monkeypatch.setattr(scenario.resolver, "resolve", mutate)
    assert scenario.run().status == "hold"


@pytest.mark.parametrize(
    ("subject", "change"),
    [
        (("source", "source:id"), {"suppressed": True}),
        (("source", "source:id"), {"coverage": "incomplete"}),
        (("entity", "match"), {"coverage": "unknown"}),
    ],
)
def test_restricted_identity_evidence_stops_before_passage_verification(pipeline, subject, change):
    text = f"{_EMPLOYEE_ID.value} uses Python."

    def proposals(units):
        (unit,) = units
        return (
            _propose(
                "fact_claim", text, _fact_payload(subject=_EMPLOYEE_ID.value), unit_id=unit.unit_id
            ),
        )

    scenario = _Scenario(pipeline[0], text=text, proposals=proposals)
    catalog = _catalog((_entry("match", "Maya", identifiers=(_EMPLOYEE_ID,)),))
    reviewer = _Reviewed(
        lambda request: (CandidateEvidence("match", identifier=_anchor(request.mention, "id")),)
    )

    class Authority(_FixtureAuthority):
        def verify_candidates(self, caller, request, findings, *, timeout):
            pytest.fail("restricted identity evidence reached the passage verifier")

    scenario.resolver = _resolver(catalog, reviewer=reviewer, evidence_authority=Authority())
    scenario.lifecycle_changes[subject] = lambda item: replace(item, **change)

    def reviews(*args, **kwargs):
        result = _review(*args, **kwargs)
        return {
            key: replace(item, identifier=_EMPLOYEE_ID) if item.anchor.locator else item
            for key, item in result.items()
            if key == args[2][0].mention_id
        }

    result = scenario.run(review_mentions=reviews)
    assert result.status == "hold"
    assert bool(reviewer.requests) == (subject[0] == "source")
    assert any((item.kind, item.item_id) == subject for item in scenario.lifecycle_reads)


@pytest.mark.parametrize("route", ["parser", "model", "empty"])
def test_source_only_and_verified_empty_avoid_identity_and_graph_checks(pipeline, route):
    def generic(units):
        (unit,) = units
        return (
            _propose("generic", unit.text, {"reason": "ambiguous_semantics"}, unit_id=unit.unit_id),
        )

    scenario = _Scenario(
        pipeline[0],
        binary=route == "parser",
        proposals=generic if route == "model" else lambda _: (),
    )
    catalog = _catalog()
    scenario.resolver = _resolver(catalog)
    result = scenario.run()
    assert result.status == ("complete_empty" if route == "empty" else "source_only")
    assert scenario.adapter.calls == int(route != "parser")
    assert not scenario.proofs and all(item.kind == "source" for item in scenario.lifecycle_reads)
    assert not catalog.calls


@pytest.mark.parametrize("family", ["preference", "plan"])
def test_verified_author_allows_supported_preference_or_plan(pipeline, family):
    text, candidate = (_PREFERENCE, _preference) if family == "preference" else (_PLAN, _plan)
    scenario = _Scenario(
        pipeline[0], text=text, proposals=lambda units: (candidate(unit_id=units[0].unit_id),)
    )
    assert scenario.run().status == "eligible"
    scenario.author_role, scenario.author = "assistant", None
    assert scenario.run().decisions[0].reason == "source_authorship_unverified"


@pytest.mark.parametrize("amount", [100, True, None])
def test_typed_money_value_has_to_match_verified_source(pipeline, amount):
    def proposals(units):
        (unit,) = units
        proposal = _transfer_fact(
            unit_id=unit.unit_id,
            valid_time={
                "precision": "exact",
                "start": "2026-04-23T17:00:00+06:00",
            },
        )
        proposal["payload"]["proposition"]["arguments"][2]["value"]["value"] = amount
        return (proposal,)

    scenario = _Scenario(pipeline[0], text=_TRANSFER, proposals=proposals)
    scenario.extractor = ExtractionService(
        scenario.extractor._evidence, scenario.adapter, relation_registry=_TRANSFER_REGISTRY
    )
    result = scenario.run()
    assert result.status == ("eligible" if type(amount) is int else "hold")


def test_admission_observes_recovery_without_provider_dispatch(pipeline):
    scenario = _Scenario(pipeline[0])

    def respond(request, context):
        return _response(body=_body(*_fact(request.units)))(request, context)

    script = _Script(respond)
    recovery = _recovery(script, evidence=scenario.extractor._evidence)
    report = recovery.start(caller=_READ, intake_id=scenario.receipt.intake_id, scope_id=_SCOPE)
    scenario.resolver = _resolver(_catalog(), recovery=recovery)
    result = scenario.run(recovery=recovery, recovery_handle=report.handle)
    assert result.status == "eligible" and result.source_coverage == "complete"
    assert len(script.calls) == 1 and not scenario.adapter.calls
    assert (
        scenario.run(recovery=recovery, recovery_handle=report).reason
        == "recovery_binding_unverified"
    )


def test_graph_generation_is_rechecked_after_authorship_recheck(pipeline):
    scenario = _Scenario(pipeline[0])
    catalog = _catalog()
    scenario.resolver = _resolver(catalog)

    def move_generation(decision):
        if len(scenario.proofs) > 1:
            catalog.current += 1
        return decision

    scenario.mutate_authorship = move_generation
    result = scenario.run()
    assert result.status == "hold" and result.reason == "graph_generation_changed"


def test_stage_deadline_keeps_extraction_from_reaching_authorship(pipeline):
    scenario = _Scenario(pipeline[0])
    now = [0.0]

    def delayed(units):
        now[0] = 1.0
        return _fact(units)

    scenario.adapter.proposals = delayed
    result = scenario.run(clock=lambda: now[0], seconds=1)
    assert result.status == "hold" and result.reason == "admission_deadline"
    assert scenario.adapter.calls == 1 and not scenario.proofs


def test_candidate_limit_stops_before_authority_and_identity_reads(pipeline):
    def two_candidates(units):
        (candidate,) = _fact(units)
        return candidate, {**candidate, "candidate_id": "second"}

    scenario = _Scenario(pipeline[0], proposals=two_candidates)
    result = scenario.run(max_candidates=1)
    assert result.status == "hold" and result.reason == "admission_candidate_limit"
    assert not scenario.proofs and all(item.kind == "source" for item in scenario.lifecycle_reads)
