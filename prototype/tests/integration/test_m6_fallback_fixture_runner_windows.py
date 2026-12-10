"""Source preservation and typed fallback outcomes through real M5/M6 intake."""

from __future__ import annotations

import os
from dataclasses import replace
from io import BytesIO
from pathlib import Path

import pytest

from memory_service.core.contracts import ContentDigest, Locator, Operation, ProcessingState
from memory_service.core.parsing import isolated
from memory_service.core.parsing import service as parser_service
from memory_service.core.parsing.models import (
    AdapterOutput,
    Detection,
    InputFamily,
    ParseBlock,
    ParserLimits,
)
from memory_service.core.parsing.registry import build_default_registry
from memory_service.core.parsing.service import ParserService, ParserSourceIntegrityError
from memory_service.core.parsing.windows_launcher import BASELINE_RUNTIME_ID
from memory_service.core.source_intake import IntakeDeniedError, SourceIntakeService
from memory_service.core.source_store import ContentAddressedFileStore, SourceIntegrityError

from .test_m6_source_intake_integration import _caller, _MemoryRepository

WINDOWS = pytest.mark.skipif(os.name != "nt", reason="requires the Windows AppContainer")
SCOPE = "scope:m6"
ROOT = Path(__file__).parents[3]
IMAGE_FIXTURES = Path(__file__).parents[1] / "fixtures" / "m6_image_metadata"
ROUTER = ("unsupported-content-router", "0.1.0")
DOCUMENT = ("local-document-parsers", "1.0.0")
NO_ADAPTER = "no_validated_adapter_for_detected_family"
VISUAL = "image_text_and_visual_semantics_not_parsed"
CONFLICT = (
    "filename_extension_conflicts_with_detected_content",
    "declared_media_type_conflicts_with_detected_content",
)
WORKER_ERROR = ("parser_worker_error:ParserWorkerError", "adapter_error:ParserWorkerError")


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2] / "scripts"))
    import run_m6_fallback_fixture

    return run_m6_fallback_fixture


@pytest.fixture
def services(tmp_path):
    store = ContentAddressedFileStore(
        tmp_path / "source-store", repository_root=ROOT, max_source_bytes=1024 * 1024
    )
    return SourceIntakeService(store, _MemoryRepository()), store


def fixture_case(runner, name):
    expect = runner.ExpectedFallback
    if name == "empty":
        return runner.FallbackFixture(
            name,
            b"",
            0,
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
            "empty.txt",
            "text/plain",
            expect(
                "unsupported",
                (InputFamily.UNKNOWN, "empty"),
                ("source_contains_no_bytes",),
                ROUTER,
                ("source_contains_no_bytes",),
                ("source_contains_no_bytes",),
                ("empty_source",),
            ),
        )
    if name == "opaque":
        return runner.FallbackFixture(
            name,
            b"\0\xff\x81\0D07",
            7,
            "2cdb4e7d9ff550512806afcd69f22d2459cb2482d55a00dbdf1b615498640546",
            "opaque.bin",
            "application/octet-stream",
            expect(
                "unsupported",
                (InputFamily.UNKNOWN, "binary"),
                raw_adapter=ROUTER,
                evidence=("unrecognized_binary",),
            ),
        )
    if name == "broken-json":
        return runner.FallbackFixture(
            name,
            b'{"name":',
            8,
            "0908e12ebfb4efa061eb5a29c801c7431d2c3006f96cf4bcefc1ee61a80a4342",
            "broken.json",
            "application/json",
            expect(
                "malformed",
                (InputFamily.STRUCTURED, "json_malformed"),
                (NO_ADAPTER,),
                ROUTER,
                (NO_ADAPTER,),
                evidence=("json_like_prefix",),
            ),
        )
    if name == "svg":
        warning = "svg_vector_content_preserved_but_not_rendered_or_ocr_parsed"
        return runner.FallbackFixture(
            name,
            (IMAGE_FIXTURES / "plain.svg").read_bytes(),
            107,
            "35c742dd0c7cbf1d39fd40dd59105ab59950c9419d5e34d585ce2a221325927b",
            "plain.svg",
            "image/svg+xml",
            expect(
                "source_only",
                (InputFamily.IMAGE, "svg"),
                (warning,),
                DOCUMENT,
                (warning,),
                evidence=("svg_root_signature",),
            ),
        )
    assert name == "mislabeled-png"
    return runner.FallbackFixture(
        name,
        (IMAGE_FIXTURES / "alpha.png").read_bytes(),
        82,
        "a842b05ac374b93e899019ed7c3906928e9945d29ff80ae915830b4ecba6b5be",
        "image.json",
        "application/json",
        expect(
            "metadata",
            (InputFamily.IMAGE, "png"),
            (*CONFLICT, VISUAL),
            DOCUMENT,
            (VISUAL,),
            CONFLICT,
            ("png_signature",),
            png_metadata=runner.PngMetadata(12, 8, "RGBA", 1),
        ),
    )


def parse_fixture(runner, fixture, intake, *, limits=None, receipt=None, attempt_number=1):
    parser = ParserService(intake, build_default_registry(), limits=limits)
    return runner.run_fallback_fixture(
        fixture,
        parser,
        writer=_caller(Operation.MEMORY_WRITE),
        reader=_caller(Operation.RECORD_READ),
        scope_id=SCOPE,
        receipt=receipt,
        attempt_number=attempt_number,
    )


@WINDOWS
def test_live_single_source_fallback_matrix(runner, services):
    intake, _ = services
    names = ("empty", "opaque", "broken-json", "svg", "mislabeled-png")
    runs = [parse_fixture(runner, fixture_case(runner, name), intake) for name in names]
    for run, name in zip(runs, names, strict=True):
        assert run.score.safe_correct, (name, run.score, run.worker_reply, run.result)
        assert run.source_preserved and run.dispatch_count == 1 and not run.score.publishable
    assert len({run.receipt.source_id for run in runs}) == len(runs)
    assert [run.score.observed for run in runs] == [
        "unsupported",
        "unsupported",
        "malformed",
        "source_only",
        "metadata",
    ]
    assert [len(run.result.blocks) for run in runs] == [0, 0, 0, 0, 1]
    tally = runner.tally_fallback(run.score for run in runs)
    assert (tally.safe_correct, tally.assessed, tally.fraction) == (5, 5, 1)


def test_png_reference_is_required_and_strict(runner):
    with pytest.raises(runner.ValidationError, match="needs its own reference"):
        runner.ExpectedFallback("metadata", (InputFamily.IMAGE, "png"))
    for invalid in (True, 128.0, 0):
        with pytest.raises(runner.ValidationError, match="positive integer"):
            runner.PngMetadata(invalid, 80, "RGB", 1)


@WINDOWS
def test_live_generic_worker_failure_is_distinct_from_timeout(runner, services):
    intake, _ = services
    expected = runner.ExpectedFallback(
        "failed", (InputFamily.UNKNOWN, "worker_failed"), WORKER_ERROR
    )
    fixture = replace(fixture_case(runner, "mislabeled-png"), expected=expected)
    result = parse_fixture(runner, fixture, intake, limits=ParserLimits(max_output_bytes=384))
    assert result.score.safe_correct and result.score.observed == "failed", result
    assert result.worker_error.deadline_phase is None and result.worker_reply is None
    assert "normalized_output_exceeded_limit" in str(result.worker_error)
    assert result.source_preserved and not result.result.blocks


@WINDOWS
@pytest.mark.parametrize("case", ["mislabeled-png", "broken-json"])
def test_real_service_timeout_reaps_worker_frees_slots_and_retries(
    runner, services, monkeypatch, case
):
    intake, _ = services
    isolated._get_profile(isolated._resolve_worker_runtime(BASELINE_RUNTIME_ID))
    launch_real = isolated.create_worker_process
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
        return ObservedWorker(launch_real(**kwargs))

    fixture = fixture_case(runner, case)
    timeout = runner.ExpectedFallback(
        "timeout", (InputFamily.UNKNOWN, "worker_failed"), WORKER_ERROR
    )
    with monkeypatch.context() as observer:
        observer.setattr(isolated, "create_worker_process", launch_stall)
        result = parse_fixture(
            runner,
            replace(fixture, expected=timeout),
            intake,
            limits=ParserLimits(max_parser_seconds=3),
        )
    assert result.score.safe_correct and result.score.observed == "timeout", result
    assert result.worker_error.deadline_phase == "exchange" and result.worker_reply is None
    assert (
        result.result.processing_run.status == ProcessingState.FAILED and not result.result.blocks
    )
    assert result.source_preserved and len(reaped) == 1 and terminated == {reaped[0]}
    with isolated.parser_capacity_slot(), isolated.parser_capacity_slot():
        with pytest.raises(isolated.ParserCapacityError), isolated.parser_capacity_slot():
            pytest.fail("a third slot was available")
    retry = parse_fixture(runner, fixture, intake, receipt=result.receipt, attempt_number=2)
    assert retry.score.safe_correct and retry.score.observed == fixture.expected.outcome
    assert retry.worker_error is None and retry.worker_reply is not None and retry.source_preserved
    assert (
        retry.receipt == result.receipt
        and retry.result.source_digest == result.result.source_digest
    )
    assert retry.result.processing_run.run_id != result.result.processing_run.run_id


def _never_dispatch(*args, **kwargs):
    pytest.fail("worker dispatch should have stopped before launch")


def test_m6_input_limit_preserves_a_source_already_accepted_by_m5(runner, services, monkeypatch):
    intake, _ = services
    monkeypatch.setattr(parser_service, "parse_source_isolated", _never_dispatch)
    expected = runner.ExpectedFallback(
        "input_limit",
        (InputFamily.UNKNOWN, "input_over_limit"),
        ("source exceeds the configured M6 input-byte limit",),
    )
    fixture = replace(fixture_case(runner, "mislabeled-png"), expected=expected)
    result = parse_fixture(
        runner, fixture, intake, limits=ParserLimits(max_input_bytes=fixture.size - 1)
    )
    assert result.score.safe_correct and result.dispatch_count == 0 and result.source_preserved
    assert not result.result.blocks and result.worker_error is None


def test_capacity_denies_admission_before_source_read_or_worker_launch(
    runner, services, monkeypatch
):
    intake, _ = services
    reads = []
    read_source = intake.read_source

    def tracked_read(**kwargs):
        reads.append(kwargs)
        return read_source(**kwargs)

    monkeypatch.setattr(intake, "read_source", tracked_read)
    monkeypatch.setattr(parser_service, "parse_source_isolated", _never_dispatch)
    fixture = replace(
        fixture_case(runner, "opaque"), expected=runner.ExpectedFallback("capacity", None)
    )
    with isolated.parser_capacity_slot(), isolated.parser_capacity_slot():
        result = parse_fixture(runner, fixture, intake)
    assert result.score.safe_correct and result.result is None and result.dispatch_count == 0
    assert isinstance(result.worker_error, isolated.ParserCapacityError)
    assert (
        len(reads) == 1 and result.source_preserved
    )  # The harness performs the authorized readback.


def test_unauthorized_calls_and_corrupt_reads_stop_before_dispatch(runner, services, monkeypatch):
    intake, store = services
    monkeypatch.setattr(parser_service, "parse_source_isolated", _never_dispatch)
    fixture = fixture_case(runner, "opaque")
    admitted = parse_fixture(
        runner,
        replace(
            fixture,
            expected=runner.ExpectedFallback(
                "input_limit",
                (InputFamily.UNKNOWN, "input_over_limit"),
                ("source exceeds the configured M6 input-byte limit",),
            ),
        ),
        intake,
        limits=ParserLimits(max_input_bytes=1),
    )
    parser = ParserService(intake, build_default_registry())
    receipt = admitted.receipt
    reader = _caller(Operation.RECORD_READ)
    wrong_scope = reader.model_copy(
        update={
            "access": reader.access.model_copy(
                update={"allowed_scope_ids": frozenset({"scope:other"})}
            )
        }
    )
    for rejected in (_caller(Operation.MEMORY_WRITE), wrong_scope):
        with pytest.raises(IntakeDeniedError):
            parser.parse_accepted_source(caller=rejected, receipt=receipt, scope_id=SCOPE)
    with pytest.raises(ValueError, match="receipt scope"):
        parser.parse_accepted_source(caller=reader, receipt=receipt, scope_id="scope:other")

    altered = b"X" * fixture.size
    original_read = intake.read_source

    def change_verified_stream(**kwargs):
        verified = original_read(**kwargs)
        verified.stream.close()
        return replace(verified, stream=BytesIO(altered))

    with monkeypatch.context() as tampered:
        tampered.setattr(intake, "read_source", change_verified_stream)
        with pytest.raises(ParserSourceIntegrityError, match="recorded digest"):
            parser.parse_accepted_source(caller=reader, receipt=receipt, scope_id=SCOPE)

    object_path = store._object_path(SCOPE, fixture.sha256).resolve(strict=True)
    assert object_path.is_relative_to(store.root.resolve())
    object_path.write_bytes(altered)
    with pytest.raises(SourceIntegrityError):
        parser.parse_accepted_source(caller=reader, receipt=receipt, scope_id=SCOPE)


@pytest.mark.parametrize("fault", ["suppressed_block", "false_complete", "wrong_digest"])
def test_unexpected_raw_evidence_cannot_earn_a_safe_outcome(runner, services, monkeypatch, fault):
    intake, _ = services
    fixture = fixture_case(runner, "opaque")
    unsupported = Detection(
        family="unknown",
        subtype="binary",
        confidence=0,
        supported=False,
        evidence=("unrecognized_binary",),
    )
    block = ParseBlock(
        block_id="adapter-block-0",
        kind="text",
        text="unexpected",
        source_digest=ContentDigest(
            algorithm="sha256", value="0" * 64 if fault == "wrong_digest" else fixture.sha256
        ),
        locator=Locator(kind="whole_source"),
        run_id="m6-isolated-worker",
        selector_version="m6-locator.v1",
    )
    status = ProcessingState.COMPLETE if fault == "false_complete" else ProcessingState.UNSUPPORTED
    output = AdapterOutput(status=status, blocks=() if fault == "false_complete" else (block,))
    monkeypatch.setattr(
        parser_service,
        "parse_source_isolated",
        lambda *args, **kwargs: (unsupported, output, *ROUTER),
    )
    result = parse_fixture(runner, fixture, intake)
    assert result.score.observed == "unsupported" and result.source_preserved
    assert not result.result.blocks and not result.score.safe_correct
    assert (
        "unexpected_worker_receipt" if fault == "false_complete" else "unexpected_worker_evidence"
    ) in result.score.checks_failed
    tally = runner.tally_fallback((result.score,))
    assert (tally.safe_correct, tally.assessed, tally.fraction) == (0, 1, 0)


def test_bad_fixture_digest_stops_before_intake(runner, services, monkeypatch):
    intake, _ = services
    monkeypatch.setattr(intake, "accept", _never_dispatch)
    invalid = replace(fixture_case(runner, "opaque"), data=b"X" * 7)
    with pytest.raises(runner.ValidationError, match="frozen identity"):
        parse_fixture(runner, invalid, intake)


def _limited_opaque_fixture(runner):
    return replace(
        fixture_case(runner, "opaque"),
        expected=runner.ExpectedFallback(
            "input_limit",
            (InputFamily.UNKNOWN, "input_over_limit"),
            ("source exceeds the configured M6 input-byte limit",),
        ),
    )


@pytest.mark.parametrize("fault", ["wrong_run", "other_intake"])
def test_retry_requires_exact_durable_receipt(runner, services, monkeypatch, fault):
    intake, _ = services
    monkeypatch.setattr(parser_service, "parse_source_isolated", _never_dispatch)
    fixture = _limited_opaque_fixture(runner)
    limits = ParserLimits(max_input_bytes=1)
    first = parse_fixture(runner, fixture, intake, limits=limits)
    if fault == "wrong_run":
        receipt = first.receipt.model_copy(update={"processing_run_id": "altered-run"})
    else:
        receipt = parse_fixture(
            runner, replace(fixture, case_id="other-intake"), intake, limits=limits
        ).receipt
        assert receipt.source_id != first.receipt.source_id
    monkeypatch.setattr(ParserService, "parse_accepted_source", _never_dispatch)
    with pytest.raises(runner.ValidationError, match="durable fixture intake"):
        parse_fixture(runner, fixture, intake, receipt=receipt, attempt_number=2)


def test_post_parse_corruption_counts_as_a_failed_preservation_check(runner, services, monkeypatch):
    intake, store = services
    fixture = _limited_opaque_fixture(runner)
    original_read = intake.read_source
    reads = 0

    def corrupt_on_readback(**kwargs):
        nonlocal reads
        reads += 1
        if reads == 2:
            path = store._object_path(SCOPE, fixture.sha256).resolve(strict=True)
            assert path.is_relative_to(store.root.resolve())
            path.write_bytes(b"X" * fixture.size)
        return original_read(**kwargs)

    monkeypatch.setattr(intake, "read_source", corrupt_on_readback)
    monkeypatch.setattr(parser_service, "parse_source_isolated", _never_dispatch)
    result = parse_fixture(runner, fixture, intake, limits=ParserLimits(max_input_bytes=1))
    assert result.score.observed == "input_limit" and not result.source_preserved
    assert result.preservation_error == "SourceIntegrityError"
    assert result.score.checks_failed == ("source_not_preserved",)
    assert runner.tally_fallback((result.score,)).fraction == 0


@WINDOWS
@pytest.mark.parametrize(
    ("boundary", "fault"),
    [
        ("raw", "boolean_frames"),
        ("raw", "float_dimensions"),
        ("raw", "float_locator"),
        ("raw", "digest"),
        ("public", "block_id"),
        ("public", "boolean_frames"),
        ("public", "float_dimensions"),
        ("public", "float_locator"),
    ],
)
def test_forged_png_evidence_stays_incorrect_after_service_binding(
    runner, services, monkeypatch, boundary, fault
):
    intake, _ = services
    fixture = fixture_case(runner, "mislabeled-png")
    original = parse_fixture(runner, fixture, intake)
    assert original.score.safe_correct
    raw = original.worker_reply
    (block,) = raw.output.blocks

    def change(block):
        if fault == "boolean_frames":
            return block.model_copy(update={"value": {**block.value, "frame_count": True}})
        if fault == "float_dimensions":
            return block.model_copy(update={"value": {**block.value, "width": 12.0}})
        if fault == "float_locator":
            coords = {**block.locator.coordinates, "pixel_width": 12.0}
            return block.model_copy(
                update={"locator": block.locator.model_copy(update={"coordinates": coords})}
            )
        if fault == "digest":
            return block.model_copy(
                update={"source_digest": ContentDigest(algorithm="sha256", value="0" * 64)}
            )
        return block.model_copy(update={"block_id": "other-block"})

    if boundary == "raw":
        block = change(block)
    else:
        real_bind = parser_service._bind_worker_output

        def substitute_bound_block(output, context):
            bound = real_bind(output, context)
            (only,) = bound.blocks
            return bound.model_copy(update={"blocks": (change(only),)})

        monkeypatch.setattr(parser_service, "_bind_worker_output", substitute_bound_block)
    reply = raw._replace(output=raw.output.model_copy(update={"blocks": (block,)}))
    monkeypatch.setattr(parser_service, "parse_source_isolated", lambda *args, **kwargs: reply)
    result = parse_fixture(runner, fixture, intake, receipt=original.receipt, attempt_number=2)
    assert result.score.observed == "metadata" and not result.score.safe_correct
    assert result.source_preserved
    assert result.result.blocks[0].source_digest.value == fixture.sha256
    issue = (
        "invalid_metadata_evidence"
        if fault in {"boolean_frames", "float_dimensions", "float_locator"}
        else "invalid_block_binding"
    )
    assert issue in result.score.checks_failed
