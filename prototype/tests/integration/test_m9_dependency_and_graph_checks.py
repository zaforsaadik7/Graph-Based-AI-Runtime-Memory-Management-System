"""Verify local dependency holds and the read-only generation check for literal records."""

from dataclasses import replace

import pytest

from memory_service.core.contracts import LifecycleState
from memory_service.core.entity_resolution.models import CatalogUnavailable
from memory_service.core.extraction import service as extraction_service
from memory_service.core.extraction.adapter import FinishStatus
from memory_service.core.extraction.service import ExtractionService
from memory_service.core.extraction.support import Support
from memory_service.core.record_schemas import FactClaimPayload, HolderReference, LiteralValue
from memory_service.core.relation_registry import (
    EndpointFamily,
    RelationDefinition,
    RelationRegistrySnapshot,
)

from .test_m7_evidence_verification import _READ, _SCOPE
from .test_m7_evidence_verification import pipeline as pipeline
from .test_m7_offline_extraction import (
    _EXACT,
    _FACT,
    _TRANSFER,
    _TRANSFER_REGISTRY,
    _body,
    _event,
    _fact_payload,
    _plan,
    _propose,
    _transfer_fact,
)
from .test_m7_provider_recovery import _recovery, _response, _Script
from .test_m8_candidate_search import _TARGET
from .test_m8_identity_resolution import _catalog, _resolver
from .test_m9_preliminary_admission import _review, _Scenario

_COMPLETED = _TRANSFER.removesuffix(".") + " and marked that transfer plan complete."
_SCALAR_TEXT = "The verified values are 7 and 7."
_SCALAR_REGISTRY = RelationRegistrySnapshot(
    registry_version="m9-literal-fixture.v1",
    relations=(
        *_TRANSFER_REGISTRY.relations,
        RelationDefinition(
            predicate_id="fixture:values_equal",
            canonical_name="VALUES_EQUAL",
            definition="Synthetic numeric equality assertion for admission tests.",
            source_role="subject",
            target_role="object",
            allowed_source_families=(EndpointFamily.LITERAL,),
            allowed_target_families=(EndpointFamily.LITERAL,),
            temporal_behavior="time_independent",
            positive_examples=(_SCALAR_TEXT,),
            counterexamples=("One value is unknown.",),
            decision_reference="test-only",
        ),
    ),
)


def _chain(units):
    transfer, sibling = units
    return (
        _plan(transfer.text, completed=True, unit_id=transfer.unit_id),
        _event(transfer.text, unit_id=transfer.unit_id),
        _transfer_fact(transfer.text, valid_time=_EXACT, unit_id=transfer.unit_id),
        _propose(
            "fact_claim",
            sibling.text,
            _fact_payload(),
            candidate_id="independent",
            unit_id=sibling.unit_id,
        ),
    )


def _scenario(
    intake,
    *,
    text=_COMPLETED,
    additional=(_FACT,),
    proposals=_chain,
    registry=_TRANSFER_REGISTRY,
    real_windows=False,
):
    scenario = _Scenario(
        intake,
        text=text,
        additional_texts=additional,
        proposals=proposals,
        real_windows=real_windows,
    )
    scenario.extractor = ExtractionService(
        scenario.extractor._evidence, scenario.adapter, relation_registry=registry
    )
    return scenario


@pytest.mark.parametrize("held_claim", [False, True])
def test_windows_dependencies_follow_post_identity_result(pipeline, held_claim):
    scenario = _scenario(pipeline[0], real_windows=True)

    def reviews(caller, target, mentions, *, timeout):
        withheld = {
            item.mention_id for item in mentions if held_claim and item.candidate_id == "claim"
        }
        return {
            key: review
            for key, review in _review(caller, target, mentions, timeout=timeout).items()
            if key not in withheld
        }

    result = scenario.run(review_mentions=reviews)
    assert result.status == ("partial" if held_claim else "eligible")
    assert result.source_coverage == "complete"
    by_id = {item.candidate_id: item for item in result.decisions}
    assert tuple(by_id) == ("plan", "event", "claim", "independent")
    assert by_id["independent"].disposition == "eligible"
    if held_claim:
        assert by_id["claim"].reason == "identity_evidence_unverified"
        assert by_id["event"].reason == by_id["plan"].reason == "dependency_target_held"
        assert all(not by_id[key].dependency_ids for key in ("claim", "event", "plan"))
    else:
        assert by_id["event"].dependency_ids == ("claim",)
        assert by_id["plan"].dependency_ids == ("event",)
        assert {item.graph_generation for item in by_id.values()} == {7}


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("absent", "dependency_target_missing"),
        ("independent", "dependency_target_type_mismatch"),
        ("ambiguous", "dependency_target_ambiguous"),
    ],
)
def test_invalid_local_references_hold(pipeline, target, expected):
    def proposals(units):
        plan, event, claim, independent = _chain(units)
        if target == "independent":
            # Source-only material is the wrong target type for a transfer event.
            independent = {
                **_propose(
                    "generic",
                    units[1].text,
                    {"reason": "ambiguous_semantics"},
                    unit_id=units[1].unit_id,
                ),
                "candidate_id": target,
            }
        event["payload"]["claim_refs"] = [target]
        rows = [plan, event, claim, independent]
        if target == "ambiguous":
            rows.extend(({**claim, "candidate_id": target}, {**claim, "candidate_id": target}))
        return tuple(rows)

    result = _scenario(pipeline[0], proposals=proposals).run()
    by_id = {item.candidate_id: item for item in result.decisions}
    assert by_id["event"].disposition == "hold" and by_id["event"].reason == expected
    assert by_id["plan"].disposition == "hold"


def test_cycles_and_self_references_stay_held(pipeline):
    def proposals(units):
        (unit,) = units
        rows = []
        for candidate_id, target_id in (("a", "b"), ("b", "a"), ("self", "self"), ("child", "a")):
            payload = _fact_payload()
            payload["claim_links"] = [{"kind": "reports", "target_claim_id": target_id}]
            rows.append(
                _propose(
                    "fact_claim",
                    unit.text,
                    payload,
                    candidate_id=candidate_id,
                    unit_id=unit.unit_id,
                )
            )
        return tuple(rows)

    result = _scenario(pipeline[0], text=_FACT, additional=(), proposals=proposals).run()
    assert len(result.decisions) == 4
    assert {item.reason for item in result.decisions} == {"dependency_cycle_or_blocked"}
    assert all(item.disposition == "hold" for item in result.decisions)


def test_durable_reference_cannot_bind_to_a_local_candidate_with_the_same_id(pipeline):
    def proposals(units):
        (unit,) = units
        payload = _fact_payload()
        payload["proposition"]["arguments"][1]["value"] = {
            "kind": "record_reference",
            "record_id": "fact",
        }
        external = _propose(
            "fact_claim", unit.text, payload, candidate_id="external", unit_id=unit.unit_id
        )
        local = _propose("fact_claim", unit.text, _fact_payload(), unit_id=unit.unit_id)
        return external, local

    result = _scenario(pipeline[0], text=_FACT, additional=(), proposals=proposals).run()
    external = next(item for item in result.decisions if item.candidate_id == "external")
    assert (
        external.disposition == "hold" and external.reason == "external_record_reference_deferred"
    )
    assert not external.dependency_ids


def test_revalidation_blocks_a_link_to_a_separately_cited_occurrence(pipeline, monkeypatch):
    def proposals(units):
        first, second = units
        return (
            _transfer_fact(first.text, valid_time=_EXACT, unit_id=first.unit_id),
            _event(second.text, unit_id=second.unit_id),
        )

    scenario = _scenario(pipeline[0], additional=(_COMPLETED,), proposals=proposals)
    original = scenario.extractor.extract_receipt

    def override(**kwargs):
        report = original(**kwargs)
        claim, event = report.outcomes
        assert event.reason == "unvalidated_candidate_dependency"
        # Simulate an erroneous producer label after individual M7 support verification.
        return replace(
            report,
            status="eligible",
            outcomes=(claim, replace(event, status="eligible", reason="locally_validated")),
        )

    monkeypatch.setattr(scenario.extractor, "extract_receipt", override)
    result = scenario.run()
    assert result.decisions[0].disposition == "eligible"
    assert result.decisions[1].reason == "dependency_support_unverified"


def test_dependency_cannot_use_a_candidate_from_another_recovery_work_unit(pipeline):
    scenario = _scenario(pipeline[0], text=_FACT, additional=(_TRANSFER,))

    def claim_reply(request, context):
        (unit,) = request.units
        fact = _propose("fact_claim", unit.text, _fact_payload(), unit_id=unit.unit_id)
        return _response(body=_body(fact))(request, context)

    def event_reply(request, context):
        (unit,) = request.units
        event = _event(unit.text, claim="fact", unit_id=unit.unit_id)
        return _response(body=_body(event))(request, context)

    recovery = _recovery(
        _Script(_response(FinishStatus.INCOMPLETE), claim_reply, event_reply),
        evidence=scenario.extractor._evidence,
        independent=lambda evidence: frozenset(item.unit_id for item in evidence.blocks),
    )
    outcome = recovery.start(caller=_READ, intake_id=scenario.receipt.intake_id, scope_id=_SCOPE)
    claim, event = outcome.results
    assert claim.report.outcomes[0].status == "eligible"
    assert claim.work_id != event.work_id
    scenario.resolver = _resolver(_catalog(), recovery=recovery)
    # Use the same registry as the recovery path for supporter revalidation.
    scenario.extractor = ExtractionService(scenario.extractor._evidence, scenario.adapter)
    result = scenario.run(recovery=recovery, recovery_handle=outcome.handle)
    dependent = next(item for item in result.decisions if item.candidate_id == "event")
    assert dependent.disposition == "hold" and dependent.reason == "dependency_target_missing"
    assert not dependent.dependency_ids


@pytest.fixture
def literal_support(monkeypatch):
    original = extraction_service.check_support

    def check(payload, text, *, label, source_id, valid_time):
        if label == "VALUES_EQUAL":
            assert isinstance(payload, FactClaimPayload)
            if (
                text == _SCALAR_TEXT
                and payload.factuality_assessments[0].holder_ref
                == HolderReference(kind="source", source_id=source_id)
                and tuple(item.value for item in payload.proposition.arguments)
                == (LiteralValue(value=7),) * 2
            ):
                return Support()
            return None
        return original(payload, text, label=label, source_id=source_id, valid_time=valid_time)

    monkeypatch.setattr(extraction_service, "check_support", check)


def _literal_proposal(unit):
    payload = _fact_payload(label="VALUES_EQUAL")
    for role in payload["proposition"]["arguments"]:
        role["value"] = {"kind": "literal", "value": 7}
    return _propose("fact_claim", unit.text, payload, candidate_id="literal", unit_id=unit.unit_id)


@pytest.mark.parametrize(
    "state", ["active", "missing", "archived", "invalid", "timeout", "changed"]
)
def test_literal_only_semantic_candidate_requires_current_scoped_graph(
    pipeline, literal_support, state
):
    scenario = _scenario(
        pipeline[0],
        text=_SCALAR_TEXT,
        additional=(),
        proposals=lambda units: (_literal_proposal(units[0]),),
        registry=_SCALAR_REGISTRY,
    )
    catalog = _catalog(generation=0, current=0)
    scenario.resolver = _resolver(catalog)
    if state == "archived":
        scenario.lifecycle_changes["graph", _TARGET.graph_id] = lambda item: replace(
            item, state=LifecycleState.ARCHIVED
        )
    elif state == "missing":
        catalog.current = None
    elif state == "invalid":
        catalog.current = False
    elif state == "timeout":

        def unavailable(target, *, timeout):
            assert target == _TARGET and timeout > 0
            raise CatalogUnavailable

        catalog.generation = unavailable
    elif state == "changed":

        def change_graph(decision):
            if len(scenario.proofs) == 2:
                catalog.current += 1
            return decision

        scenario.mutate_authorship = change_graph

    def unexpected_review(*args, **kwargs):
        pytest.fail("literal-only candidate reached identity review")

    result = scenario.run(review_mentions=unexpected_review)
    assert all(call == ("freshness", _TARGET) for call in catalog.calls)
    if state == "active":
        assert result.status == "eligible" and catalog.calls == [("freshness", _TARGET)] * 2
        assert result.decisions[0].graph_generation == 0 and not result.decisions[0].identities
    else:
        assert result.status == "hold"
        if state == "changed":
            assert result.reason == "graph_generation_changed"
        else:
            assert result.decisions[0].reason == (
                "lifecycle_inactive" if state == "archived" else "graph_generation_unavailable"
            )


def test_literal_candidate_is_independent_of_unresolved_entity_sibling(pipeline, literal_support):
    def proposals(units):
        literal, named = units
        return _literal_proposal(literal), _propose(
            "fact_claim", named.text, _fact_payload(), unit_id=named.unit_id
        )

    scenario = _scenario(
        pipeline[0], text=_SCALAR_TEXT, proposals=proposals, registry=_SCALAR_REGISTRY
    )
    result = scenario.run(review_mentions=None)
    literal, named = result.decisions
    assert result.status == "partial"
    assert literal.disposition == "eligible" and literal.graph_generation == 7
    assert named.reason == "identity_evidence_unverified"


def test_missing_entity_mention_does_not_turn_a_named_candidate_into_a_literal(
    pipeline, monkeypatch
):
    scenario = _Scenario(pipeline[0])
    monkeypatch.setattr(
        "memory_service.core.admission.service.mentions_from_report", lambda report: iter(())
    )
    result = scenario.run()
    assert result.status == "hold" and result.decisions[0].reason == "identity_evidence_unverified"
    assert result.decisions[0].graph_generation is None
