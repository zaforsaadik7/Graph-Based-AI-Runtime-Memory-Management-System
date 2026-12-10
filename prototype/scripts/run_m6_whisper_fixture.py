"""Verify original-source and isolated-worker evidence for Whisper fixture scoring."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from hashlib import sha256
from io import BytesIO
from typing import Literal, Protocol

from run_m6_fallback_fixture import (
    DispatchInput,
    FixtureDispatch,
    _check_blocks,
    observe_fixture_parse,
)
from score_m6_english_fixture import Segment
from validate_m6_reference_dataset import ValidationError

from memory_service.core.contracts import (
    CallerContext,
    ContentDigest,
    IntakeReceipt,
    Locator,
    ProcessingState,
    Provenance,
)
from memory_service.core.neo4j_storage import canonical_json, stable_application_id
from memory_service.core.parsing.detection import detect_input
from memory_service.core.parsing.isolated import ParserCapacityError, worker_limits_for_runtime
from memory_service.core.parsing.models import InputFamily, ParseBlock, ParserLimits
from memory_service.core.parsing.output_budget import OutputBudget, ParserOutputBudgetExceeded
from memory_service.core.parsing.pcm_wav import SourceAudio, WavRejection
from memory_service.core.parsing.service import ParserService
from memory_service.core.parsing.whisper_adapter import (
    _MAX_SEGMENTS,
    _MAX_TEXT_BYTES,
    _OUTPUT_LIMIT,
    _STOP_REASONS,
    WHISPER_MAX_BYTES,
    WHISPER_NAME,
    WHISPER_VERSION,
    _frame_limit,
    _summary,
    inspect_whisper_wav,
    verify_whisper_response,
)
from memory_service.core.parsing.windows_launcher import WHISPER_RUNTIME_ID
from memory_service.core.parsing.worker import _PROTOCOL, _encode_json_bounded, _OutputLimitExceeded
from memory_service.core.source_intake import (
    IntakeDeniedError,
    IntakeIntegrityError,
    _request_fingerprint,
)
from memory_service.core.source_store import SourceIntegrityError

_MEDIA = "audio/wav"
_IDENTITY = WHISPER_NAME, WHISPER_VERSION
_INPUT_LIMIT = "source exceeds the configured M6 input-byte limit"
_WORKER_FAILURE = ("parser_worker_error:ParserWorkerError", "adapter_error:ParserWorkerError")
_WIRE_ERROR = "normalized_output_exceeded_limit"
# Upper bound for a legal transcript envelope. A UTF-8 text byte costs at most six JSON bytes.
# The fixed evidence fields, bounded integers, and per-block reserves fit in 2048 bytes per block.
_MAX_PLAUSIBLE_OUTPUT_BYTES = 6 * _MAX_TEXT_BYTES + 2048 * _MAX_SEGMENTS + 65536


@dataclass(frozen=True)
class WhisperFixtureProfile:
    language: Literal["en", "bn"]
    provenance: Provenance
    intake_key: str


class WavFixture(Protocol):
    filename: str
    data: bytes
    sha256: str

    def validate(self) -> SourceAudio | None: ...


def inspect_fixture_wav(fixture: WavFixture) -> SourceAudio | None:
    if (
        not isinstance(fixture.filename, str)
        or not fixture.filename.endswith(".wav")
        or not fixture.filename.isprintable()
        or len(fixture.filename) > 256
        or any(c in fixture.filename for c in "/\\:")
        or not isinstance(fixture.data, bytes)
        or len(fixture.data) > WHISPER_MAX_BYTES
        or sha256(fixture.data).hexdigest() != fixture.sha256
    ):
        raise ValidationError("Whisper fixture requires frozen bounded WAV bytes and filename")
    if fixture.data[:4] != b"RIFF" or fixture.data[8:12] != b"WAVE":
        raise ValidationError(
            "Whisper fixtures require a WAV signature, including rejection controls"
        )
    try:
        return inspect_whisper_wav(fixture.data, _MEDIA, ParserLimits())
    except WavRejection:
        return None


@dataclass(frozen=True)
class WhisperObservation[Score]:
    outcome: str
    score: Score | None = None
    elapsed_ms: int | None = None
    stop_reason: str | None = None
    emitted_segments: int = 0
    expected_segments: int | None = None
    output_cap_validation: Literal["verified", "unverified"] | None = None
    evidence_grade: Literal["engineering_fixture"] = field(
        default="engineering_fixture", init=False
    )
    publishable: Literal[False] = field(default=False, init=False)


@dataclass(frozen=True)
class WhisperRun[Fixture: WavFixture, Score]:
    fixture: Fixture
    receipt: IntakeReceipt
    call: FixtureDispatch
    preserved: bool
    observation: WhisperObservation[Score]


def _preserved(fixture, receipt, parser, reader, provenance) -> bool:
    try:
        read = parser.source_intake.read_source(
            caller=reader,
            source_id=receipt.source_id,
            scope_id=receipt.scope_id,
        )
        with read.stream as stream:
            return (
                (read.item.source_id, read.item.scope_id) == (receipt.source_id, receipt.scope_id)
                and read.item.source_metadata == {"filename": fixture.filename}
                and read.item.provenance == provenance
                and read.item.declared_media_type == _MEDIA
                and read.item.content_digest
                == ContentDigest(algorithm="sha256", value=fixture.sha256)
                and stream.read(len(fixture.data) + 1) == fixture.data
            )
    except IntakeDeniedError:
        raise
    except (LookupError, IntakeIntegrityError, SourceIntegrityError, OSError):
        return False


def run_whisper_fixture[Fixture: WavFixture, Score](
    fixture: Fixture,
    parser: ParserService,
    *,
    writer: CallerContext,
    reader: CallerContext,
    scope_id: str,
    profile: WhisperFixtureProfile,
    score_segments: Callable[[tuple[Segment, ...], SourceAudio, bool], Score],
    previous: WhisperRun[Fixture, Score] | None = None,
) -> WhisperRun[Fixture, Score]:
    fixture.validate()
    if previous and (
        previous.fixture != fixture
        or previous.receipt.scope_id != scope_id
        or not previous.preserved
    ):
        raise ValidationError("Whisper retry requires the original authorized fixture")
    limits = worker_limits_for_runtime(WHISPER_RUNTIME_ID, parser.limits)
    if limits != parser.limits:
        parser = ParserService(parser.source_intake, parser.registry, limits=limits)
    receipt = parser.source_intake.accept(
        caller=writer,
        scope_id=scope_id,
        idempotency_key=stable_application_id(profile.intake_key, scope_id, fixture.filename),
        stream=BytesIO(fixture.data),
        declared_media_type=_MEDIA,
        provenance=profile.provenance,
        source_metadata={"filename": fixture.filename},
    )
    if previous and previous.receipt != receipt:
        raise ValidationError("Whisper retry changed the durable intake receipt")

    def evaluate():
        return parser.evaluate_whisper_source(
            caller=reader,
            receipt=receipt,
            scope_id=scope_id,
            evaluation_language=profile.language,
        )

    call = observe_fixture_parse(
        parser, reader=reader, receipt=receipt, attempt_number=1, evaluate=evaluate
    )
    if (
        previous
        and previous.call.result is not None
        and call.result is not None
        and (previous.call.result.processing_run.run_id == call.result.processing_run.run_id)
    ):
        raise ValidationError("Whisper retry requires a fresh evaluation run")
    preserved = _preserved(fixture, receipt, parser, reader, profile.provenance)
    observation = score_whisper_evidence(
        fixture, receipt, call, limits, preserved, profile=profile, score_segments=score_segments
    )
    return WhisperRun(fixture, receipt, call, preserved, observation)


def _source_bound(fixture, receipt, digest, provenance) -> bool:
    return (
        receipt.request_fingerprint
        == _request_fingerprint(
            scope_id=receipt.scope_id,
            digest=digest.value,
            declared_media_type=_MEDIA,
            provenance=provenance,
            source_metadata={"filename": fixture.filename},
        )
        and receipt.source_id == stable_application_id("source", receipt.intake_id)
        and receipt.processing_run_id == stable_application_id("processing-run", receipt.intake_id)
    )


def _result_bound(result, receipt, digest, limits) -> bool:
    run = result.processing_run
    prefix, _, suffix = run.run_id.rpartition("_")
    return (
        (result.source_id, result.scope_id, result.source_digest)
        == (receipt.source_id, receipt.scope_id, digest)
        and prefix == "parser-evaluation-run"
        and len(suffix) == 64
        and all(c in "0123456789abcdef" for c in suffix)
        and run.source_id == receipt.source_id
        and run.configuration_version == limits.config_version
        and run.output_ids == tuple(block.block_id for block in result.blocks)
    )


def _payload(detection, identity, output):
    return {
        "protocol": _PROTOCOL,
        "detection": detection,
        "output": output,
        "adapter_name": identity[0],
        "adapter_version": identity[1],
    }


def _fits(payload, maximum: int) -> bool:
    try:
        _encode_json_bounded(payload, maximum)
    except _OutputLimitExceeded:
        return False
    return True


def _check_wire_failure(fixture, detection, limits) -> str:
    maximum = limits.max_output_bytes
    if maximum >= _MAX_PLAUSIBLE_OUTPUT_BYTES or not _fits(
        {"protocol": _PROTOCOL, "error": _WIRE_ERROR}, maximum
    ):
        return "invalid_evidence"
    try:
        inspect_whisper_wav(fixture.data, _MEDIA, limits)
    except WavRejection:
        return "unverified_wire_limit"
    # Check the shortest valid normal result as well as the zero-segment failure reasons.
    shortest = (
        _summary((), 0, None),
        *(
            _summary((), None, reason)
            for reason in (
                "asr_native_decode_failed",
                "asr_wav_decode_mismatch",
            )
        ),
    )
    if not any(_fits(_payload(detection, _IDENTITY, output), maximum) for output in shortest):
        return "wire_limit"
    return "unverified_wire_limit"


def _typed_values(block):
    return canonical_json(block.model_dump(mode="json", exclude={"run_id", "block_id"}))


def _check_output_cap(
    blocks, limits: ParserLimits, digest: ContentDigest, language: str
) -> Literal["verified", "unverified"]:
    """Reject impossible caps and state when the unseen next block prevents verification."""
    budget = OutputBudget(limits.max_output_bytes)
    for block in blocks:
        budget.reserve_block(block.model_dump(mode="python"))
    chars = limits.max_text_characters - sum(len(block.text) for block in blocks)
    octets = _MAX_TEXT_BYTES - sum(len(block.text.encode("utf-8")) for block in blocks)
    remaining = min(chars, octets)
    if remaining <= 0 or len(blocks) >= _frame_limit(limits):
        raise ValidationError("The frame or text cap preceded any output reservation")
    # The next actual segment has at least these fixed fields, a text byte, and an ordinal.
    lower = ParseBlock(
        block_id=f"adapter-block-{len(blocks)}",
        kind="audio_asr_transcript_segment",
        text="a",
        locator=Locator(
            kind="audio_source_sample_interval",
            coordinates={"segment_index_zero_based": len(blocks)},
        ),
        value={"language": language, "native_start_tick": 0, "native_end_tick": 0},
        source_digest=digest,
        run_id="m6-isolated-worker",
        selector_version="m6-locator.v1",
    )
    try:
        budget.reserve_block(lower.model_dump(mode="python"))
    except ParserOutputBudgetExceeded:
        return "verified"
    # Recreate the same prefix usage before evaluating a larger upper bound.
    budget = OutputBudget(limits.max_output_bytes)
    for block in blocks:
        budget.reserve_block(block.model_dump(mode="python"))
    try:
        budget.reserve_block({"upper_bound": "\x01" * remaining + "a" * 2048})
    except ParserOutputBudgetExceeded:
        return "unverified"
    raise ValidationError("Even the largest possible next segment fits the output budget")


def _check_reply(call, digest, detection, limits) -> bool:
    reply, result = call.reply, call.result
    if (
        reply is None
        or result is None
        or reply.detection != detection
        or result.detection != detection
    ):
        return False
    run, output = result.processing_run, reply.output
    if (
        (reply.adapter_name, reply.adapter_version) != _IDENTITY
        or (run.tool_name, run.tool_version) != _IDENTITY
        or output.status != run.status
        or output.completeness != result.completeness
        or run.warnings != (*detection.warnings, *output.warnings)
        or not _check_blocks(reply, result, digest)
        or not _fits(_payload(detection, _IDENTITY, output), limits.max_output_bytes)
    ):
        return False
    budget = OutputBudget(limits.max_output_bytes)
    for raw, bound in zip(output.blocks, result.blocks, strict=True):
        if _typed_values(raw) != _typed_values(bound):
            return False
        budget.reserve_block(raw.model_dump(mode="python"))
    return True


def score_whisper_evidence[Score](
    fixture: WavFixture,
    receipt: IntakeReceipt,
    call: FixtureDispatch,
    limits: ParserLimits,
    preserved: bool,
    *,
    profile: WhisperFixtureProfile,
    score_segments: Callable[[tuple[Segment, ...], SourceAudio, bool], Score],
) -> WhisperObservation[Score]:
    audio = fixture.validate()
    invalid = WhisperObservation("invalid_evidence")
    digest = ContentDigest(algorithm="sha256", value=fixture.sha256)
    if (
        not preserved
        or not _source_bound(fixture, receipt, digest, profile.provenance)
        or limits != worker_limits_for_runtime(WHISPER_RUNTIME_ID, limits)
    ):
        return invalid
    result = call.result
    if result is None:
        if isinstance(call.error, ParserCapacityError) and not (
            call.inputs or call.reply or call.worker_configurations
        ):
            return WhisperObservation("capacity")
        return invalid
    if not _result_bound(result, receipt, digest, limits):
        return invalid
    elapsed = result.elapsed_ms
    run = result.processing_run
    if len(fixture.data) > limits.max_input_bytes:
        if (
            not (
                call.inputs
                or call.reply
                or call.error
                or call.worker_configurations
                or result.blocks
                or result.completeness
            )
            and run.status == ProcessingState.FAILED
            and not result.detection.supported
            and (result.detection.family, result.detection.subtype)
            == (InputFamily.UNKNOWN, "input_over_limit")
            and result.detection.warnings == run.warnings == (_INPUT_LIMIT,)
        ):
            return WhisperObservation("input_limit", elapsed_ms=elapsed)
        return invalid

    metadata = {"filename": fixture.filename}
    dispatch = DispatchInput(fixture.sha256, _MEDIA, metadata, WHISPER_RUNTIME_ID, profile.language)
    if call.inputs != (dispatch,) or call.worker_configurations != ((limits, False),):
        return invalid
    detection = detect_input(fixture.data, declared_media_type=_MEDIA, source_metadata=metadata)
    if call.error is not None:
        if (
            call.reply
            or result.blocks
            or result.completeness
            or run.status != ProcessingState.FAILED
            or (result.detection.family, result.detection.subtype)
            != (InputFamily.UNKNOWN, "worker_failed")
            or run.warnings != _WORKER_FAILURE
        ):
            return invalid
        if call.error.deadline_phase is not None:
            return WhisperObservation(
                "timeout", elapsed_ms=elapsed, stop_reason=call.error.deadline_phase
            )
        if str(call.error) == f"isolated parser failed: {_WIRE_ERROR}":
            return WhisperObservation(
                _check_wire_failure(fixture, detection, limits), elapsed_ms=elapsed
            )
        return WhisperObservation("worker_failed", elapsed_ms=elapsed)

    cap_validation = None
    try:
        if not _check_reply(call, digest, detection, limits):
            return invalid
        output = call.reply.output
        verify_whisper_response(
            fixture.data, _MEDIA, profile.language, detection, output, *_IDENTITY, limits
        )
        if _OUTPUT_LIMIT in output.warnings:
            cap_validation = _check_output_cap(output.blocks, limits, digest, profile.language)
    except (TypeError, ValueError, ValidationError, RecursionError):
        return invalid
    if output.status == ProcessingState.UNSUPPORTED:
        return WhisperObservation("unsupported", elapsed_ms=elapsed, stop_reason=output.warnings[0])
    if audio is None:
        return invalid
    ledger = output.completeness[0]
    stop = next((warning for warning in output.warnings if warning in _STOP_REASONS), None)
    complete = stop is None and ledger.expected == ledger.completed == len(output.blocks)
    segments = tuple(
        Segment(
            block.text,
            (
                block.locator.coordinates["start_sample"],
                block.locator.coordinates["end_sample_exclusive"],
            )
            if block.locator.kind == "audio_source_sample_interval"
            else None,
        )
        for block in output.blocks
    )
    score = score_segments(segments, audio, complete)
    outcome = "complete" if complete else "partial" if segments else "decode_stopped"
    return WhisperObservation(
        outcome, score, elapsed, stop, len(segments), ledger.expected, cap_validation
    )
