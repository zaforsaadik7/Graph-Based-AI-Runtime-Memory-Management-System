"""Assess saved engineering cases through authorized intake and isolated dispatch."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from io import BytesIO
from typing import Any, Literal
from unittest.mock import patch

from run_m6_json_fixture import WorkerReply
from validate_m6_reference_dataset import ValidationError

from memory_service.core.contracts import (
    CallerContext,
    ContentDigest,
    IntakeReceipt,
    ProcessingState,
    Provenance,
)
from memory_service.core.neo4j_storage import stable_application_id
from memory_service.core.parsing import service as parser_service
from memory_service.core.parsing.isolated import ParserCapacityError, ParserWorkerError
from memory_service.core.parsing.models import (
    CompletenessLedger,
    InputFamily,
    ParseBlock,
    ParseResult,
    ParserLimits,
)
from memory_service.core.parsing.service import ParserService
from memory_service.core.source_intake import (
    IntakeDeniedError,
    IntakeIntegrityError,
    SourceIntakeService,
)
from memory_service.core.source_store import SourceIntegrityError

Outcome = Literal[
    "unsupported",
    "malformed",
    "source_only",
    "metadata",
    "truncated_pdf",
    "input_limit",
    "timeout",
    "capacity",
    "failed",
    "unexpected",
]
Route = tuple[InputFamily, str]
_STATUS = {
    "unsupported": ProcessingState.UNSUPPORTED,
    "malformed": ProcessingState.UNSUPPORTED,
    "source_only": ProcessingState.PARTIAL,
    "metadata": ProcessingState.PARTIAL,
    "truncated_pdf": ProcessingState.FAILED,
    "input_limit": ProcessingState.FAILED,
    "timeout": ProcessingState.FAILED,
    "failed": ProcessingState.FAILED,
}


@dataclass(frozen=True)
class PngMetadata:
    width: int
    height: int
    mode: str
    frame_count: int

    def __post_init__(self) -> None:
        if (
            any(
                type(value) is not int or value < 1
                for value in (self.width, self.height, self.frame_count)
            )
            or type(self.mode) is not str
            or not self.mode.strip()
        ):
            raise ValidationError(
                "PNG references need positive integer dimensions and frame count, and a mode"
            )


@dataclass(frozen=True)
class ExpectedFallback:
    outcome: Outcome
    route: Route | None
    warnings: tuple[str, ...] = ()
    raw_adapter: tuple[str, str] | None = None
    raw_warnings: tuple[str, ...] = ()
    raw_detection_warnings: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()
    png_metadata: PngMetadata | None = None

    def __post_init__(self) -> None:
        if (self.outcome == "metadata") != (self.png_metadata is not None):
            raise ValidationError("A PNG metadata outcome needs its own reference")


@dataclass(frozen=True)
class FallbackFixture:
    case_id: str
    data: bytes
    size: int
    sha256: str
    filename: str
    media_type: str
    expected: ExpectedFallback

    def validate(self) -> None:
        if (
            not isinstance(self.data, bytes)
            or len(self.data) != self.size
            or self.size > 64 * 1024
            or hashlib.sha256(self.data).hexdigest() != self.sha256
        ):
            raise ValidationError("Fallback fixture bytes disagree with its frozen identity")


@dataclass(frozen=True)
class FallbackScore:
    expected: Outcome
    observed: Outcome
    checks_failed: tuple[str, ...]
    evidence_grade: Literal["engineering_fixture"] = field(
        default="engineering_fixture", init=False
    )
    publishable: Literal[False] = field(default=False, init=False)

    @property
    def safe_correct(self) -> bool:
        return not self.checks_failed


@dataclass(frozen=True)
class FallbackRun:
    receipt: IntakeReceipt
    result: ParseResult | None
    worker_reply: WorkerReply | None
    worker_error: ParserWorkerError | None
    dispatch_count: int
    source_preserved: bool
    score: FallbackScore
    preservation_error: str | None = None


@dataclass(frozen=True)
class DispatchInput:
    sha256: str
    media_type: str
    metadata: dict[str, object]
    runtime_id: str | None = None
    evaluation_language: str | None = None


@dataclass(frozen=True)
class FixtureDispatch:
    result: ParseResult | None
    reply: WorkerReply | None
    error: ParserWorkerError | None
    inputs: tuple[DispatchInput, ...]
    worker_configurations: tuple[tuple[ParserLimits, bool], ...] = ()


@dataclass(frozen=True)
class FallbackTally:
    safe_correct: int
    assessed: int

    @property
    def fraction(self) -> float | None:
        return self.safe_correct / self.assessed if self.assessed else None


def tally_fallback(scores: Iterable[FallbackScore]) -> FallbackTally:
    scores = tuple(scores)
    return FallbackTally(sum(score.safe_correct for score in scores), len(scores))


def _outcome(result: ParseResult | None, error: ParserWorkerError | None) -> Outcome:
    if isinstance(error, ParserCapacityError):
        return "capacity"
    if error is not None:
        return "timeout" if error.deadline_phase is not None else "failed"
    if result is None:
        return "unexpected"
    status = result.processing_run.status
    subtype = result.detection.subtype
    if status == ProcessingState.UNSUPPORTED:
        return "malformed" if subtype == "json_malformed" else "unsupported"
    if status == ProcessingState.FAILED:
        if (result.detection.family, subtype) == (InputFamily.PDF, "pdf") and (
            "pdf_unexpected_eof" in result.processing_run.warnings
        ):
            return "truncated_pdf"
        return "input_limit" if subtype == "input_over_limit" else "failed"
    if status == ProcessingState.PARTIAL:
        if subtype == "svg":
            return "source_only"
        if subtype == "png":
            return "metadata"
    return "unexpected"


def _check_blocks(reply: WorkerReply, result: ParseResult, digest: ContentDigest) -> bool:
    blocks = reply.output.blocks
    if len(blocks) != len(result.blocks):
        return False
    for index, (raw, bound) in enumerate(zip(blocks, result.blocks, strict=True)):
        bound_id = stable_application_id(
            "parse-block",
            result.source_id,
            result.processing_run.run_id,
            str(index),
            "isolated-parser-worker",
            reply.adapter_version,
        )
        if (
            raw.source_digest != digest
            or raw.run_id != "m6-isolated-worker"
            or raw.block_id != f"adapter-block-{index}"
            or raw.selector_version != "m6-locator.v1"
            or bound
            != raw.model_copy(
                update={
                    "source_digest": digest,
                    "run_id": result.processing_run.run_id,
                    "block_id": bound_id,
                }
            )
        ):
            return False
    return True


def _check_png(reply: WorkerReply, result: ParseResult, reference: PngMetadata | None) -> bool:
    ledger = CompletenessLedger(
        unit_name="image_visual_content",
        expected=1,
        attempted=1,
        completed=0,
        skipped=1,
        failed=0,
        reasons=("ocr_or_vision_adapter_not_enabled",),
        verifiable=True,
    )
    if (
        reference is None
        or len(reply.output.blocks) != 1
        or len(result.blocks) != 1
        or result.completeness != (ledger,)
        or reply.output.completeness != (ledger,)
    ):
        return False
    return all(
        _exact_png_metadata(block, reference)
        for block in (reply.output.blocks[0], result.blocks[0])
    )


def _exact_png_metadata(block: ParseBlock, reference: PngMetadata) -> bool:
    value = block.value
    coords = block.locator.coordinates
    return (
        block.kind == "image_metadata"
        and block.text is None
        and block.locator.kind == "whole_image"
        and coords
        == {"pixel_width": reference.width, "pixel_height": reference.height, "origin": "top_left"}
        and all(type(coords[key]) is int for key in ("pixel_width", "pixel_height"))
        and isinstance(value, dict)
        and value
        == {
            "format": "PNG",
            "width": reference.width,
            "height": reference.height,
            "mode": reference.mode,
            "frame_count": reference.frame_count,
        }
        and all(type(value[key]) is int for key in ("width", "height", "frame_count"))
        and block.warnings == ("image_text_and_visual_semantics_not_parsed",)
    )


def score_fallback(
    fixture: FallbackFixture,
    receipt: IntakeReceipt,
    result: ParseResult | None,
    worker: WorkerReply | None,
    error: ParserWorkerError | None,
    dispatch_count: int,
    preserved: bool,
    attempt_number: int,
) -> FallbackScore:
    expected = fixture.expected
    observed = _outcome(result, error)
    failures = []
    if observed != expected.outcome:
        failures.append("unexpected_outcome")
    if not preserved:
        failures.append("source_not_preserved")
    should_dispatch = expected.raw_adapter is not None or expected.outcome in {"timeout", "failed"}
    if dispatch_count != int(should_dispatch):
        failures.append("unexpected_dispatch_count")
    if expected.outcome == "timeout" and (error is None or error.deadline_phase != "exchange"):
        failures.append("unexpected_deadline_phase")
    if expected.outcome in {"timeout", "failed"} and (
        error is None
        or (expected.outcome == "failed" and error.deadline_phase is not None)
        or worker is not None
    ):
        failures.append("invalid_worker_failure")
    if expected.outcome == "truncated_pdf" and (worker is None or error is not None):
        failures.append("missing_or_failed_pdf_worker_reply")
    if expected.raw_adapter is None and worker is not None:
        failures.append("unexpected_worker_reply")
    if result is None:
        if expected.outcome != "capacity":
            failures.append("missing_service_result")
        return FallbackScore(expected.outcome, observed, tuple(failures))

    if expected.outcome == "capacity":
        failures.append("unexpected_service_result")
    digest = ContentDigest(algorithm="sha256", value=fixture.sha256)
    run = result.processing_run
    if run.status != _STATUS.get(expected.outcome):
        failures.append("unexpected_service_status")
    run_id = (
        receipt.processing_run_id
        if attempt_number == 1
        else stable_application_id(
            "processing-run-attempt", receipt.processing_run_id, str(attempt_number)
        )
    )
    if (result.source_id, result.scope_id, result.source_digest, run.source_id, run.run_id) != (
        receipt.source_id,
        receipt.scope_id,
        digest,
        receipt.source_id,
        run_id,
    ) or run.output_ids != tuple(block.block_id for block in result.blocks):
        failures.append("invalid_service_identity")
    if (
        result.detection.family,
        result.detection.subtype,
    ) != expected.route or run.warnings != expected.warnings:
        failures.append("unexpected_service_route_or_warnings")
    if expected.outcome != "metadata" and (result.blocks or result.completeness):
        failures.append("unexpected_service_evidence")

    if expected.raw_adapter is not None:
        if worker is None:
            failures.append("missing_worker_reply")
        else:
            detection, output, name, version = worker
            if (
                (name, version) != expected.raw_adapter
                or (detection.family, detection.subtype) != expected.route
                or detection.supported != (detection.family != InputFamily.UNKNOWN)
                or detection.warnings != expected.raw_detection_warnings
                or not all(item in detection.evidence for item in expected.evidence)
                or output.status != run.status
                or output.warnings != expected.raw_warnings
            ):
                failures.append("unexpected_worker_receipt")
            if expected.outcome == "metadata":
                if not _check_png(worker, result, expected.png_metadata):
                    failures.append("invalid_metadata_evidence")
            elif output.blocks or output.completeness:
                failures.append("unexpected_worker_evidence")
            if not _check_blocks(worker, result, digest):
                failures.append("invalid_block_binding")
    return FallbackScore(expected.outcome, observed, tuple(failures))


def _check_readback(
    intake: SourceIntakeService,
    reader: CallerContext,
    receipt: IntakeReceipt,
    fixture: FallbackFixture,
) -> tuple[bool, str | None]:
    try:
        readback = intake.read_source(
            caller=reader, source_id=receipt.source_id, scope_id=receipt.scope_id
        )
        with readback.stream as stream:
            preserved = (
                (readback.item.source_id, readback.item.scope_id)
                == (receipt.source_id, receipt.scope_id)
                and readback.item.content_digest
                == ContentDigest(algorithm="sha256", value=fixture.sha256)
                and readback.item.declared_media_type == fixture.media_type
                and readback.item.source_metadata.get("filename") == fixture.filename
                and stream.read(fixture.size + 1) == fixture.data
            )
    except IntakeDeniedError:
        raise
    except (LookupError, IntakeIntegrityError, SourceIntegrityError, OSError) as error:
        return False, type(error).__name__
    return preserved, None


def observe_fixture_parse(
    parser: ParserService,
    *,
    reader: CallerContext,
    receipt: IntakeReceipt,
    attempt_number: int,
    evaluate: Callable[[], ParseResult] | None = None,
) -> FixtureDispatch:
    """Observe the real worker call during a serial engineering fixture run."""
    worker_reply = None
    error = None
    inputs = []
    configurations = []
    real_dispatch = parser_service.parse_source_isolated

    def capture(data: bytes, **kwargs: Any) -> tuple:
        nonlocal worker_reply, error
        inputs.append(
            DispatchInput(
                hashlib.sha256(data).hexdigest(),
                kwargs["declared_media_type"],
                dict(kwargs["source_metadata"]),
                kwargs.get("runtime_id"),
                kwargs.get("evaluation_language"),
            )
        )
        configurations.append((kwargs["limits"], kwargs["include_pyav_media"]))
        try:
            raw = real_dispatch(data, **kwargs)
        except ParserWorkerError as failure:
            error = failure
            raise
        worker_reply = WorkerReply(*raw)
        return raw

    result = None
    with patch.object(parser_service, "parse_source_isolated", capture):
        try:
            if evaluate is None:
                result = parser.parse_accepted_source(
                    caller=reader,
                    receipt=receipt,
                    scope_id=receipt.scope_id,
                    attempt_number=attempt_number,
                )
            else:
                result = evaluate()
        except ParserCapacityError as failure:
            error = failure
    return FixtureDispatch(result, worker_reply, error, tuple(inputs), tuple(configurations))


def run_fallback_fixture(
    fixture: FallbackFixture,
    parser: ParserService,
    *,
    writer: CallerContext,
    reader: CallerContext,
    scope_id: str,
    receipt: IntakeReceipt | None = None,
    attempt_number: int = 1,
) -> FallbackRun:
    """Capture the same dispatch the service uses, in a single-case engineering run."""
    fixture.validate()
    intake = parser.source_intake
    saved_receipt = intake.accept(
        caller=writer,
        scope_id=scope_id,
        idempotency_key=fixture.case_id,
        stream=BytesIO(fixture.data),
        declared_media_type=fixture.media_type,
        provenance=Provenance(kind="synthetic_fallback_fixture"),
        source_metadata={"filename": fixture.filename},
    )
    if receipt is not None and receipt != saved_receipt:
        raise ValidationError("Retry receipt does not match the durable fixture intake")
    receipt = saved_receipt
    call = observe_fixture_parse(
        parser, reader=reader, receipt=receipt, attempt_number=attempt_number
    )
    preserved, preservation_error = _check_readback(intake, reader, receipt, fixture)
    score = score_fallback(
        fixture,
        receipt,
        call.result,
        call.reply,
        call.error,
        len(call.inputs),
        preserved,
        attempt_number,
    )
    return FallbackRun(
        receipt,
        call.result,
        call.reply,
        call.error,
        len(call.inputs),
        preserved,
        score,
        preservation_error,
    )
