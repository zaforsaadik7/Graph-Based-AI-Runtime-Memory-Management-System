"""Hand-checked saved API/tool envelopes and real Windows worker controls."""

from __future__ import annotations

import hashlib
import json
import os
from copy import deepcopy
from pathlib import Path

import pytest

from memory_service.core.contracts import ContentDigest, Locator, ProcessingState
from memory_service.core.parsing import isolated
from memory_service.core.parsing.deterministic import DeterministicAdapter
from memory_service.core.parsing.isolated import ParserCapacityError
from memory_service.core.parsing.models import (
    AdapterOutput,
    CompletenessLedger,
    Detection,
    ParseBlock,
    ParserLimits,
)
from memory_service.core.parsing.windows_launcher import BASELINE_RUNTIME_ID

WINDOWS = pytest.mark.skipif(os.name != "nt", reason="requires the Windows AppContainer")
FIXTURES = Path(__file__).parents[1] / "fixtures" / "m6_api_tool"
CAP = "adapter_output_byte_limit_reached"
URL = "https://sample.example.invalid/checks"
FIRST_ITEM = {"item/id~": "সাত", "reading": 0.0, "verified": False}
SECOND_ITEM = {"item/id~": "C-08", "reading": 0, "verified": True}
FINAL_ITEM = {"item/id~": "C-09", "reading": None, "verified": False}
LABELS = {
    "http-first-page": (
        420,
        "5dab951aca23047761e1fe8a345b44938b5096923a601928a03d9300769f1c97",
        {
            "request": {"id": "REQ-F01", "url": URL, "cursor": None},
            "captured_at": "2026-12-09T09:00:00+06:00",
            "response": {
                "http_status": 200,
                "status": "partial",
                "body": {
                    "items": [FIRST_ITEM, SECOND_ITEM],
                    "next_cursor": "C-09",
                },
            },
        },
        "http_partial_page",
        13,
    ),
    "http-final-page": (
        339,
        "ad4e0118672814de5286b9886d76879c788f42113e86e195d0c3368d10ef4e11",
        {
            "request": {"id": "REQ-F02", "url": URL, "cursor": "C-09"},
            "captured_at": "2026-12-09T09:00:01+06:00",
            "response": {
                "http_status": 200,
                "status": "complete",
                "body": {
                    "items": [FINAL_ITEM],
                    "next_cursor": None,
                },
            },
        },
        "http_complete",
        10,
    ),
    "http-error": (
        359,
        "4fa505fe58b1b2b2086e4cc7f5c52cd35fee14f1b28f290211767433c26d847c",
        {
            "request": {"id": "REQ-F03", "url": URL, "cursor": "C-09"},
            "captured_at": "2026-12-09T09:00:02+06:00",
            "response": {
                "http_status": 429,
                "status": "error",
                "headers": {"Retry-After": "120"},
                "body": {
                    "error": {
                        "code": "RATE_LIMIT",
                        "message": "Try again in 120 seconds.",
                        "retryable": True,
                    }
                },
            },
        },
        "http_error",
        10,
    ),
    "tool-success": (
        400,
        "f6afbb421a2732b0d430f6ceb23d1f186f12639639903f03fd1e2b835629b827",
        {
            "tool": {"name": "read_saved_checks", "invocation_id": "TOOL-F01"},
            "captured_at": "2026-12-09T09:00:03+06:00",
            "status": "success",
            "source": {"source_id": "fixture-http-final-page", "request_id": "REQ-F02"},
            "result": {
                "scope": "requested_page_only",
                "requested_cursor": "C-09",
                "items": [FINAL_ITEM],
                "warnings": [],
            },
        },
        "tool_success",
        12,
    ),
    "tool-error": (
        328,
        "9a946abc4acbf721d7525e60d0602ee90706c3818bbf8a0fd0ae22c50355a647",
        {
            "tool": {"name": "read_saved_checks", "invocation_id": "TOOL-F02"},
            "captured_at": "2026-12-09T09:00:04+06:00",
            "status": "error",
            "source": {"source_id": "fixture-http-error", "request_id": "REQ-F03"},
            "error": {
                "code": "UPSTREAM_RATE_LIMIT",
                "message": "Saved request failed.",
                "retryable": True,
                "details": {},
            },
        },
        "tool_error",
        10,
    ),
}


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2] / "scripts"))
    import run_m6_api_tool_fixture

    return run_m6_api_tool_fixture


def _case(name, data, expected, byte_length, sha256, *, malformed=False):
    from score_m6_api_tool_fixture import API_TOOL_MALFORMED, API_TOOL_PROTOCOL, API_TOOL_SUBTYPE
    from score_m6_json_fixture import ENGINEERING_AUTHOR

    identity = {
        "source_id": f"fixture-{name}",
        "sha256": sha256,
        "byte_length": byte_length,
        "media_type": "application/json",
        "input_family": "structured",
        "subtype": API_TOOL_SUBTYPE,
        "lineage_group_id": "api-tool-engineering",
        "provenance": "synthetic",
        "rights_status": "approved",
    }
    units = []
    if not malformed:
        original = data.rstrip(b"\r\n")
        units.append(
            {
                "unit_id": "document",
                "unit_type": "source",
                "ordinal": 0,
                "segments": [
                    {
                        "segment_id": "saved-envelope",
                        "ordinal": 0,
                        "segment_type": "json_value",
                        "exact_text": original.decode("utf-8"),
                        "expected_value": deepcopy(expected),
                        "verification_status": "verified",
                        "expected_route_status": "returned",
                        "locator": {"scheme": "byte_offset", "start": 0, "end": len(original)},
                    }
                ],
            }
        )
    reference = {
        "schema_version": "m6-parser-reference.v1",
        "annotation_id": f"hand-checked-{name}",
        "case_id": identity["source_id"],
        "source": identity,
        "evaluation": {
            "split": "calibration",
            "expected_support_status": "unsupported" if malformed else "supported",
            "route_contract_id": API_TOOL_MALFORMED if malformed else None,
        },
        "annotation": {
            "kind": "independent",
            "status": "frozen",
            "protocol_version": API_TOOL_PROTOCOL,
            "reviewer_id": ENGINEERING_AUTHOR,
            "created_at": "2026-12-09T00:00:00Z",
        },
        "units": units,
    }
    return data, {**identity, "split": "calibration", "inclusion_status": "included"}, reference


def saved_case(name="http-first-page"):
    size, sha256, expected, _, _ = LABELS[name]
    return _case(name, (FIXTURES / f"{name}.json").read_bytes(), expected, size, sha256)


def inline_case(expected, *, data=None, malformed=False):
    if data is None:
        data = json.dumps(expected, ensure_ascii=False).encode("utf-8") + b"\r\n"
    return _case(
        "inline-api-tool",
        data,
        expected,
        len(data),
        hashlib.sha256(data).hexdigest(),
        malformed=malformed,
    )


def _typed_reference(case):
    return case[2]["units"][0]["segments"][0]["expected_value"]


def _full_reply(runner, case, value):
    original = case[0].rstrip(b"\r\n")
    block = ParseBlock(
        block_id="adapter-block-0",
        kind="json_value",
        text=original.decode("utf-8"),
        value=value,
        source_digest=ContentDigest(algorithm="sha256", value=case[1]["sha256"]),
        locator=Locator(
            kind="json_document",
            coordinates={"byte_start": 0, "byte_end": len(original), "record_index": 0},
            original_label="UTF-8 source byte range",
        ),
        run_id="m6-isolated-worker",
        selector_version="m6-locator.v1",
    )
    ledger = CompletenessLedger(
        unit_name="json_document",
        expected=1,
        attempted=1,
        completed=1,
        skipped=0,
        failed=0,
        verifiable=True,
    )
    return runner.WorkerReply(
        Detection(family="structured", subtype="json", supported=True, confidence=1),
        AdapterOutput(status=ProcessingState.COMPLETE, blocks=(block,), completeness=(ledger,)),
        DeterministicAdapter.name,
        DeterministicAdapter.version,
    )


def _install_reply(runner, monkeypatch, case, reply):
    def worker(data, *, filename, media_type, limits):
        assert data is case[0] and filename == "fixture.json" and media_type == "application/json"
        assert isinstance(limits, ParserLimits)
        return reply, None

    monkeypatch.setattr(runner, "run_baseline_fixture_worker", worker)


@WINDOWS
@pytest.mark.parametrize("name", tuple(LABELS))
def test_live_saved_envelopes_keep_captured_status_separate_from_parse(runner, name):
    case = saved_case(name)
    result = runner.run_api_tool_fixture(*case)
    _, sha256, _, captured, count = LABELS[name]
    assert result.failure is None, result.failure
    assert result.source_sha256 == sha256
    assert result.score.observed_status == result.score.expected_status == "complete"
    assert (
        result.score.expected_captured_outcome == result.score.observed_captured_outcome == captured
    )
    assert result.score.reference_fields == count and result.score.field_counts == {"exact": count}
    assert result.score.exact_unit_fraction == 1 and not result.score.publishable
    assert result.score.exact_text_match and result.score.document_locator_match
    assert result.score.identity_outcomes and all(
        item.status == "exact" for item in result.score.identity_outcomes
    )
    coords = result.reply.output.blocks[0].locator.coordinates
    assert coords["byte_end"] == len(case[0].rstrip(b"\r\n"))
    if name == "http-first-page":
        assert coords["byte_end"] > len(case[0].rstrip(b"\r\n").decode("utf-8"))
    if name == "http-error":
        assert "/response/body/items" not in {item.pointer for item in result.score.field_outcomes}
    if name == "tool-success":
        assert len(result.reply.output.blocks[0].value["result"]["items"]) == 1


@WINDOWS
def test_live_malformed_source_has_no_field_score(runner):
    case = inline_case(None, data=b'{"request": {"id":"broken"}', malformed=True)
    result = runner.run_api_tool_fixture(*case)
    assert result.failure is None and result.reply.detection.subtype == "json_malformed"
    assert result.score.observed_status == result.score.expected_status == "malformed"
    assert (
        result.score.observed_captured_outcome is None and result.score.exact_unit_fraction is None
    )


@WINDOWS
def test_live_html_signature_misroute_is_recorded_without_json_credit(runner):
    value = deepcopy(LABELS["tool-success"][2])
    value["result"]["sample_markup"] = "<html>saved illustration</html>"
    result = runner.run_api_tool_fixture(*inline_case(value))
    assert result.failure is None and result.reply.detection.subtype == "html"
    assert (
        result.score.observed_status == "other_route" and result.score.exact_unit_fraction is None
    )
    assert result.score.expected_captured_outcome == "tool_success"
    assert result.score.observed_captured_outcome is None


@WINDOWS
def test_live_output_cap_and_wire_failure_are_distinct_then_same_bytes_retry(runner):
    value = deepcopy(LABELS["tool-error"][2])
    value["error"]["detail"] = "saved diagnostic " * 170
    case = inline_case(value)
    limited = runner.run_api_tool_fixture(*case, limits=ParserLimits(max_output_bytes=1024))
    assert limited.failure is None, limited.failure
    assert limited.reply.output.warnings == (CAP,) and not limited.reply.output.blocks
    assert limited.score.observed_status == "output_cap"
    assert limited.score.field_counts == {"missing": 11} and limited.score.exact_unit_fraction == 0
    assert limited.score.expected_captured_outcome == "tool_error"
    assert (
        limited.score.observed_captured_outcome is None
        and limited.score.document_locator_match is None
    )
    wire = runner.run_api_tool_fixture(*case, limits=ParserLimits(max_output_bytes=384))
    assert wire.failure.category == "worker_error" and wire.score.observed_status == "wire_failure"
    assert wire.reply is None and wire.score.reference_fields == 11
    assert wire.score.exact_unit_fraction is None and wire.score.observed_captured_outcome is None
    retry = runner.run_api_tool_fixture(*case)
    assert (
        retry.failure is None and retry.source_sha256 == wire.source_sha256 == limited.source_sha256
    )
    assert (
        retry.score.exact_unit_fraction == 1
        and retry.score.observed_captured_outcome == "tool_error"
    )


@WINDOWS
def test_real_saved_api_timeout_reaps_worker_recovers_slots_and_retries(runner, monkeypatch):
    isolated._get_profile(isolated._resolve_worker_runtime(BASELINE_RUNTIME_ID))
    real_launch = isolated.create_worker_process
    terminated, reaped = set(), []

    class ObservedWorker:
        def __init__(self, worker):
            self.worker = worker

        def __getattr__(self, name):
            return getattr(self.worker, name)

        def terminate(self):
            self.worker.terminate()
            terminated.add(self.worker.process_id)

        def close(self):
            try:
                if self.worker.wait(0) and self.worker.exit_code() != 0:
                    reaped.append(self.worker.process_id)
            finally:
                self.worker.close()

    def launch_stall(**kwargs):
        kwargs["arguments"] = (*kwargs["arguments"][:-1], "import time; time.sleep(15)")
        return ObservedWorker(real_launch(**kwargs))

    case = saved_case("http-error")
    with monkeypatch.context() as patch:
        patch.setattr(isolated, "create_worker_process", launch_stall)
        result = runner.run_api_tool_fixture(*case, limits=ParserLimits(max_parser_seconds=3))
    assert result.failure.category == "timeout" and result.failure.deadline_phase == "exchange"
    # Windows may still be finishing the same job exit when cleanup checks the handle.
    assert len(reaped) == 1 and terminated == {reaped[0]}
    assert result.reply is None and result.score.observed_status == "timeout"
    assert result.score.reference_fields == 10 and result.score.exact_unit_fraction is None
    assert result.score.observed_captured_outcome is None
    with isolated.parser_capacity_slot(), isolated.parser_capacity_slot():
        with pytest.raises(ParserCapacityError), isolated.parser_capacity_slot():
            pytest.fail("a third slot was available")
    retry = runner.run_api_tool_fixture(*case)
    assert retry.failure is None and retry.source_sha256 == result.source_sha256
    assert (
        retry.score.exact_unit_fraction == 1
        and retry.score.observed_captured_outcome == "http_error"
    )


@pytest.mark.parametrize(
    ("fault", "matched", "changed", "missing", "extra"),
    [
        ("drop_subtree", 7, 0, 6, 0),
        ("float_to_integer", 12, 1, 0, 0),
        ("boolean_to_integer", 12, 1, 0, 0),
        ("cursor_absent", 12, 0, 1, 0),
        ("array_as_object", 7, 6, 0, 0),
        ("reorder_items", 7, 6, 0, 0),
        ("extra_leaf", 13, 0, 0, 1),
        ("timestamp", 12, 1, 0, 0),
        ("identity", 12, 1, 0, 0),
    ],
)
def test_hand_checked_field_comparisons(
    runner, monkeypatch, fault, matched, changed, missing, extra
):
    case = saved_case()
    value = deepcopy(_typed_reference(case))
    body = value["response"]["body"]
    if fault == "drop_subtree":
        del body["items"]
    elif fault == "float_to_integer":
        body["items"][0]["reading"] = 0
    elif fault == "boolean_to_integer":
        body["items"][0]["verified"] = 0
    elif fault == "cursor_absent":
        del value["request"]["cursor"]
    elif fault == "array_as_object":
        body["items"] = {str(index): item for index, item in enumerate(body["items"])}
    elif fault == "reorder_items":
        body["items"].reverse()
    elif fault == "extra_leaf":
        body["/extra~"] = None
    elif fault == "timestamp":
        value["captured_at"] = "2026-12-09T03:00:00Z"
    else:
        value["request"]["id"] = "OTHER-REQUEST"
    _install_reply(runner, monkeypatch, case, _full_reply(runner, case, value))
    result = runner.run_api_tool_fixture(*case)
    assert result.failure is None and result.score.reference_fields == 13
    assert result.score.document_locator_match and result.score.exact_text_match
    assert result.score.field_counts == {
        status: count
        for status, count in zip(
            ("exact", "changed", "missing", "extra"),
            (matched, changed, missing, extra),
            strict=True,
        )
        if count
    }
    assert result.score.exact_unit_fraction == matched / (13 + extra)
    assert "/response/body/items/0/item~1id~0" in {
        item.pointer for item in result.score.field_outcomes
    }
    assert result.score.identity_outcomes[0].status == (
        "changed" if fault == "identity" else "exact"
    )


@pytest.mark.parametrize(
    ("name", "path", "replacement"),
    [
        ("http-final-page", "next_cursor", "remove"),
        ("tool-success", "warnings", {}),
        ("tool-error", "details", []),
    ],
)
def test_terminal_null_and_empty_containers_keep_field_identity(
    runner, monkeypatch, name, path, replacement
):
    case = saved_case(name)
    value = deepcopy(_typed_reference(case))
    if replacement == "remove":
        del value["response"]["body"][path]
    else:
        value["result" if name == "tool-success" else "error"][path] = replacement
    _install_reply(runner, monkeypatch, case, _full_reply(runner, case, value))
    result = runner.run_api_tool_fixture(*case)
    expected = len(result.score.field_outcomes)
    verdict = "missing" if replacement == "remove" else "changed"
    assert result.score.field_counts == {"exact": expected - 1, verdict: 1}
    assert result.score.reference_fields == expected


def test_document_text_fidelity_is_separate_from_typed_fields(runner, monkeypatch):
    case = saved_case("http-error")
    reply = _full_reply(runner, case, _typed_reference(case))
    (block,) = reply.output.blocks
    block = block.model_copy(update={"text": block.text.replace("Try again", "Wait here")})
    reply = reply._replace(output=reply.output.model_copy(update={"blocks": (block,)}))
    _install_reply(runner, monkeypatch, case, reply)
    result = runner.run_api_tool_fixture(*case)
    assert result.failure is None and result.score.exact_unit_fraction == 1
    assert result.score.document_locator_match is True and result.score.exact_text_match is False


@pytest.mark.parametrize(
    "fault",
    [
        "wrong_digest",
        "nonfinite_reply_value",
        "over_input_limit",
        "wrong_span",
        "extra_locator_key",
        "fake_full_ledger",
        "partial_with_block",
        "cap_with_block",
        "impossible_cap",
        "forged_cap_ledger",
        "cap_cannot_fit_wire",
        "forged_malformed_route",
        "wrong_adapter",
    ],
)
def test_invalid_full_or_partial_worker_evidence_has_no_credit(runner, monkeypatch, fault):
    case = saved_case()
    reply = _full_reply(runner, case, _typed_reference(case))
    (block,) = reply.output.blocks
    (complete_ledger,) = reply.output.completeness
    limits = ParserLimits()
    if fault == "over_input_limit":
        limits = ParserLimits(max_input_bytes=len(case[0]) - 1)
    elif fault == "wrong_adapter":
        reply = reply._replace(adapter_version="0.0.1")
    elif fault == "forged_malformed_route":
        reply = runner.WorkerReply(
            Detection(
                family="structured",
                subtype="json_malformed",
                supported=True,
                confidence=0.8,
                evidence=("json_like_prefix",),
            ),
            AdapterOutput(
                status=ProcessingState.UNSUPPORTED,
                warnings=("no_validated_adapter_for_detected_family",),
            ),
            "unsupported-content-router",
            "0.1.0",
        )
    elif fault in {"cap_with_block", "impossible_cap", "forged_cap_ledger", "cap_cannot_fit_wire"}:
        cap_ledger = CompletenessLedger(
            unit_name="adapter_output_blocks",
            expected=None,
            attempted=1,
            completed=0,
            skipped=1,
            failed=0,
            reasons=(CAP,),
            verifiable=False,
        )
        if fault == "forged_cap_ledger":
            cap_ledger = cap_ledger.model_copy(update={"attempted": 2})
        if fault != "impossible_cap":
            limits = ParserLimits(max_output_bytes=384 if fault == "cap_cannot_fit_wire" else 800)
        reply = reply._replace(
            output=AdapterOutput(
                status=ProcessingState.PARTIAL,
                blocks=(block,) if fault == "cap_with_block" else (),
                warnings=(CAP,),
                completeness=(cap_ledger,),
            )
        )
    elif fault == "fake_full_ledger":
        ledger = complete_ledger.model_copy(update={"attempted": 2})
        reply = reply._replace(output=reply.output.model_copy(update={"completeness": (ledger,)}))
    elif fault == "partial_with_block":
        reply = reply._replace(
            output=reply.output.model_copy(update={"status": ProcessingState.PARTIAL})
        )
    else:
        if fault == "wrong_digest":
            block = block.model_copy(
                update={"source_digest": ContentDigest(algorithm="sha256", value="0" * 64)}
            )
        elif fault == "nonfinite_reply_value":
            value = deepcopy(_typed_reference(case))
            value["response"]["body"]["items"][0]["reading"] = float("inf")
            block = block.model_copy(update={"value": value})
        else:
            coords = dict(block.locator.coordinates)
            if fault == "wrong_span":
                coords["byte_end"] -= 1
            else:
                coords["unverified"] = 0
            block = block.model_copy(
                update={"locator": block.locator.model_copy(update={"coordinates": coords})}
            )
        reply = reply._replace(output=reply.output.model_copy(update={"blocks": (block,)}))
    _install_reply(runner, monkeypatch, case, reply)
    result = runner.run_api_tool_fixture(*case, limits=limits)
    assert result.failure.category == result.score.observed_status == "invalid_reply"
    assert result.reply is reply and result.score.reference_fields == 13
    assert result.score.field_outcomes is None and result.score.observed_captured_outcome is None
    if fault == "cap_cannot_fit_wire":
        assert "wire response limit" in result.failure.detail
    elif fault == "nonfinite_reply_value":
        assert "valid worker response" in result.failure.detail


@pytest.mark.parametrize(
    "fault",
    [
        "duplicate_key",
        "nonfinite",
        "wrong_hash",
        "draft",
        "invented_field",
        "forged_type",
        "malformed_labeled_complete",
    ],
)
def test_bad_engineering_source_or_reference_stops_before_launch(runner, monkeypatch, fault):
    data, source, reference = saved_case()
    expected = _typed_reference((data, source, reference))
    if fault == "duplicate_key":
        data, source, reference = inline_case(
            expected,
            data=data.replace(
                b'"verified": false', b'"verified": false, "verif\\u0069ed": true', 1
            ),
        )
    elif fault == "nonfinite":
        data, source, reference = inline_case(expected, data=data.replace(b"0.0", b"1e999", 1))
    elif fault == "wrong_hash":
        data = data.replace(b"REQ-F01", b"REQ-XXX")
    elif fault == "draft":
        reference["annotation"]["status"] = "draft"
    elif fault == "invented_field":
        expected["response"]["guessed_pages"] = 3
    elif fault == "forged_type":
        expected["response"]["body"]["items"][0]["reading"] = 0
    else:
        data, source, reference = inline_case(expected, data=data.rstrip(b"\n")[:-1])
    monkeypatch.setattr(
        runner, "run_baseline_fixture_worker", lambda *a, **kw: pytest.fail("worker launched")
    )
    with pytest.raises(runner.ValidationError):
        runner.run_api_tool_fixture(data, source, reference)


def test_unrelated_bytes_cannot_claim_malformed_json_route(runner, monkeypatch):
    case = inline_case(None, data=b"This is plain captured text.", malformed=True)
    monkeypatch.setattr(
        runner, "run_baseline_fixture_worker", lambda *a, **kw: pytest.fail("worker launched")
    )
    with pytest.raises(runner.ValidationError, match="do not take the malformed JSON route"):
        runner.run_api_tool_fixture(*case)


@pytest.mark.parametrize(
    ("name", "section", "key"),
    [
        ("tool-success", None, "captured_at"),
        ("tool-success", None, "source"),
        ("tool-success", "result", "requested_cursor"),
        ("tool-error", "error", "code"),
        ("http-error", "request", "cursor"),
        ("http-final-page", "body", "next_cursor"),
    ],
)
def test_ineligible_authored_envelope_shape_is_rejected_before_launch(
    runner, monkeypatch, name, section, key
):
    value = deepcopy(LABELS[name][2])
    if section == "body":
        del value["response"]["body"][key]
    elif section is None:
        del value[key]
    else:
        del value[section][key]
    monkeypatch.setattr(
        runner, "run_baseline_fixture_worker", lambda *a, **kw: pytest.fail("worker launched")
    )
    with pytest.raises(runner.ValidationError):
        runner.run_api_tool_fixture(*inline_case(value))


def test_worker_capture_status_disagreement_remains_visible(runner, monkeypatch):
    case = saved_case("http-error")
    value = deepcopy(_typed_reference(case))
    value["response"]["status"] = "complete"
    _install_reply(runner, monkeypatch, case, _full_reply(runner, case, value))
    result = runner.run_api_tool_fixture(*case)
    assert result.failure is None and result.score.observed_status == "complete"
    assert result.score.expected_captured_outcome == "http_error"
    assert result.score.observed_captured_outcome == "inconsistent"
    assert result.score.field_counts == {"exact": 9, "changed": 1}
