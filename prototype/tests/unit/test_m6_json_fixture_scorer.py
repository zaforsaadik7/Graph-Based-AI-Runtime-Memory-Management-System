"""Hand-checked JSON references and simulated parser outcomes for R3.2."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest


@pytest.fixture
def scorer(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2] / "scripts"))
    import score_m6_json_fixture

    return score_m6_json_fixture


def fixture_case(scorer, text, value, *, supported=True):
    data = text.encode("utf-8") + b"\r\n"
    source = {
        "source_id": "json-scorer-fixture",
        "sha256": hashlib.sha256(data).hexdigest(),
        "byte_length": len(data),
        "media_type": "application/json",
        "input_family": "structured",
        "subtype": "json",
        "lineage_group_id": "json-scorer-fixture",
        "provenance": "synthetic",
        "rights_status": "approved",
        "split": "calibration",
        "inclusion_status": "included",
        "source_locator_ref": "corpus://prototype/scorer-fixture.json",
    }
    evaluation = {"split": "calibration", "expected_support_status": "supported"}
    units = []
    if supported:
        units = [
            {
                "unit_id": "document",
                "unit_type": "source",
                "ordinal": 0,
                "segments": [
                    {
                        "segment_id": "whole-json",
                        "ordinal": 0,
                        "segment_type": "json_value",
                        "exact_text": text,
                        "expected_value": value,
                        "verification_status": "verified",
                        "expected_route_status": "returned",
                        "locator": {"scheme": "byte_offset", "start": 0, "end": len(data) - 2},
                    }
                ],
            }
        ]
    else:
        evaluation.update(
            expected_support_status="unsupported", route_contract_id=scorer.MALFORMED_ROUTE
        )
    reference = {
        "schema_version": "m6-parser-reference.v1",
        "annotation_id": "json-scorer-fixture-ref",
        "case_id": "json-scorer-fixture",
        "source": {
            key: val for key, val in source.items() if key not in {"split", "inclusion_status"}
        },
        "evaluation": evaluation,
        "annotation": {
            "kind": "independent",
            "status": "frozen",
            "protocol_version": scorer.ENGINEERING_PROTOCOL,
            "reviewer_id": scorer.ENGINEERING_AUTHOR,
            "created_at": "2026-12-08T00:00:00Z",
        },
        "units": units,
    }
    return data, source, reference


def score(scorer, case, value, *, status="complete"):
    data = case[0]
    text = data[:-2].decode("utf-8")
    observation = scorer.JsonObservation(
        status, scorer.JsonDocumentObservation(value, text, (0, len(data) - 2))
    )
    return scorer.score_json_fixture(*case, observation)


def test_exact_match_uses_source_bytes_and_remains_engineering_only(scorer, tmp_path):
    from validate_m6_reference_dataset import validate_manifest

    text = '{"id":"007","name":"আলো","active":false}'
    case = fixture_case(scorer, text, {"id": "007", "name": "আলো", "active": False})
    data, source, _ = case
    (tmp_path / "scorer-fixture.json").write_bytes(data)
    assert validate_manifest({"sources": [source]}, tmp_path)[source["source_id"]] == source
    result = score(scorer, case, {"active": False, "name": "আলো", "id": "007"})

    assert result.route_match and result.exact_text_match and result.document_locator_match
    assert result.field_counts == {"match": 3}
    assert result.evidence_grade == "engineering_fixture" and not result.publishable


def test_types_missing_extra_values_and_array_order_are_reported_separately(scorer):
    case = fixture_case(
        scorer,
        '{"id":"007","active":false,"nullable":null,"name":"আলো","order":[1,2],"a/b~c":{"old":9}}',
        {
            "id": "007",
            "active": False,
            "nullable": None,
            "name": "আলো",
            "order": [1, 2],
            "a/b~c": {"old": 9},
        },
    )
    result = score(
        scorer,
        case,
        {"id": 7, "active": 0, "name": "আলা", "order": [2, 1], "a/b~c": {"new": 9}},
    )

    assert result.field_counts == {
        "type_mismatch": 2,
        "value_mismatch": 3,
        "missing": 2,
        "extra": 1,
    }
    assert {field.pointer: field.status for field in result.field_outcomes} == {
        "/id": "type_mismatch",
        "/active": "type_mismatch",
        "/nullable": "missing",
        "/name": "value_mismatch",
        "/order/0": "value_mismatch",
        "/order/1": "value_mismatch",
        "/a~1b~0c/old": "missing",
        "/a~1b~0c/new": "extra",
    }


@pytest.mark.parametrize("span", [(0, 13), (1, 14), (0, 100), (False, 14), None])
def test_wrong_or_missing_document_locator_does_not_change_value_result(scorer, span):
    text = '{"code":"007"}'
    case = fixture_case(scorer, text, {"code": "007"})
    observation = scorer.JsonObservation(
        "complete", scorer.JsonDocumentObservation({"code": "007"}, text, span)
    )
    result = scorer.score_json_fixture(*case, observation)

    assert result.route_match and result.exact_text_match and not result.document_locator_match
    assert result.field_counts == {"match": 1}


def test_exact_text_remains_exact_when_values_match(scorer):
    case = fixture_case(scorer, '{"code":"007"}', {"code": "007"})
    observation = scorer.JsonObservation(
        "complete", scorer.JsonDocumentObservation({"code": "007"}, '{"code": "007"}', (0, 14))
    )
    result = scorer.score_json_fixture(*case, observation)

    assert result.document_locator_match and result.exact_text_match is False
    assert result.field_counts == {"match": 1}


@pytest.mark.parametrize(
    ("text", "value"), [("null", None), ("false", False), ("[]", []), ("{}", {}), ("1.0", 1.0)]
)
def test_root_values_and_empty_containers_are_scorable(scorer, text, value):
    result = score(scorer, fixture_case(scorer, text, value), value)
    assert result.field_outcomes == (scorer.JsonFieldOutcome("", "match"),)


def test_malformed_rejection_passes_route_only(scorer):
    case = fixture_case(scorer, '{"broken":', None, supported=False)
    result = scorer.score_json_fixture(*case, scorer.JsonObservation("malformed"))

    assert result.route_match
    assert result.field_counts is None
    assert result.exact_text_match is result.document_locator_match is None


def test_unsupported_and_malformed_expectations_are_distinct(scorer):
    case = fixture_case(scorer, '{"broken":', None, supported=False)
    case[2]["evaluation"].pop("route_contract_id")
    assert scorer.score_json_fixture(*case, scorer.JsonObservation("unsupported")).route_match
    assert not scorer.score_json_fixture(*case, scorer.JsonObservation("malformed")).route_match


@pytest.mark.parametrize("status", ["complete", "unsupported", "failed", "timeout", "partial"])
def test_unexpected_status_keeps_failure_visible(scorer, status):
    case = fixture_case(scorer, '{"broken":', None, supported=False)
    result = scorer.score_json_fixture(*case, scorer.JsonObservation(status))

    assert result.expected_status == "malformed" and result.observed_status == status
    assert not result.route_match and result.field_counts is None


def test_claimed_rejection_with_returned_data_fails_outcome(scorer):
    case = fixture_case(scorer, '{"broken":', None, supported=False)
    observation = scorer.JsonObservation(
        "malformed", scorer.JsonDocumentObservation({}, None, None)
    )

    assert not scorer.score_json_fixture(*case, observation).route_match


def test_partial_values_remain_visible_without_passing_the_route(scorer):
    case = fixture_case(scorer, '{"a":1,"b":2}', {"a": 1, "b": 2})
    result = score(scorer, case, {"a": 1}, status="partial")

    assert not result.route_match and result.field_counts == {"match": 1, "missing": 1}


@pytest.mark.parametrize("status", ["complete", "failed", "timeout"])
def test_missing_document_does_not_pass_a_supported_case(scorer, status):
    case = fixture_case(scorer, '{"code":"007"}', {"code": "007"})
    result = scorer.score_json_fixture(*case, scorer.JsonObservation(status))

    assert result.observed_status == status
    assert not result.route_match and result.field_counts is None


def test_reference_bytes_and_unit_must_match_the_reported_span(scorer):
    text = '{"name":"আলো"}'
    case = fixture_case(scorer, text, {"name": "আলো"})
    locator = case[2]["units"][0]["segments"][0]["locator"]
    locator["end"] = len(text)
    with pytest.raises(scorer.ValidationError, match="document span"):
        score(scorer, case, {"name": "আলো"})

    locator.update(end=len(text.encode("utf-8")), unit_id="different-document")
    with pytest.raises(scorer.ValidationError, match="document span"):
        score(scorer, case, {"name": "আলো"})


@pytest.mark.parametrize(
    ("level", "key", "value"),
    [
        ("source", "inclusion_status", "pending_review"),
        ("source", "inclusion_status", "excluded"),
        ("source", "rights_status", "pending"),
        ("source", "split", "sealed_test"),
        ("source", "split", "dev"),
        ("annotation", "status", "draft"),
        ("annotation", "reviewer_id", "astra-6.2"),
        ("annotation", "protocol_version", "astra-assisted-review"),
    ],
)
def test_ineligible_sources_and_references_do_not_get_a_score(scorer, level, key, value):
    case = fixture_case(scorer, "null", None)
    record = case[1] if level == "source" else case[2]["annotation"]
    record[key] = value

    with pytest.raises(scorer.ValidationError, match="eligible"):
        score(scorer, case, None)


def test_changed_source_bytes_and_reference_split_are_rejected(scorer):
    data, source, reference = fixture_case(scorer, "true", True)
    observation = scorer.JsonObservation("timeout")
    with pytest.raises(scorer.ValidationError, match="sha256 does not match"):
        scorer.score_json_fixture(b"null" + data[-2:], source, reference, observation)
    reference["evaluation"]["split"] = "excluded"
    with pytest.raises(scorer.ValidationError, match="split disagrees"):
        scorer.score_json_fixture(data, source, reference, observation)


def test_missing_typed_value_is_not_a_reference_to_json_null(scorer):
    case = fixture_case(scorer, "null", None)
    del case[2]["units"][0]["segments"][0]["expected_value"]
    with pytest.raises(scorer.ValidationError, match="typed value"):
        score(scorer, case, None)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), {0: "wrong key type"}, (1, 2)])
def test_non_json_observations_do_not_get_field_scores(scorer, value):
    case = fixture_case(scorer, "null", None)
    with pytest.raises(scorer.ValidationError, match="finite JSON"):
        score(scorer, case, value)
