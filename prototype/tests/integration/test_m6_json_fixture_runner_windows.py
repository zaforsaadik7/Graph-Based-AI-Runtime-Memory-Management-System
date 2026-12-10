"""R3.2 JSON scorer wiring and real baseline Windows worker controls."""

from __future__ import annotations

import hashlib
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from memory_service.core.contracts import ContentDigest, Locator, ProcessingState
from memory_service.core.parsing import isolated
from memory_service.core.parsing.deterministic import DeterministicAdapter
from memory_service.core.parsing.isolated import ParserCapacityError, ParserWorkerError
from memory_service.core.parsing.models import (
    AdapterOutput,
    CompletenessLedger,
    Detection,
    InputFamily,
    ParseBlock,
    ParserLimits,
)
from memory_service.core.parsing.windows_launcher import BASELINE_RUNTIME_ID

windows_worker = pytest.mark.skipif(os.name != "nt", reason="requires the Windows AppContainer")


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2] / "scripts"))
    import run_m6_json_fixture

    return run_m6_json_fixture


def json_case(text, value, *, expected="complete", newline=b"\r\n"):
    from score_m6_json_fixture import ENGINEERING_AUTHOR, ENGINEERING_PROTOCOL, MALFORMED_ROUTE

    data = text.encode("utf-8") + newline
    identity = {
        "source_id": "isolated-json-fixture",
        "sha256": hashlib.sha256(data).hexdigest(),
        "byte_length": len(data),
        "media_type": "application/json",
        "input_family": "structured",
        "subtype": "json",
        "lineage_group_id": "isolated-json-fixture",
        "provenance": "synthetic",
        "rights_status": "approved",
    }
    source = {**identity, "split": "calibration", "inclusion_status": "included"}
    reference = {
        "schema_version": "m6-parser-reference.v1",
        "annotation_id": "isolated-json-fixture-label",
        "case_id": source["source_id"],
        "source": identity,
        "evaluation": {
            "split": "calibration",
            "expected_support_status": "supported" if expected == "complete" else "unsupported",
            "route_contract_id": MALFORMED_ROUTE if expected == "malformed" else None,
        },
        "annotation": {
            "kind": "independent",
            "status": "frozen",
            "protocol_version": ENGINEERING_PROTOCOL,
            "reviewer_id": ENGINEERING_AUTHOR,
            "created_at": "2026-12-08T00:00:00Z",
        },
        "units": [],
    }
    if expected == "complete":
        reference["units"] = [
            {
                "unit_id": "doc",
                "unit_type": "source",
                "ordinal": 0,
                "segments": [
                    {
                        "segment_id": "json",
                        "ordinal": 0,
                        "segment_type": "json_value",
                        "exact_text": text,
                        "expected_value": value,
                        "verification_status": "verified",
                        "expected_route_status": "returned",
                        "locator": {
                            "scheme": "byte_offset",
                            "start": 0,
                            "end": len(data) - len(newline),
                        },
                    }
                ],
            }
        ]
    return data, source, reference


def assert_no_document_score(result):
    assert result.score.field_counts is None
    assert result.score.exact_text_match is None
    assert result.score.document_locator_match is None


@windows_worker
@pytest.mark.parametrize(
    ("text", "value", "fields"),
    [
        (
            '{"name":"আলো","code":"007","active":false,"unknown":null,"items":[{"rank":1},false]}',
            {
                "name": "আলো",
                "code": "007",
                "active": False,
                "unknown": None,
                "items": [{"rank": 1}, False],
            },
            6,
        ),
        ("null", None, 1),
    ],
)
def test_real_json_worker_preserves_content_types_and_document_span(runner, text, value, fields):
    data, source, reference = json_case(text, value)
    result = runner.run_json_fixture(data, source, reference)

    assert result.failure is None and result.reply.output.status == ProcessingState.COMPLETE
    assert result.reply.output.blocks[0].source_digest.value == source["sha256"]
    assert result.source_sha256 == hashlib.sha256(data).hexdigest()
    assert result.score.route_match and result.score.exact_text_match
    assert result.score.document_locator_match and result.score.field_counts == {"match": fields}
    assert result.score.evidence_grade == "engineering_fixture" and not result.score.publishable


@windows_worker
@pytest.mark.parametrize(
    ("text", "expected", "observed", "subtype", "raw_status"),
    [
        ('{"count":', "malformed", "malformed", "json_malformed", ProcessingState.UNSUPPORTED),
        ("tru", "malformed", "partial", "json", ProcessingState.PARTIAL),
        ("", "unsupported", "unsupported", "empty", ProcessingState.UNSUPPORTED),
    ],
)
def test_real_rejection_and_malformed_scalar_partial_are_distinct(
    runner,
    text,
    expected,
    observed,
    subtype,
    raw_status,
):
    result = runner.run_json_fixture(*json_case(text, None, expected=expected, newline=b""))

    assert result.reply.detection.subtype == subtype
    assert result.reply.output.status == raw_status and result.reply.output.blocks == ()
    assert result.score.observed_status == observed
    assert result.score.route_match == (observed == expected)
    if observed == "partial":
        assert result.reply.output.completeness[0].failed == 1
        assert "json_record_1:JSONDecodeError" in result.reply.output.warnings
    assert_no_document_score(result)


@windows_worker
def test_real_output_cap_partial_has_no_score_and_same_bytes_pass_at_normal_cap(runner):
    payload = "x" * 16_384
    case = json_case('{"message":"' + payload + '"}', {"message": payload})

    partial = runner.run_json_fixture(*case, limits=ParserLimits(max_output_bytes=4096))
    assert partial.failure is None and partial.reply.output.status == ProcessingState.PARTIAL
    assert partial.reply.output.blocks == ()
    assert partial.score.observed_status == "partial" and not partial.score.route_match
    assert "adapter_output_byte_limit_reached" in partial.reply.output.warnings
    (ledger,) = partial.reply.output.completeness
    assert ledger.completed == 0 and ledger.skipped == 1 and not ledger.verifiable
    assert_no_document_score(partial)

    full = runner.run_json_fixture(*case)
    assert full.source_sha256 == partial.source_sha256 == hashlib.sha256(case[0]).hexdigest()
    assert (
        full.score.route_match and full.score.document_locator_match and full.score.exact_text_match
    )
    assert full.score.field_counts == {"match": 1}


@windows_worker
def test_real_baseline_wall_timeout_reaps_worker_and_releases_both_slots(runner, monkeypatch):
    isolated._get_profile(isolated._resolve_worker_runtime(BASELINE_RUNTIME_ID))
    real_launch = isolated.create_worker_process
    terminated_workers, reaped_workers = [], []

    class ObservedWorker:
        def __init__(self, worker):
            self.worker = worker

        def __getattr__(self, name):
            return getattr(self.worker, name)

        def terminate(self):
            self.worker.terminate()
            terminated_workers.append(self.worker.process_id)

        def close(self):
            try:
                if self.worker.wait(0) and self.worker.exit_code() != 0:
                    reaped_workers.append(self.worker.process_id)
            finally:
                self.worker.close()

    def launch_stall(**kwargs):
        kwargs["arguments"] = (*kwargs["arguments"][:-1], "import time; time.sleep(15)")
        return ObservedWorker(real_launch(**kwargs))

    case = json_case('{"count":1}', {"count": 1})
    with monkeypatch.context() as patch:
        patch.setattr(isolated, "create_worker_process", launch_stall)
        result = runner.run_json_fixture(*case, limits=ParserLimits(max_parser_seconds=3))

    assert result.failure.category == "timeout" and result.failure.deadline_phase == "exchange"
    assert result.reply is None and result.score.observed_status == "timeout"
    assert not result.score.route_match
    assert_no_document_score(result)
    # The supervisor can repeat termination while Windows is finishing the same job exit.
    assert len(set(terminated_workers)) == 1
    assert reaped_workers == [terminated_workers[0]]
    with isolated.parser_capacity_slot(), isolated.parser_capacity_slot():
        with pytest.raises(ParserCapacityError):
            with isolated.parser_capacity_slot():
                pytest.fail("a third worker slot was available")
    retry = runner.run_json_fixture(*case)
    assert (
        retry.failure is None
        and retry.score.route_match
        and retry.score.field_counts == {"match": 1}
    )


def successful_reply(case, *, locator=None, digest=None, value=None, include_value=True):
    data, source, _ = case
    if locator is None:
        locator = Locator(
            kind="json_document",
            coordinates={"record_index": 0, "byte_start": 0, "byte_end": len(data) - 2},
        )
    value_field = {"value": value} if include_value else {}
    block = ParseBlock(
        block_id="one-doc",
        kind="json_value",
        text=data[:-2].decode("utf-8"),
        locator=locator,
        source_digest=ContentDigest(algorithm="sha256", value=digest or source["sha256"]),
        run_id="worker-run",
        selector_version="m6-locator.v1",
        **value_field,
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
    return (
        Detection(family=InputFamily.STRUCTURED, subtype="json", supported=True, confidence=0.99),
        AdapterOutput(status=ProcessingState.COMPLETE, blocks=(block,), completeness=(ledger,)),
        DeterministicAdapter.name,
        DeterministicAdapter.version,
    )


def test_worker_receives_only_validated_bytes_neutral_filename_and_trusted_limits(
    runner, monkeypatch
):
    case = json_case('{"secret_label":1}', {"secret_label": 1})
    limits = ParserLimits(max_output_bytes=8192)
    expected = successful_reply(case, value={"secret_label": 1})

    def spy_worker(data, **kwargs):
        assert data is case[0]
        assert kwargs == {
            "declared_media_type": "application/json",
            "source_metadata": {"filename": "fixture.json"},
            "limits": limits,
            "runtime_id": BASELINE_RUNTIME_ID,
        }
        return expected

    monkeypatch.setattr(runner, "parse_source_isolated", spy_worker)
    result = runner.run_json_fixture(*case, limits=limits)
    assert result.reply == expected
    assert result.limits == limits and result.score.route_match


@pytest.mark.parametrize(
    "defect", ["source_bytes", "ineligible", "reference_locator", "ai_reference"]
)
def test_failing_preflight_stops_before_worker(runner, monkeypatch, defect):
    data, source, reference = json_case('{"count":1}', {"count": 1})
    if defect == "source_bytes":
        data = data.replace(b"1", b"2")
    elif defect == "ineligible":
        source["inclusion_status"] = "pending_review"
    elif defect == "ai_reference":
        reference["annotation"]["reviewer_id"] = "astra-6.2"
    else:
        reference["units"][0]["segments"][0]["locator"]["start"] = 1
    monkeypatch.setattr(
        runner, "parse_source_isolated", lambda *a, **kw: pytest.fail("worker ran before preflight")
    )

    with pytest.raises(runner.ValidationError):
        runner.run_json_fixture(data, source, reference)


@pytest.mark.parametrize(
    "defect",
    [
        "adapter",
        "version",
        "detector",
        "digest",
        "missing_value",
        "multiple_blocks",
        "outside_span",
        "ledger_count",
        "missing_document",
        "non_json_value",
    ],
)
def test_invalid_reply_keeps_diagnostics_and_has_no_score(runner, monkeypatch, defect):
    case = json_case("null", None)
    detection, output, name, version = successful_reply(case)
    if defect == "adapter":
        name = "other-worker"
    elif defect == "version":
        version = "other-version"
    elif defect == "detector":
        detection = detection.model_copy(update={"subtype": "jsonl"})
    elif defect == "digest":
        _, output, _, _ = successful_reply(case, digest="0" * 64)
    elif defect == "missing_value":
        _, output, _, _ = successful_reply(case, include_value=False)
    elif defect == "multiple_blocks":
        output = output.model_copy(update={"blocks": output.blocks * 2})
    elif defect == "outside_span":
        locator = Locator(
            kind="json_document", coordinates={"record_index": 0, "byte_start": 0, "byte_end": 999}
        )
        _, output, _, _ = successful_reply(case, locator=locator)
    elif defect == "ledger_count":
        ledger = output.completeness[0].model_copy(
            update={"expected": 2, "attempted": 2, "completed": 2},
        )
        output = output.model_copy(update={"completeness": (ledger,)})
    elif defect == "missing_document":
        output = output.model_copy(update={"blocks": ()})
    else:
        _, output, _, _ = successful_reply(case, value=float("inf"))
    raw = (detection, output, name, version)
    monkeypatch.setattr(runner, "parse_source_isolated", lambda *a, **kw: raw)

    result = runner.run_json_fixture(*case)
    assert result.reply == raw
    assert result.failure.category == "invalid_reply" and result.score.observed_status == "failed"
    assert not result.score.route_match
    assert_no_document_score(result)


@pytest.mark.parametrize(
    ("family", "subtype", "evidence", "warnings"),
    [
        (InputFamily.STRUCTURED, "json", ("valid_json",), ()),
        (InputFamily.UNKNOWN, "empty", (), ()),
        (InputFamily.STRUCTURED, "json_malformed", ("json_like_prefix",), ()),
    ],
)
def test_unsupported_router_cannot_pass_without_matching_detection(
    runner,
    monkeypatch,
    family,
    subtype,
    evidence,
    warnings,
):
    case = json_case('{"count":1}', None, expected="unsupported")
    detection = Detection(
        family=family,
        subtype=subtype,
        evidence=evidence,
        supported=True,
        confidence=0.9,
    )
    output = AdapterOutput(status=ProcessingState.UNSUPPORTED, warnings=warnings)
    raw = (detection, output, "unsupported-content-router", "0.1.0")
    monkeypatch.setattr(runner, "parse_source_isolated", lambda *a, **kw: raw)

    result = runner.run_json_fixture(*case)
    assert result.reply == raw and result.failure.category == "invalid_reply"
    assert result.score.observed_status == "failed" and not result.score.route_match
    assert_no_document_score(result)


def test_in_bounds_wrong_locator_remains_visible_to_scorer(runner, monkeypatch):
    case = json_case('{"count":1}', {"count": 1})
    raw = successful_reply(
        case,
        value={"count": 1},
        locator=Locator(
            kind="json_document", coordinates={"record_index": 0, "byte_start": 1, "byte_end": 11}
        ),
    )
    monkeypatch.setattr(runner, "parse_source_isolated", lambda *a, **kw: raw)

    result = runner.run_json_fixture(*case)
    assert result.score.field_counts == {"match": 1} and result.score.exact_text_match
    assert result.score.document_locator_match is False


@pytest.mark.parametrize("raw_partial", [True, False])
def test_verified_partial_block_gets_content_score_without_passing_route(
    runner,
    monkeypatch,
    raw_partial,
):
    case = json_case('{"count":1}', {"count": 1})
    detection, output, name, version = successful_reply(case, value={"count": 1})
    if raw_partial:
        output = output.model_copy(update={"status": ProcessingState.PARTIAL})
    else:
        output = output.model_copy(update={"completeness": ()})
    monkeypatch.setattr(
        runner,
        "parse_source_isolated",
        lambda *a, **kw: (detection, output, name, version),
    )

    result = runner.run_json_fixture(*case)
    assert result.reply.output.status == output.status and result.score.observed_status == "partial"
    assert not result.score.route_match and result.score.field_counts == {"match": 1}


@pytest.mark.parametrize(
    ("error", "category"),
    [
        (ParserCapacityError("parser capacity is full"), "capacity"),
        (ParserWorkerError("example says timeout but has no deadline phase"), "worker_error"),
        (ParserWorkerError("parser named-pipe exchange did not finish"), "worker_error"),
        (ParserWorkerError("parser worker exited before response (0x00000001)"), "worker_error"),
    ],
)
def test_worker_failures_without_typed_deadline_are_not_timeouts(
    runner, monkeypatch, error, category
):
    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(runner, "parse_source_isolated", fail)
    result = runner.run_json_fixture(*json_case('{"count":1}', {"count": 1}))

    assert result.failure.category == category and result.failure.deadline_phase is None
    assert result.reply is None and result.score.observed_status == "failed"
    assert_no_document_score(result)


@pytest.mark.parametrize(
    ("phase", "clock_ticks"),
    [
        ("startup", (10, 13)),
        ("exchange", (10, 10, 13)),
        ("exit", (10, 10, 12)),
    ],
)
def test_supervisor_marks_each_detected_deadline_without_changing_exception_class(
    runner,
    monkeypatch,
    phase,
    clock_ticks,
):
    pipe_cancelled = threading.Event()
    pipe_closed = []
    terminated = []
    closed = []
    ticks = iter(clock_ticks)
    worker = SimpleNamespace(
        wait=lambda ms: bool(terminated),
        terminate=lambda: terminated.append(True),
        close=lambda: closed.append(True),
    )
    pipe = SimpleNamespace(
        name="controlled-test-pipe",
        cancel_pending_io=pipe_cancelled.set,
        close=lambda: pipe_closed.append(True),
    )
    runtime = SimpleNamespace(
        runtime_id=BASELINE_RUNTIME_ID,
        site_packages="packages",
        source_root="source",
        executable="worker",
        isolation_flags=(),
    )
    monkeypatch.setattr(isolated, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    monkeypatch.setattr(isolated, "_get_profile", lambda runtime: SimpleNamespace(sid_text="test"))
    monkeypatch.setattr(isolated, "_worker_environment", lambda runtime, profile: {})
    monkeypatch.setattr(isolated, "WindowsNamedPipeServer", lambda sid: pipe)
    monkeypatch.setattr(isolated, "create_worker_process", lambda **kwargs: worker)

    def exchange(*args):
        if phase == "exchange":
            pipe_cancelled.wait(1)
            return
        args[-1].set()

    monkeypatch.setattr(isolated, "_exchange_request", exchange)
    with pytest.raises(ParserWorkerError) as captured:
        isolated._run_windows_worker(
            b"{}",
            runtime=runtime,
            declared_media_type="application/json",
            source_metadata={"filename": "fixture.json"},
            limits=ParserLimits(max_parser_seconds=2),
            include_pyav_media=False,
        )

    assert type(captured.value) is ParserWorkerError
    assert captured.value.deadline_phase == phase
    assert terminated == closed == pipe_closed == [True] and pipe_cancelled.is_set()

    def propagate(*args, **kwargs):
        raise captured.value

    monkeypatch.setattr(runner, "parse_source_isolated", propagate)
    result = runner.run_json_fixture(*json_case("{}", {}))
    assert result.failure.category == "timeout" and result.failure.deadline_phase == phase
    assert result.score.observed_status == "timeout" and not result.score.route_match
    assert_no_document_score(result)
