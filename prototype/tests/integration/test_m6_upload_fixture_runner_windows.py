"""Ordered loose-file inventory and real per-source fallback controls."""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

import pytest

from memory_service.core.contracts import Locator, Operation, ProcessingState
from memory_service.core.parsing import isolated
from memory_service.core.parsing import service as parser_service
from memory_service.core.parsing.models import CompletenessLedger, InputFamily, ParserLimits
from memory_service.core.parsing.registry import build_default_registry
from memory_service.core.parsing.service import ParserService
from memory_service.core.parsing.windows_launcher import BASELINE_RUNTIME_ID
from memory_service.core.source_intake import IdempotencyConflictError, SourceIntakeService
from memory_service.core.source_store import ContentAddressedFileStore, SourceTooLargeError

from .test_m6_source_intake_integration import _caller, _MemoryRepository

WINDOWS = pytest.mark.skipif(os.name != "nt", reason="requires the Windows AppContainer")
ROOT = Path(__file__).parents[3]
SCOPE = "scope:m6"
TEXT = b"Dock D07 is ready.\n"
CSV = b"code,value\nD07,004\n"
OPAQUE = b"\0\xff\x81\0D07"
LARGE = b"Q" * 128
TEXT_SHA = "cecb9d708c69934c773c00d3831fac1a3d78b0462bfc6c097378841817c09f43"
CSV_SHA = "a272ead859140c93778d4875d185de5a589604176e8d5a10c7e43efa19a0067c"
OPAQUE_SHA = "2cdb4e7d9ff550512806afcd69f22d2459cb2482d55a00dbdf1b615498640546"
LARGE_SHA = "d2ccff966b1b93aadec885241c8ffc4fcf4b9b018709cdba44c393e0243b0d2b"


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2] / "scripts"))
    import run_m6_upload_fixture

    return run_m6_upload_fixture


@pytest.fixture
def make_parser(tmp_path):
    def build(max_bytes=1024, limits=None):
        store = ContentAddressedFileStore(
            tmp_path / "source-store", repository_root=ROOT, max_source_bytes=max_bytes
        )
        return ParserService(
            SourceIntakeService(store, _MemoryRepository()), build_default_registry(), limits=limits
        )

    return build


def credentials():
    return {
        "writer": _caller(Operation.MEMORY_WRITE),
        "reader": _caller(Operation.RECORD_READ),
        "scope_id": SCOPE,
    }


def text_reference(runner, upload_id, part_id):
    key = runner.PartKey(upload_id, part_id, "status.txt", "text/plain", 19, TEXT_SHA)
    content = runner.ContentUnit(
        "text",
        "Dock D07 is ready.\n",
        None,
        Locator(
            kind="whole_source",
            coordinates={"byte_start": 0, "byte_end": 19},
            original_label="original text bytes",
        ),
    )
    return runner.ExpectedPart(key, "complete", (InputFamily.CONVERSATION, "txt"), (content,))


def csv_reference(runner, upload_id):
    key = runner.PartKey(upload_id, "csv", "readings.csv", "text/csv", 19, CSV_SHA)
    units = tuple(
        runner.ContentUnit(
            "table_row",
            ",".join(values),
            {"row_index": index, "values": values, "candidate_header": index == 0},
            Locator(
                kind="delimited_row",
                coordinates={
                    "row_index": index,
                    "physical_line_start": index + 1,
                    "physical_line_end": index + 1,
                    "delimiter": ",",
                },
                original_label="0-based row index; first row is only a header candidate",
            ),
        )
        for index, values in enumerate((["code", "value"], ["D07", "004"]))
    )
    return runner.ExpectedPart(key, "complete", (InputFamily.TABLE, "csv"), units)


def normal_case(runner):
    upload_id = "dock-upload"
    parts = (
        runner.SubmittedPart("first", "status.txt", "text/plain", TEXT),
        runner.SubmittedPart("csv", "readings.csv", "text/csv", CSV),
        runner.SubmittedPart("opaque", "gauge.bin", "application/octet-stream", OPAQUE),
        runner.SubmittedPart("last", "status.txt", "text/plain", TEXT),
    )
    expected = (
        text_reference(runner, upload_id, "first"),
        csv_reference(runner, upload_id),
        runner.ExpectedPart(
            runner.PartKey(
                upload_id, "opaque", "gauge.bin", "application/octet-stream", 7, OPAQUE_SHA
            ),
            "unsupported",
            (InputFamily.UNKNOWN, "binary"),
        ),
        text_reference(runner, upload_id, "last"),
    )
    return runner.UploadFixture(upload_id, expected), parts


def replay(runner, parser, fixture, parts):
    return runner.run_upload_fixture(fixture, parts, parser, **credentials())


def _assert_solo(runner, parser, parent, submitted, expected):
    for part, reference in zip(submitted, expected, strict=True):
        solo_id = f"{parent}-{part.part_id}-solo"
        solo = runner.UploadFixture(
            solo_id, (replace(reference, key=replace(reference.key, upload_id=solo_id)),)
        )
        result = replay(runner, parser, solo, (part,))
        assert result.score.safe_correct, result.score


@WINDOWS
def test_live_upload_keeps_same_name_and_same_bytes_as_distinct_sources(runner, make_parser):
    parser = make_parser()
    fixture, parts = normal_case(runner)
    initial = replay(runner, parser, fixture, parts)
    assert initial.score.safe_correct and initial.score.inventory_f1 == 1, initial.score
    assert [row.disposition for row in initial.parts] == [
        "complete",
        "complete",
        "unsupported",
        "complete",
    ]
    assert len({row.receipt.source_id for row in initial.parts}) == 4
    first, _, opaque, last = initial.parts
    assert first.key.sha256 == last.key.sha256 and first.key.filename == last.key.filename
    assert first.receipt.source_id != last.receipt.source_id and not opaque.dispatch.result.blocks
    stored = parser.source_intake.repository.sources
    assert stored[first.receipt.source_id].payload_ref == stored[last.receipt.source_id].payload_ref
    assert all(row.readback_matches for row in initial.parts) and not initial.score.publishable
    repeated = replay(runner, parser, fixture, parts)
    assert repeated.score.safe_correct
    assert tuple(row.receipt for row in repeated.parts) == tuple(
        row.receipt for row in initial.parts
    )


@WINDOWS
@pytest.mark.parametrize("field", ["bytes", "media_type", "filename"])
def test_changed_part_under_same_key_conflicts_without_rebinding(runner, make_parser, field):
    parser = make_parser()
    fixture, parts = normal_case(runner)
    clean = runner.UploadFixture(fixture.upload_id, fixture.expected[:1])
    first = replay(runner, parser, clean, parts[:1])
    assert first.score.safe_correct
    updates = {
        "bytes": {"data": b"changed"},
        "media_type": {"media_type": "application/json"},
        "filename": {"filename": "different.txt"},
    }
    with pytest.raises(IdempotencyConflictError):
        replay(runner, parser, clean, (replace(parts[0], **updates[field]),))
    replayed = replay(runner, parser, clean, parts[:1])
    assert replayed.score.safe_correct and replayed.parts[0].receipt == first.parts[0].receipt


@WINDOWS
def test_real_size_rejection_in_middle_preserves_both_readable_siblings(
    runner, make_parser, monkeypatch
):
    parser = make_parser(max_bytes=64)
    upload_id = "bounded-upload"
    parts = (
        runner.SubmittedPart("first", "status.txt", "text/plain", TEXT),
        runner.SubmittedPart("oversize", "oversize.txt", "text/plain", LARGE),
        runner.SubmittedPart("last", "status.txt", "text/plain", TEXT),
    )
    expected = (
        text_reference(runner, upload_id, "first"),
        runner.ExpectedPart(
            runner.PartKey(upload_id, "oversize", "oversize.txt", "text/plain", 128, LARGE_SHA),
            "intake_rejected",
        ),
        text_reference(runner, upload_id, "last"),
    )
    dispatched = []
    real = parser_service.parse_source_isolated

    def track(data, **kwargs):
        dispatched.append(kwargs["source_metadata"]["fixture_part_id"])
        return real(data, **kwargs)

    monkeypatch.setattr(parser_service, "parse_source_isolated", track)
    result = replay(runner, parser, runner.UploadFixture(upload_id, expected), parts)
    assert result.score.safe_correct and result.score.inventory_f1 == 1, result.score
    assert dispatched == ["first", "last"]
    rejection = result.parts[1]
    assert isinstance(rejection.intake_error, SourceTooLargeError)
    assert (
        rejection.disposition == "intake_rejected"
        and rejection.receipt is None
        and rejection.dispatch is None
    )
    assert len(parser.source_intake.repository.receipts) == 2
    _assert_solo(runner, parser, upload_id, (parts[0], parts[2]), (expected[0], expected[2]))


@WINDOWS
def test_real_windows_timeout_continues_batch_then_retries_only_middle_part(
    runner, make_parser, monkeypatch
):
    parser = make_parser(limits=ParserLimits(max_parser_seconds=3))
    fixture, parts = normal_case(runner)
    timeout = replace(
        fixture.expected[1],
        disposition="timeout",
        route=(InputFamily.UNKNOWN, "worker_failed"),
        content=(),
    )
    stalled_fixture = replace(
        fixture, expected=(fixture.expected[0], timeout, *fixture.expected[2:])
    )
    isolated._get_profile(isolated._resolve_worker_runtime(BASELINE_RUNTIME_ID))
    launch_real = isolated.create_worker_process
    launches = []
    terminated, reaped = set(), []

    class ObservedStall:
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

    def launch_only_one_stall(**kwargs):
        launches.append(len(launches))
        if len(launches) != 2:
            return launch_real(**kwargs)
        kwargs["arguments"] = (*kwargs["arguments"][:-1], "import time; time.sleep(15)")
        return ObservedStall(launch_real(**kwargs))

    with monkeypatch.context() as patch:
        patch.setattr(isolated, "create_worker_process", launch_only_one_stall)
        result = replay(runner, parser, stalled_fixture, parts)
    assert result.score.safe_correct and result.score.inventory_f1 == 1, result.score
    assert len(launches) == 4 and len(reaped) == 1 and terminated == {reaped[0]}
    assert [row.disposition for row in result.parts] == [
        "complete",
        "timeout",
        "unsupported",
        "complete",
    ]
    stalled = result.parts[1]
    assert (
        stalled.dispatch.error.deadline_phase == "exchange" and not stalled.dispatch.result.blocks
    )
    assert stalled.dispatch.result.processing_run.status == ProcessingState.FAILED
    with isolated.parser_capacity_slot(), isolated.parser_capacity_slot():
        with pytest.raises(isolated.ParserCapacityError), isolated.parser_capacity_slot():
            pytest.fail("a third slot was available")
    retried = runner.retry_upload_part(
        fixture.upload_id, parts[1], stalled, parser, **credentials()
    )
    assert retried.attempt_number == 2 and retried.receipt == stalled.receipt
    assert retried.dispatch.result.source_digest == stalled.dispatch.result.source_digest
    assert (
        retried.dispatch.result.processing_run.run_id
        != stalled.dispatch.result.processing_run.run_id
    )
    updated = (result.parts[0], retried, *result.parts[2:])
    assert len(updated) == 4 and runner.score_upload(fixture, updated).safe_correct


@pytest.mark.parametrize(
    ("fault", "counts", "order"),
    [
        ("missing", (2, 0, 1), False),
        ("extra", (3, 1, 0), False),
        ("reordered", (3, 0, 0), False),
        ("wrong_binding", (2, 1, 1), False),
    ],
)
def test_inventory_alignment_exercises_missing_extra_order_and_wrong_binding(
    runner, fault, counts, order
):
    # Controlled rejection rows isolate inventory arithmetic from Windows dispatch.
    normal, _ = normal_case(runner)
    items = tuple(runner.ExpectedPart(part.key, "intake_rejected") for part in normal.expected[:3])
    fixture = runner.UploadFixture(normal.upload_id, items)
    rows = tuple(
        runner.ObservedPart(
            part.key,
            i,
            "intake_rejected",
            None,
            None,
            False,
            intake_error=SourceTooLargeError("controlled size rejection"),
        )
        for i, part in enumerate(items)
    )
    assert runner.score_upload(fixture, rows).safe_correct
    if fault == "missing":
        rows = rows[:1] + rows[2:]
    elif fault == "extra":
        rows = (*rows, replace(rows[-1], position=3))
    elif fault == "reordered":
        rows = (replace(rows[1], position=0), replace(rows[0], position=1), rows[2])
    else:
        rows = (rows[0], replace(rows[1], key=replace(rows[1].key, sha256=OPAQUE_SHA)), rows[2])
    score = runner.score_upload(fixture, rows)
    assert (score.true_positive, score.false_positive, score.false_negative) == counts
    assert score.order_match is order and not score.safe_correct
    tp, fp, fn = counts
    assert score.inventory_f1 == 2 * tp / (2 * tp + fp + fn)


def test_duplicate_submitted_occurrence_is_rejected_before_intake(runner, make_parser, monkeypatch):
    parser = make_parser()
    fixture, parts = normal_case(runner)
    monkeypatch.setattr(
        parser.source_intake, "accept", lambda *a, **kw: pytest.fail("intake was called")
    )
    with pytest.raises(runner.ValidationError, match="distinct submitted occurrences"):
        replay(runner, parser, fixture, (parts[0], parts[0]))


def test_rejection_without_typed_intake_evidence_gets_no_inventory_credit(runner):
    normal, _ = normal_case(runner)
    expected = runner.ExpectedPart(normal.expected[0].key, "intake_rejected")
    fixture = runner.UploadFixture(normal.upload_id, (expected,))
    false_claim = runner.ObservedPart(expected.key, 0, "intake_rejected", None, None, False)
    score = runner.score_upload(fixture, (false_claim,))
    assert (score.true_positive, score.false_positive, score.false_negative) == (0, 1, 1)
    assert not score.safe_correct


@WINDOWS
@pytest.mark.parametrize("boundary", ["raw", "public"])
@pytest.mark.parametrize("field", ["value", "locator"])
def test_csv_typed_content_failure_remains_distinct_from_inventory(
    runner, make_parser, monkeypatch, boundary, field
):
    parser = make_parser()
    normal, parts = normal_case(runner)
    fixture = runner.UploadFixture(normal.upload_id, (normal.expected[1],))
    valid = replay(runner, parser, fixture, (parts[1],))
    assert valid.score.safe_correct
    (row,) = valid.parts
    raw = row.dispatch.reply
    header, rest = raw.output.blocks

    def wrong_header(block):
        if field == "value":
            return block.model_copy(update={"value": {**block.value, "candidate_header": 1}})
        coords = {**block.locator.coordinates, "physical_line_start": 1.0}
        return block.model_copy(
            update={"locator": block.locator.model_copy(update={"coordinates": coords})}
        )

    if boundary == "raw":
        raw = raw._replace(
            output=raw.output.model_copy(update={"blocks": (wrong_header(header), rest)})
        )
    else:
        bind = parser_service._bind_worker_output

        def alter_binding(output, context):
            bound = bind(output, context)
            header, rest = bound.blocks
            return bound.model_copy(update={"blocks": (wrong_header(header), rest)})

        monkeypatch.setattr(parser_service, "_bind_worker_output", alter_binding)
    monkeypatch.setattr(parser_service, "parse_source_isolated", lambda *a, **kw: raw)
    result = replay(runner, parser, fixture, (parts[1],))
    assert result.score.inventory_f1 == 1 and result.score.order_match
    assert not result.score.safe_correct and result.score.failures == (
        "csv:invalid_binding_or_outcome",
    )


@WINDOWS
def test_false_complete_csv_ledger_cannot_earn_safety_credit(runner, make_parser, monkeypatch):
    parser = make_parser()
    normal, parts = normal_case(runner)
    fixture = runner.UploadFixture(normal.upload_id, (normal.expected[1],))
    valid = replay(runner, parser, fixture, (parts[1],))
    assert valid.score.safe_correct
    raw = valid.parts[0].dispatch.reply
    zero = CompletenessLedger(
        unit_name="table_rows",
        expected=0,
        attempted=0,
        completed=0,
        skipped=0,
        failed=0,
        verifiable=True,
    )
    invalid = raw._replace(output=raw.output.model_copy(update={"completeness": (zero,)}))
    monkeypatch.setattr(parser_service, "parse_source_isolated", lambda *a, **kw: invalid)
    result = replay(runner, parser, fixture, (parts[1],))
    assert result.parts[0].dispatch.result.is_complete()
    assert result.score.inventory_f1 == 1 and not result.score.safe_correct


@WINDOWS
def test_aliased_source_ids_lose_inventory_credit_for_both_occurrences(runner, make_parser):
    parser = make_parser()
    fixture, parts = normal_case(runner)
    valid = replay(runner, parser, fixture, parts)
    assert valid.score.safe_correct
    first, csv, opaque, last = valid.parts
    invalid = replace(last, receipt=first.receipt)
    score = runner.score_upload(fixture, (first, csv, opaque, invalid))
    assert (score.true_positive, score.false_positive, score.false_negative) == (2, 2, 2)
    assert score.inventory_f1 == 1 / 2 and not score.safe_correct
    assert "accepted_occurrences_share_source_identity" in score.failures
