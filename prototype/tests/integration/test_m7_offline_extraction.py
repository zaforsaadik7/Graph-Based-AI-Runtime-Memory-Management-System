import json
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256

import pytest

from memory_service.core.contracts import ContentDigest, Locator, ProcessingRun, ProcessingState
from memory_service.core.extraction.adapter import (
    AdapterReply,
    ExtractionLimits,
    ExtractionVersions,
    FinishStatus,
    ScriptedExtractionAdapter,
)
from memory_service.core.extraction.candidates import CandidateResponseError, decode_candidates
from memory_service.core.extraction.evidence import (
    BlockVerification,
    EvidenceVerification,
    VerifiedText,
)
from memory_service.core.extraction.service import ExtractionService
from memory_service.core.record_schemas import FactClaimPayload, GenericRecordPayload
from memory_service.core.relation_registry import (
    DEFAULT_EVENT_KIND_REGISTRY,
    DEFAULT_RELATION_REGISTRY,
    EndpointFamily,
    RelationDefinition,
    RelationRegistrySnapshot,
)
from memory_service.core.source_intake import IntakeDeniedError

from .test_m7_evidence_verification import _READ, _SCOPE, _WRITE, _accept, _service, _turn
from .test_m7_evidence_verification import pipeline as pipeline

_FACT = "Project Atlas uses Python."
_PREFERENCE = "Maya prefers CSV for weekly exports."
_PLAN = "Maya plans to migrate Atlas."
_DATE = "2026-04-23T17:00:00+06:00"
_TRANSFER = f"On {_DATE}, Maya transferred 100 taka to Rafi."
_COMPLETION = "Maya transferred 100 taka to Rafi and marked that transfer plan complete."
_NOW = datetime(2026, 12, 11, tzinfo=UTC)
_UNKNOWN = {"precision": "unknown"}
_EXACT = {"precision": "exact", "start": _DATE}

_TRANSFER_REGISTRY = RelationRegistrySnapshot(
    registry_version="test-transfer.v1",
    relations=(
        *DEFAULT_RELATION_REGISTRY.relations,
        RelationDefinition(
            predicate_id="test:transfer",
            canonical_name="TRANSFER",
            definition="Explicit money transfer.",
            source_role="sender",
            target_role="recipient",
            allowed_source_families=(EndpointFamily.ENTITY,),
            allowed_target_families=(EndpointFamily.ENTITY,),
            temporal_behavior="event_time",
            positive_examples=(_TRANSFER,),
            counterexamples=("Maya might transfer money.",),
            decision_reference="test-only fixture",
        ),
    ),
)


def _entity(name):
    return {"kind": "entity_mention", "text": name}


def _literal(value, **metadata):
    return {"kind": "literal", "value": value, **metadata}


def _argument(role, value):
    return {"role": role, "value": value}


def _fact_payload(subject="Project Atlas", object_name="Python", label="USES"):
    return {
        "proposition": {
            "kind": "binary_relation",
            "predicate_text": label,
            "arguments": [
                _argument("subject", _entity(subject)),
                _argument("object", _entity(object_name)),
            ],
        },
        "factuality_assessments": [
            {
                "holder_ref": {"kind": "source"},
                "factuality_degree": "certain",
                "polarity": "positive",
            }
        ],
        "world_mode": "actual_world",
        "discourse_act": "assertion",
    }


def _transfer_roles():
    return [
        _argument("sender", _entity("Maya")),
        _argument("recipient", _entity("Rafi")),
        _argument(
            "amount", _literal(100, value_type="money", unit="BDT", original_text="100 taka")
        ),
    ]


def _transfer_fact(text=_TRANSFER, **kwargs):
    payload = _fact_payload()
    payload["proposition"] = {
        "kind": "nary_relation",
        "predicate_text": "TRANSFER",
        "arguments": _transfer_roles(),
    }
    return _propose("fact_claim", text, payload, candidate_id="claim", **kwargs)


def _event(text=_TRANSFER, *, claim="claim", time=None, **kwargs):
    return _propose(
        "event",
        text,
        {
            "event_kind": "MONEY_TRANSFER",
            "participants": _transfer_roles(),
            "occurrence_time": _EXACT if time is None else time,
            "claim_refs": [claim],
        },
        candidate_id="event",
        **kwargs,
    )


def _preference(text=_PREFERENCE, **kwargs):
    return _propose(
        "preference",
        text,
        {
            "holder_ref": _entity("Maya"),
            "target": _argument("activity", _literal("weekly exports")),
            "preferred_value": _literal("CSV"),
            "context": "weekly exports",
            "source_wording": text,
            "persistence": "contextual",
        },
        candidate_id="preference",
        **kwargs,
    )


def _plan(text=_PLAN, *, completed=False, **kwargs):
    payload = {
        "owner_ref": _entity("Maya"),
        "action": "migrate",
        "target": _entity("Atlas"),
        "status": "intended",
    }
    if completed:
        payload.update(
            action="transfer 100 taka",
            target=_entity("Rafi"),
            status="completed",
            completion_record_id="event",
        )
    return _propose("goal_or_plan", text, payload, candidate_id="plan", **kwargs)


def _cite(text, unit_id="u0", *, start=0, citation_id="e0"):
    return {
        "citation_id": citation_id,
        "unit_id": unit_id,
        "start": start,
        "end": start + len(text.encode("utf-8")),
        "quote": text,
    }


def _propose(record_type, text, payload, *, candidate_id="fact", unit_id="u0", **kwargs):
    return {
        "candidate_id": candidate_id,
        "record_type": record_type,
        "schema_version": "1.0.0",
        "payload": payload,
        "evidence": [_cite(text, unit_id)],
        **kwargs,
    }


def _body(*candidates):
    return json.dumps({"candidates": candidates}, ensure_ascii=False).encode("utf-8")


def _verified(*texts, status="verified"):
    offset = 0
    blocks = []
    for index, text in enumerate(texts):
        end = offset + len(text.encode("utf-8"))
        locator = Locator(
            kind="source_byte_range", coordinates={"byte_start": offset, "byte_end": end}
        )
        blocks.append(
            BlockVerification(
                f"u{index}",
                f"b{index}",
                VerifiedText(
                    locator,
                    text,
                    authored_speaker="Maya",
                    authored_recorded_at=_DATE,
                ),
            )
        )
        offset = end + 1
    return EvidenceVerification(
        "source:s1",
        "scope:s1",
        ContentDigest(algorithm="sha256", value=sha256(_body(*texts)).hexdigest()),
        ProcessingRun(
            run_id="parse:r1",
            source_id="source:s1",
            tool_name="parser",
            tool_version="1.0",
            configuration_version="v1",
            started_at=_NOW,
            finished_at=_NOW,
            status=ProcessingState.COMPLETE,
            output_ids=tuple(item.block_id for item in blocks),
        ),
        (),
        status,
        True,
        tuple(blocks),
    )


def _extract(verified, *proposals, reply=None, **kwargs):
    adapter = ScriptedExtractionAdapter(
        reply or AdapterReply(FinishStatus.COMPLETE, _body(*proposals))
    )
    return ExtractionService(None, adapter, **kwargs)._extract_verified(verified)


def test_claim_provenance_and_subspan_are_bound_to_verified_unit():
    verified = _verified("বাংলা 🙂", _FACT)
    proposal = _propose("fact_claim", _FACT, _fact_payload(label="uses"), unit_id="u1")
    proposal["evidence"].append(
        _cite("Python", "u1", start=_FACT.index("Python"), citation_id="tool")
    )
    result = _extract(verified, proposal)
    (outcome,) = result.eligible
    assert result.status == "eligible" and result.evidence == verified
    assert outcome.canonical_label == "USES" and outcome.canonical_label_id == "rel:uses"
    whole, subspan = outcome.citations
    assert subspan.locator.coordinates["byte_start"] == len("বাংলা 🙂\n".encode()) + _FACT.index(
        "Python"
    )
    assert subspan.locator.coordinates["byte_end"] - subspan.locator.coordinates["byte_start"] == 6
    assert isinstance(outcome.payload, FactClaimPayload)
    assert outcome.payload.factuality_assessments[0].holder_ref.source_id == verified.source_id
    assert outcome.payload.factuality_assessments[0].evidence_locator == whole.locator
    assert _FACT not in repr(result)


@pytest.mark.parametrize(
    "text",
    [
        "Project Atlas is compared with Python.",
        "Project Atlas does not use Python.",
        "Maya reports that Project Atlas uses Python.",
        "Project Atlas may use Python.",
        "Project Atlas uses Python only in testing.",
        "If enabled, Project Atlas uses Python.",
        "Project Atlas uses Python Or Django.",
        "Python uses Project Atlas.",
    ],
)
def test_valid_shape_and_real_quote_do_not_prove_claim(text):
    result = _extract(_verified(text), _propose("fact_claim", text, _fact_payload()))
    assert result.status == "pending" and result.outcomes[0].reason == "source_support_unresolved"


def test_explicit_negative_claim_remains_negative():
    text = "Project Atlas does not use Python."
    payload = _fact_payload()
    payload["factuality_assessments"][0]["polarity"] = "negative"
    (outcome,) = _extract(_verified(text), _propose("fact_claim", text, payload)).eligible
    assert outcome.payload.factuality_assessments[0].polarity.value == "negative"


def test_transfer_event_is_eligible_under_test_only_registry_and_held_under_default():
    verified = _verified(_TRANSFER)
    claim, event = _transfer_fact(valid_time=_EXACT), _event()
    proven = _extract(verified, event, claim, relation_registry=_TRANSFER_REGISTRY)
    assert [result.candidate_id for result in proven.eligible] == ["event", "claim"]
    assert proven.eligible[0].canonical_label == "MONEY_TRANSFER"
    assert proven.eligible[0].payload.occurrence_time.start.isoformat() == _DATE
    assert proven.eligible[1].valid_time.start.isoformat() == _DATE
    default = _extract(verified, event, claim)
    assert not default.eligible
    assert [result.reason for result in default.outcomes] == [
        "unvalidated_candidate_dependency",
        "unknown_predicate_requires_review",
    ]


@pytest.mark.parametrize(
    "case",
    [
        "reversed_roles",
        "authored_date_only",
        "possibility",
        "unknown_kind",
        "omitted_claim_time",
        "numeric_timestamp",
        "wrong_event_citation",
    ],
)
def test_event_requires_explicit_occurrence_roles_time_and_linked_support(case):
    text = _TRANSFER
    if case == "authored_date_only":
        text = "Maya transferred 100 taka to Rafi."
    if case == "possibility":
        text = "Maya might transfer 100 taka to Rafi tomorrow."
    event = _event(text)
    claim = _transfer_fact(
        text,
        valid_time=_UNKNOWN
        if case
        in {
            "omitted_claim_time",
            "authored_date_only",
            "possibility",
        }
        else _EXACT,
    )
    if case == "reversed_roles":
        event["payload"]["participants"][0]["value"] = _entity("Rafi")
        event["payload"]["participants"][1]["value"] = _entity("Maya")
    if case == "unknown_kind":
        event["payload"]["event_kind"] = "UNREGISTERED"
    if case == "numeric_timestamp":
        event["payload"]["occurrence_time"] = {"precision": "exact", "start": 1776942000}
    if case == "wrong_event_citation":
        event["payload"]["event_relations"] = [
            {"kind": "causes", "target_event_id": "another", "evidence_refs": ["bogus"]},
        ]
    report = _extract(_verified(text), event, claim, relation_registry=_TRANSFER_REGISTRY)
    assert "event" not in {item.candidate_id for item in report.eligible}


def test_valid_preference_plan_and_reason_only_generic_are_distinct():
    texts = (_PREFERENCE, _PLAN, "Unclear notes.")
    generic = _propose(
        "generic", texts[2], {"reason": "ambiguous_semantics"}, candidate_id="generic", unit_id="u2"
    )
    report = _extract(_verified(*texts), _preference(), _plan(unit_id="u1"), generic)
    assert report.status == "partial"
    assert [entry.status for entry in report.outcomes] == ["eligible", "eligible", "source_only"]
    assert report.eligible[0].payload.context == "weekly exports"
    assert report.eligible[1].payload.status.value == "intended"
    assert isinstance(report.outcomes[2].payload, GenericRecordPayload)


@pytest.mark.parametrize(
    "text",
    [
        "Maya chose CSV once for an export.",
        "The assistant suggests CSV for weekly exports.",
        "Rafi prefers CSV for weekly exports.",
        "Maya prefers CSV for monthly exports.",
    ],
)
def test_preference_must_match_holder_persistence_and_context(text):
    report = _extract(_verified(text), _preference(text))
    assert not report.eligible and report.outcomes[0].reason == "source_support_unresolved"


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "missing",
        "wrong_type",
        "unsupported",
        "different_unit",
        "merely_occurred",
        "plan_only",
    ],
)
def test_completed_plan_requires_an_explicit_completion_and_eligible_outcome(fault):
    text = {
        "merely_occurred": "Maya transferred 100 taka to Rafi.",
        "plan_only": "Maya completed the plan to transfer 100 taka to Rafi.",
    }.get(fault, _COMPLETION)
    event = _event(text, time=_UNKNOWN, unit_id="u1" if fault == "different_unit" else "u0")
    claim = _transfer_fact(text)
    plan = _plan(text, completed=True)
    batch = [plan, event, claim]
    if fault == "missing":
        del plan["payload"]["completion_record_id"]
    if fault == "wrong_type":
        plan["payload"]["completion_record_id"] = "preference"
        batch.append(_preference(unit_id="u2"))
    if fault == "unsupported":
        event["payload"]["participants"][0]["value"] = _entity("Rafi")
    report = _extract(
        _verified(text, text, _PREFERENCE), *batch, relation_registry=_TRANSFER_REGISTRY
    )
    assert ("plan" in {item.candidate_id for item in report.eligible}) == (fault is None)
    if fault == "wrong_type":
        assert "preference" in {item.candidate_id for item in report.eligible}
    if fault == "plan_only":
        assert not report.eligible


def test_future_statement_cannot_be_rewritten_as_owned_plan():
    text = "Atlas may migrate in May."
    result = _extract(_verified(text), _plan(text))
    assert result.outcomes[0].reason == "source_support_unresolved"


@pytest.mark.parametrize(
    "fault",
    [
        "split_bangla",
        "split_emoji",
        "wrong_unit",
        "wrong_quote",
        "out_of_bounds",
        "forged_source",
        "forged_scope",
        "forged_run",
        "forged_digest",
        "bool_offset",
        "duplicate_citation",
        "moved_absolute_offset",
    ],
)
def test_citations_and_opaque_identity_fail_closed(fault):
    text = "বা🙂 " + _FACT
    proposal = _propose("fact_claim", text, _fact_payload())
    cite = proposal["evidence"][0]
    if fault in {"split_bangla", "split_emoji"}:
        cite.update(start=1 if fault == "split_bangla" else len("বা".encode()) + 1)
    if fault == "wrong_unit":
        cite["unit_id"] = "other-run-unit"
    if fault == "wrong_quote":
        cite["quote"] = "different"
    if fault == "out_of_bounds":
        cite["end"] += 1
    forged = {
        "forged_source": "source_id",
        "forged_scope": "scope_id",
        "forged_run": "parser_run_id",
        "forged_digest": "source_digest",
    }
    if fault in forged:
        proposal[forged[fault]] = "wrong"
    if fault == "bool_offset":
        cite["start"] = False
    if fault == "duplicate_citation":
        proposal["evidence"].append(dict(cite))
    if fault == "moved_absolute_offset":
        cite["byte_start"] = 100
    result = _extract(_verified(text), proposal)
    assert result.status == "rejected" and not result.eligible


def test_subspan_cannot_hide_negation_or_a_qualifier_outside_it():
    text = "Maya denied the statement: " + _FACT
    bad = _propose("fact_claim", _FACT, _fact_payload())
    bad["evidence"][0] = _cite(_FACT, start=text.index(_FACT))
    report = _extract(_verified(text), bad)
    assert report.outcomes[0].reason == "complete_single_evidence_unit_required"


@pytest.mark.parametrize(
    "fault", ["source_holder", "entity_id", "locator", "derived", "fabricated_generic"]
)
def test_durable_identity_and_generic_fallback_cannot_smuggle_acceptance(fault):
    proposal = _propose("fact_claim", _FACT, _fact_payload())
    if fault == "source_holder":
        proposal["payload"]["factuality_assessments"][0]["holder_ref"]["source_id"] = "source:s1"
    if fault == "entity_id":
        proposal["payload"]["proposition"]["arguments"][0]["value"]["entity_id"] = (
            "already-resolved"
        )
    if fault == "locator":
        proposal["payload"]["factuality_assessments"][0]["evidence_locator"] = {"kind": "forged"}
    if fault == "derived":
        proposal["interpretation_kind"] = "derived"
    if fault == "fabricated_generic":
        proposal = _propose(
            "generic", _FACT, {"reason": "source_only", "interpreted_content": "invented"}
        )
    result = _extract(_verified(_FACT), proposal)
    assert result.status in {"pending", "rejected"} and not result.eligible


@pytest.mark.parametrize("stale", ["relation", "event", "schema"])
def test_schema_and_both_registry_versions_are_independent(stale):
    versions = ExtractionVersions(
        "stale" if stale == "relation" else _TRANSFER_REGISTRY.registry_version,
        "stale" if stale == "event" else DEFAULT_EVENT_KIND_REGISTRY.registry_version,
    )
    event = _event()
    fact = _transfer_fact(valid_time=_EXACT)
    if stale == "schema":
        event["schema_version"] = "bad-version"
    report = _extract(
        _verified(_TRANSFER, _PREFERENCE),
        fact,
        event,
        _preference(unit_id="u1"),
        relation_registry=_TRANSFER_REGISTRY,
        versions=versions,
    )
    assert "preference" in {item.candidate_id for item in report.eligible}
    assert ("claim" in {item.candidate_id for item in report.eligible}) == (stale != "relation")
    assert "event" not in {item.candidate_id for item in report.eligible}
    reasons = {entry.reason for entry in report.outcomes}
    assert {
        "relation": "stale_registry_version_requires_revalidation",
        "event": "stale_event_kind_registry_requires_revalidation",
        "schema": "record_schema_version_mismatch",
    }[stale] in reasons


def test_nested_cycle_dangling_reference_and_duplicate_ids_preserve_valid_sibling():
    candidates = []
    for source, target in (("a", "b"), ("b", "a"), ("c", "outside"), ("d", "d")):
        payload = _fact_payload()
        payload["claim_links"] = [{"kind": "reports", "target_claim_id": target}]
        candidates.append(_propose("fact_claim", _FACT, payload, candidate_id=source))
    duplicated = _propose("fact_claim", _FACT, _fact_payload(), candidate_id="dup")
    candidates.extend([duplicated, {"candidate_id": "dup"}, _plan(unit_id="u1")])
    report = _extract(_verified(_FACT, _PLAN), *candidates)
    assert [entry.candidate_id for entry in report.eligible] == ["plan"]
    assert [entry.reason for entry in report.outcomes] == [
        "cyclic_candidate_dependency",
        "cyclic_candidate_dependency",
        "invalid_candidate_dependency",
        "cyclic_candidate_dependency",
        "duplicate_candidate_id",
        "invalid_candidate_envelope",
        "locally_validated",
    ]


@pytest.mark.parametrize(
    "finish", [status for status in FinishStatus if status != FinishStatus.COMPLETE]
)
def test_failed_reply_cannot_validate_body_or_be_reported_as_empty(finish):
    good = _propose("fact_claim", _FACT, _fact_payload())
    report = _extract(
        _verified(_FACT), reply=AdapterReply(finish, _body(good), transport_retries=2)
    )
    assert report.status == "pending" and report.reason == f"adapter_{finish.value}"
    assert report.finish == finish and report.transport_retries == 2 and not report.outcomes


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (b'{"candidates":[]', "invalid_json_response"),
        (b'{"candidates":[]}{}', "invalid_json_response"),
        (b"[]", "invalid_response_envelope"),
        (b'{"candidates":{}}', "invalid_response_envelope"),
        (b'{"candidates":[{"a":1,"a":2}]}', "duplicate_json_key"),
        (b'{"candidates":[NaN]}', "nonfinite_json_number"),
        (b'{"candidates":[1e999]}', "nonfinite_json_number"),
        (b'{"candidates":["\\ud800"]}', "invalid_json_unicode"),
        (b'{"candidates":["\xff"]}', "invalid_json_response"),
        (None, "missing_response_body"),
    ],
)
def test_malformed_response_remains_a_distinct_batch_rejection(body, reason):
    report = _extract(_verified(_FACT), reply=AdapterReply(FinishStatus.COMPLETE, body))
    assert report.status == "rejected" and report.reason == reason and not report.outcomes


@pytest.mark.parametrize(
    "limit,body,maximum,reason",
    [
        ("response_bytes", b'{"candidates":[]}', len(b'{"candidates":[]}'), "response_byte_limit"),
        ("json_depth", b'{"candidates":[[["]}"]]]}', 4, "json_depth_limit"),
        ("candidate_count", b'{"candidates":[{},{}]}', 2, "candidate_count_limit"),
    ],
)
def test_response_limits_accept_boundary_and_reject_one_beyond(limit, body, maximum, reason):
    baseline = ExtractionLimits()
    assert isinstance(decode_candidates(body, replace(baseline, **{limit: maximum})), list)
    with pytest.raises(CandidateResponseError, match=reason):
        decode_candidates(body, replace(baseline, **{limit: maximum - 1}))


def test_complete_empty_incompatible_schema_and_partial_source_are_separate():
    assert _extract(_verified(_FACT)).status == "complete_empty"
    assert (
        _extract(_verified(_FACT, status="partial")).reason == "no_candidates_from_partial_source"
    )
    assert (
        _extract(
            _verified(_FACT),
            reply=AdapterReply(
                FinishStatus.COMPLETE,
                _body(),
                schema_transformation_supported=False,
            ),
        ).reason
        == "incompatible_adapter_schema"
    )
    assert (
        _extract(_verified(_FACT), limits=ExtractionLimits(input_bytes=1)).reason
        == "adapter_input_byte_limit"
    )


class _ForWindows:
    name, version, model = "offline-windows-fixture", "v1", "script"

    def __init__(self):
        self.requests = []

    def extract(self, request):
        self.requests.append(request)
        (unit,) = request.units
        fact = _propose("fact_claim", unit.text, _fact_payload(), unit_id=unit.unit_id)
        forged = _propose(
            "fact_claim", unit.text, _fact_payload(), candidate_id="bad", unit_id="wrong"
        )
        return AdapterReply(
            FinishStatus.COMPLETE, _body(forged, fact), input_tokens=6, output_tokens=12
        )


def test_windows_m5_m6_m7_handoff_checks_auth_and_keeps_valid_sibling(pipeline):
    intake, _ = pipeline
    text = _turn(_FACT, speaker="Maya", recorded_at=_DATE)
    receipt = _accept(intake, text, filename="goals.jsonl", media="application/jsonl")
    adapter = _ForWindows()
    service = ExtractionService(_service(intake), adapter)
    with pytest.raises(IntakeDeniedError):
        service.extract_accepted_source(caller=_WRITE, intake_id=receipt.intake_id, scope_id=_SCOPE)
    assert not adapter.requests
    report = service.extract_accepted_source(
        caller=_READ, intake_id=receipt.intake_id, scope_id=_SCOPE
    )
    assert report.status == "partial" and report.evidence.source_bytes_verified
    assert len(adapter.requests) == 1 and report.input_tokens == 6 and report.output_tokens == 12
    assert report.evidence.source_id == receipt.source_id and report.evidence.scope_id == _SCOPE
    assert report.evidence.parser_run.run_id == receipt.processing_run_id
    assert report.outcomes[0].reason == "unverified_candidate_citation"
    (candidate,) = report.eligible
    (citation,) = candidate.citations
    loc = citation.locator.coordinates
    assert text[loc["byte_start"] : loc["byte_end"]] == _FACT.encode()


def test_windows_source_only_is_generic_without_adapter_dispatch(pipeline):
    intake, _ = pipeline
    receipt = _accept(
        intake, b"\x00\xfe\x03", filename="opaque.bin", media="application/octet-stream"
    )
    adapter = _ForWindows()
    report = ExtractionService(_service(intake), adapter).extract_accepted_source(
        caller=_READ,
        intake_id=receipt.intake_id,
        scope_id=_SCOPE,
    )
    assert report.status == "source_only" and not adapter.requests and not report.eligible
    assert isinstance(report.outcomes[0].payload, GenericRecordPayload)


def test_windows_partial_parser_evidence_sends_only_verified_sibling_to_adapter(pipeline):
    intake, _ = pipeline
    text = _turn(_FACT) + b'\n{"text":"escaped\\nassertion"}'
    receipt = _accept(intake, text, filename="partial.jsonl", media="application/jsonl")
    adapter = _ForWindows()
    report = ExtractionService(_service(intake), adapter).extract_accepted_source(
        caller=_READ,
        intake_id=receipt.intake_id,
        scope_id=_SCOPE,
    )
    assert report.status == "partial" and report.evidence.status == "partial"
    (request,) = adapter.requests
    (unit,) = request.units
    assert unit.text == _FACT and report.eligible[0].citations[0].unit_id == unit.unit_id
    assert report.evidence.blocks[1].reason == "escaped_text_field_requires_mapping"
