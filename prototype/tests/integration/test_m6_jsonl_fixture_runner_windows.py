"""JSON Lines scoring controls and live Windows AppContainer checks."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from memory_service.core.contracts import ContentDigest, Locator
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

windows_worker = pytest.mark.skipif(os.name != "nt", reason="requires the Windows AppContainer")
BLANK = object()
MALFORMED = object()
AMBIGUOUS = object()


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2] / "scripts"))
    import run_m6_jsonl_fixture

    return run_m6_jsonl_fixture


def jsonl_case(*rows, media_type="application/jsonl"):
    from score_m6_json_fixture import ENGINEERING_AUTHOR
    from score_m6_jsonl_fixture import JSONL_ENGINEERING_PROTOCOL

    data = bytearray()
    units = []
    for index, (text, value, eol) in enumerate(rows):
        encoded = text.encode("utf-8")
        before = len(data)
        data.extend(encoded + eol)
        if value is BLANK:
            continue
        kind = "jsonl_malformed" if value is MALFORMED else "jsonl_value"
        if value is AMBIGUOUS:
            kind = "jsonl_ambiguous"
        segment = {
            "segment_id": f"record-{index}",
            "ordinal": 0,
            "segment_type": kind,
            "exact_text": text,
            "verification_status": "verified",
            "expected_route_status": "omitted_by_contract" if value is MALFORMED else "returned",
            "locator": {"scheme": "byte_offset", "start": before, "end": before + len(encoded)},
        }
        if kind == "jsonl_value":
            segment["expected_value"] = value
        units.append(
            {
                "unit_id": f"line-{index}",
                "unit_type": "record",
                "ordinal": index,
                "segments": [segment],
            }
        )
    identity = {
        "source_id": "isolated-jsonl-fixture",
        "sha256": hashlib.sha256(data).hexdigest(),
        "byte_length": len(data),
        "media_type": media_type,
        "input_family": "structured",
        "subtype": "jsonl",
        "lineage_group_id": "isolated-jsonl-fixture",
        "provenance": "synthetic",
        "rights_status": "approved",
    }
    source = {**identity, "split": "calibration", "inclusion_status": "included"}
    reference = {
        "schema_version": "m6-parser-reference.v1",
        "annotation_id": "isolated-jsonl-fixture-label",
        "case_id": source["source_id"],
        "source": identity,
        "evaluation": {
            "split": "calibration",
            "expected_support_status": (
                "partial_by_design"
                if any(value is MALFORMED for _, value, _ in rows)
                else "supported"
            ),
        },
        "annotation": {
            "kind": "independent",
            "status": "frozen",
            "protocol_version": JSONL_ENGINEERING_PROTOCOL,
            "reviewer_id": ENGINEERING_AUTHOR,
            "created_at": "2026-12-08T00:00:00Z",
        },
        "units": units,
    }
    return bytes(data), source, reference


def reply_for(runner, case, blocks, *, status="complete", warnings=(), ledger=None):
    if ledger is None:
        ledger = CompletenessLedger(
            unit_name="jsonl_records",
            expected=len(blocks),
            attempted=len(blocks),
            completed=len(blocks),
            skipped=0,
            failed=0,
            verifiable=True,
        )
    return runner.WorkerReply(
        Detection(family="structured", subtype="jsonl", supported=True, confidence=0.9),
        AdapterOutput(
            blocks=tuple(blocks), status=status, warnings=warnings, completeness=(ledger,)
        ),
        DeterministicAdapter.name,
        DeterministicAdapter.version,
    )


def record_block(case, row, *, value, text=None, span=None):
    data, source, reference = case
    unit = next(unit for unit in reference["units"] if unit["ordinal"] == row)
    locator = unit["segments"][0]["locator"]
    start, end = span if span is not None else (locator["start"], locator["end"])
    return ParseBlock(
        block_id=f"record-{row}",
        kind="json_record",
        value=value,
        text=data[start:end].decode() if text is None else text,
        locator=Locator(
            kind="jsonl_record",
            coordinates={
                "record_index": row,
                "byte_start": start,
                "byte_end": end,
            },
        ),
        source_digest=ContentDigest(algorithm="sha256", value=source["sha256"]),
        run_id="isolated-jsonl-worker",
        selector_version="m6-locator.v1",
    )


@windows_worker
@pytest.mark.parametrize("media_type", ["application/jsonl", "application/x-ndjson"])
def test_real_worker_keeps_typed_records_and_original_byte_spans(runner, media_type):
    case = jsonl_case(
        (
            '{"id":"007","text":"আলো","items":[null,false,0]}',
            {"id": "007", "text": "আলো", "items": [None, False, 0]},
            b"\r\n",
        ),
        ("null", None, b"\n"),
        ('{"id":"007","label":"again"}', {"id": "007", "label": "again"}, b""),
        media_type=media_type,
    )
    result = runner.run_jsonl_fixture(*case)

    assert result.failure is None and result.reply.detection.subtype == "jsonl"
    assert result.score.route_match and result.score.order_match
    assert result.score.record_counts == {"exact": 3}
    assert result.score.exact_record_fraction == 1
    assert all(row.exact_text_match and row.locator_match for row in result.score.records)
    assert [dict(block.locator.coordinates) for block in result.reply.output.blocks] == [
        {"record_index": 0, "byte_start": 0, "byte_end": 54},
        {"record_index": 1, "byte_start": 56, "byte_end": 60},
        {"record_index": 2, "byte_start": 61, "byte_end": 89},
    ]
    assert result.score.evidence_grade == "engineering_fixture" and not result.score.publishable


@windows_worker
def test_real_worker_preserves_siblings_and_reports_malformed_line(runner):
    result = runner.run_jsonl_fixture(
        *jsonl_case(
            ('{"city":"ঢাকা"}', {"city": "ঢাকা"}, b"\r\n"),
            ("", BLANK, b"\n"),
            ('{"broken":', MALFORMED, b"\n"),
            ("[false,0,null]", [False, 0, None], b"\n"),
        )
    )

    assert result.failure is None and result.score.route_match
    assert result.score.expected_status == result.score.observed_status == "partial"
    assert result.score.record_counts == {"exact": 2}
    assert [row.index for row in result.score.records] == [0, 3]
    assert all(row.exact_text_match and row.locator_match for row in result.score.records)
    assert result.reply.output.warnings == ("json_record_3:JSONDecodeError",)
    assert result.score.expected_malformed_lines == (3,)
    (ledger,) = result.reply.output.completeness
    assert (ledger.expected, ledger.attempted, ledger.completed, ledger.failed) == (3, 3, 2, 1)


@windows_worker
def test_real_duplicate_keys_leave_content_ambiguous_but_keep_source_evidence(runner):
    result = runner.run_jsonl_fixture(
        *jsonl_case(
            ('{"nested":{"code":"001","code":"002"}}', AMBIGUOUS, b"\n"),
            ("0", 0, b""),
        )
    )
    assert result.score.route_match and result.score.record_counts == {"exact": 1}
    assert result.score.scorable_reference_count == result.score.typed_denominator == 1
    assert result.score.ambiguous_typed_lines == (1,)
    ambiguous, certain = result.score.records
    assert ambiguous.returned and ambiguous.exact_text_match and ambiguous.locator_match
    assert ambiguous.status is None and ambiguous.field_outcomes is None
    assert certain.status == "exact"


@windows_worker
def test_real_nonfinite_constant_reports_worker_failure_not_expected_partial(runner):
    result = runner.run_jsonl_fixture(
        *jsonl_case(
            ("1", 1, b"\n"),
            ("NaN", MALFORMED, b"\n"),
            ("2", 2, b"\n"),
        )
    )
    assert result.failure.category == "worker_error"
    assert "parser_worker_failed" in result.failure.detail
    assert result.reply is None and result.score.observed_status == "failed"
    assert not result.score.route_match and result.score.record_counts == {"missing": 2}
    assert result.score.exact_record_fraction is None
    assert result.score.typed_score_unavailable_reason == "failed"


@windows_worker
@pytest.mark.parametrize("retained", [0, 1])
def test_real_output_cap_exposes_omissions_with_and_without_retained_records(runner, retained):
    large = "x" * 16_384
    rows = [('"' + large + '"', large, b"\n"), ("1", 1, b"\n"), ("2", 2, b"\n")]
    if retained:
        rows[0], rows[1] = rows[1], rows[0]
    case = jsonl_case(*rows)
    partial = runner.run_jsonl_fixture(*case, limits=ParserLimits(max_output_bytes=4096))
    complete = runner.run_jsonl_fixture(*case)

    assert partial.failure is None and partial.score.observed_status == "partial"
    assert not partial.score.route_match
    counts = {"missing": 3 - retained}
    if retained:
        counts["exact"] = retained
    assert partial.score.record_counts == counts
    assert partial.score.typed_denominator == 3
    assert partial.score.exact_record_fraction == pytest.approx(retained / 3)
    assert partial.reply.output.warnings == ("adapter_output_byte_limit_reached",)
    (ledger,) = partial.reply.output.completeness
    assert ledger.unit_name == "adapter_output_blocks" and not ledger.verifiable
    assert complete.source_sha256 == partial.source_sha256
    assert complete.score.route_match and complete.score.record_counts == {"exact": 3}


@windows_worker
def test_real_timeout_reaps_jsonl_worker_and_allows_retry(runner, monkeypatch):
    isolated._get_profile(isolated._resolve_worker_runtime(BASELINE_RUNTIME_ID))
    real_launch = isolated.create_worker_process
    terminated, reaped = [], []

    class ObservedWorker:
        def __init__(self, worker):
            self.worker = worker

        def __getattr__(self, name):
            return getattr(self.worker, name)

        def terminate(self):
            self.worker.terminate()
            terminated.append(self.worker.process_id)

        def close(self):
            try:
                if self.worker.wait(0) and self.worker.exit_code() != 0:
                    reaped.append(self.worker.process_id)
            finally:
                self.worker.close()

    def launch_stall(**kwargs):
        kwargs["arguments"] = (*kwargs["arguments"][:-1], "import time; time.sleep(15)")
        return ObservedWorker(real_launch(**kwargs))

    case = jsonl_case(("1", 1, b"\n"), ("2", 2, b"\n"))
    with monkeypatch.context() as patch:
        patch.setattr(isolated, "create_worker_process", launch_stall)
        result = runner.run_jsonl_fixture(*case, limits=ParserLimits(max_parser_seconds=3))

    assert result.failure.category == "timeout" and result.failure.deadline_phase == "exchange"
    assert result.reply is None and result.score.observed_status == "timeout"
    assert not result.score.route_match and result.score.exact_record_fraction is None
    assert result.score.typed_score_unavailable_reason == "timeout"
    assert result.score.record_counts == {"missing": 2}
    assert len(set(terminated)) == 1 and reaped == [terminated[0]]
    with isolated.parser_capacity_slot(), isolated.parser_capacity_slot():
        with pytest.raises(ParserCapacityError), isolated.parser_capacity_slot():
            pytest.fail("a third slot was available")
    retry = runner.run_jsonl_fixture(*case)
    assert retry.score.route_match and retry.score.record_counts == {"exact": 2}


def test_score_reports_typed_inexact_text_locator_and_order_independently(runner, monkeypatch):
    case = jsonl_case((" false", False, b"\n"), ("[0]", [0], b"\n"))
    reply = reply_for(
        runner,
        case,
        (
            record_block(case, 1, value=[0]),
            record_block(case, 0, value=0, text="false", span=(1, 6)),
        ),
    )
    monkeypatch.setattr(runner, "run_baseline_fixture_worker", lambda *a, **kw: (reply, None))
    result = runner.run_jsonl_fixture(*case)

    assert result.failure is None and result.score.route_match and not result.score.order_match
    assert result.score.record_counts == {"exact": 1, "changed": 1}
    assert result.score.exact_record_fraction == 0.5
    wrong, right = result.score.records
    assert not wrong.exact_text_match and not wrong.locator_match
    assert [(outcome.pointer, outcome.status) for outcome in wrong.field_outcomes] == [
        ("", "type_mismatch")
    ]
    assert right.exact_text_match and right.locator_match


@pytest.mark.parametrize(
    "issue",
    ["duplicate", "cross_line", "wrong_hash", "missing_value", "wrong_route", "boolean_index"],
)
def test_untrustworthy_reply_does_not_earn_content_credit(runner, monkeypatch, issue):
    case = jsonl_case(("null", None, b"\n"), ("2", 2, b"\n"))
    first = record_block(case, 0, value=None)
    second = record_block(case, 1, value=2)
    if issue == "duplicate":
        second = first
    elif issue == "cross_line":
        second = record_block(case, 1, value=2, span=(0, 1))
    elif issue == "wrong_hash":
        first = first.model_copy(
            update={"source_digest": ContentDigest(algorithm="sha256", value="0" * 64)}
        )
    elif issue == "missing_value":
        first = ParseBlock.model_validate(first.model_dump(exclude={"value"}))
    elif issue == "boolean_index":
        first = first.model_copy(
            update={
                "locator": Locator(
                    kind="jsonl_record",
                    coordinates={
                        "record_index": False,
                        "byte_start": 0,
                        "byte_end": 4,
                    },
                )
            }
        )
    reply = reply_for(runner, case, (first, second))
    if issue == "wrong_route":
        reply = reply._replace(detection=reply.detection.model_copy(update={"subtype": "json"}))
    monkeypatch.setattr(runner, "run_baseline_fixture_worker", lambda *a, **kw: (reply, None))
    result = runner.run_jsonl_fixture(*case)
    assert result.failure.category == "invalid_reply" and not result.score.route_match
    assert result.score.record_counts == {"missing": 2}
    assert result.score.exact_record_fraction is None
    assert all(record.locator_match is None for record in result.score.records)


@pytest.mark.parametrize("issue", ["missing_ledger", "incomplete_ledger", "underreported_source"])
def test_complete_status_requires_consistent_source_counts(runner, monkeypatch, issue):
    case = jsonl_case(("1", 1, b"\n"), ("2", 2, b"\n"))
    blocks = (record_block(case, 0, value=1), record_block(case, 1, value=2))
    reply = reply_for(runner, case, blocks)
    if issue == "missing_ledger":
        reply = reply._replace(output=reply.output.model_copy(update={"completeness": ()}))
    elif issue == "incomplete_ledger":
        ledger = reply.output.completeness[0].model_copy(update={"skipped": 1})
        reply = reply._replace(output=reply.output.model_copy(update={"completeness": (ledger,)}))
    else:
        reply = reply_for(runner, case, blocks[:1])
    monkeypatch.setattr(runner, "run_baseline_fixture_worker", lambda *a, **kw: (reply, None))
    result = runner.run_jsonl_fixture(*case)
    assert result.failure.category == "invalid_reply" and not result.score.route_match
    assert result.score.observed_status == "failed"
    assert result.score.record_counts == {"missing": 2}
    assert result.score.exact_record_fraction is None


@pytest.mark.parametrize(
    "issue",
    [
        "hash",
        "source_id",
        "split",
        "draft",
        "span",
        "missing_unit",
        "duplicate_id",
        "support",
        "bom",
        "unicode_separator",
        "bare_cr",
        "invalid_utf8",
        "empty",
    ],
)
def test_bad_fixtures_fail_before_any_worker_launch(runner, monkeypatch, issue):
    case = jsonl_case(("1", 1, b"\n"), ("2", 2, b"\n"))
    data, source, reference = case
    if issue == "hash":
        data = b"3\n2\n"
    elif issue == "source_id":
        reference["source"]["source_id"] = "other-source"
    elif issue == "split":
        reference["evaluation"]["split"] = "dev"
    elif issue == "draft":
        reference["annotation"]["status"] = "draft"
    elif issue == "span":
        reference["units"][1]["segments"][0]["locator"]["end"] -= 1
    elif issue == "missing_unit":
        reference["units"].pop()
    elif issue == "duplicate_id":
        reference["units"][1]["unit_id"] = reference["units"][0]["unit_id"]
    elif issue == "support":
        reference["evaluation"]["expected_support_status"] = "partial_by_design"
    else:
        data = {
            "bom": b"\xef\xbb\xbf" + data,
            "unicode_separator": '"left\u2028right"\n'.encode(),
            "bare_cr": b"1\r2",
            "invalid_utf8": b"\xff\n",
            "empty": b" \r\n",
        }[issue]
        identity = {"byte_length": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        source.update(identity)
        reference["source"].update(identity)
        if issue == "empty":
            reference["units"].clear()

    def worker_was_called(*_args, **_kwargs):
        pytest.fail("an ineligible fixture reached the worker")

    monkeypatch.setattr(runner, "run_baseline_fixture_worker", worker_was_called)
    with pytest.raises(runner.ValidationError):
        runner.run_jsonl_fixture(data, source, reference)


@pytest.mark.parametrize("issue", ["warning", "lost_sibling", "ledger", "unexpected_record"])
def test_expected_partial_requires_correct_evidence_and_surviving_rows(runner, monkeypatch, issue):
    case = jsonl_case(("1", 1, b"\n"), ("bad", MALFORMED, b"\n"), ("3", 3, b"\n"))
    blocks = [record_block(case, 0, value=1), record_block(case, 2, value=3)]
    expected_warning = "json_record_2:JSONDecodeError"
    warning = expected_warning
    expected = 3
    if issue == "warning":
        warning = "json_record_3:JSONDecodeError"
    elif issue == "lost_sibling":
        blocks.pop()
    elif issue == "ledger":
        expected = 4
    else:
        blocks.append(record_block(case, 1, value=None))
    ledger = CompletenessLedger(
        unit_name="jsonl_records",
        expected=expected,
        attempted=expected,
        completed=2,
        skipped=0,
        failed=1,
        reasons=(expected_warning,),
        verifiable=True,
    )
    reply = reply_for(runner, case, blocks, status="partial", warnings=(warning,), ledger=ledger)
    monkeypatch.setattr(runner, "run_baseline_fixture_worker", lambda *a, **kw: (reply, None))
    score = runner.run_jsonl_fixture(*case).score
    assert score.observed_status == "partial" and not score.route_match
    assert score.expected_malformed_lines == (2,)
    if issue == "unexpected_record":
        assert score.record_counts == {"exact": 2, "extra": 1}
        assert score.exact_record_fraction == pytest.approx(2 / 3)
    if issue == "lost_sibling":
        assert score.record_counts == {"exact": 1, "missing": 1}


def test_all_ambiguous_fixture_has_no_typed_denominator(runner, monkeypatch):
    case = jsonl_case(('{"x":1,"x":2}', AMBIGUOUS, b"\n"))
    reply = reply_for(runner, case, (record_block(case, 0, value={"x": 2}),))
    monkeypatch.setattr(runner, "run_baseline_fixture_worker", lambda *a, **kw: (reply, None))
    score = runner.run_jsonl_fixture(*case).score
    assert score.route_match and score.ambiguous_typed_lines == (1,)
    assert score.records[0].exact_text_match and score.records[0].locator_match
    assert score.scorable_reference_count == score.typed_denominator == 0
    assert score.exact_record_fraction is None
    assert score.typed_score_unavailable_reason == "no_scorable_records"


def test_runner_sends_only_bytes_limits_and_fixed_metadata(runner, monkeypatch):
    case = jsonl_case(("0", 0, b"\n"), media_type="application/x-ndjson")
    case[1]["source_locator_ref"] = "local-only/path"
    limits = ParserLimits(max_parser_seconds=10)
    reply = reply_for(runner, case, (record_block(case, 0, value=0),))

    def run(data, **kwargs):
        assert data == case[0]
        assert kwargs == {
            "filename": "fixture.ndjson",
            "media_type": "application/x-ndjson",
            "limits": limits,
        }
        return reply, None

    monkeypatch.setattr(runner, "run_baseline_fixture_worker", run)
    result = runner.run_jsonl_fixture(*case, limits=limits)
    assert result.score.route_match and result.source_sha256 == case[1]["sha256"]
