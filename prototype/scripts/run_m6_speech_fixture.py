"""Score RMS and Silero evidence against frozen, source-clock speech labels."""

from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
from io import BytesIO
from math import sqrt
from typing import Literal

from run_m6_fallback_fixture import (
    DispatchInput,
    FixtureDispatch,
    _check_blocks,
    observe_fixture_parse,
)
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
from memory_service.core.parsing.isolated import worker_limits_for_runtime
from memory_service.core.parsing.media_adapters import MediaAdapter
from memory_service.core.parsing.models import (
    AdapterOutput,
    CompletenessLedger,
    InputFamily,
    ParseBlock,
    ParserLimits,
)
from memory_service.core.parsing.output_budget import OutputBudget, ParserOutputBudgetExceeded
from memory_service.core.parsing.pcm_wav import (
    PCM_RATE,
    SourceAudio,
    WavRejection,
    inspect_pcm_wav,
    read_waveform,
)
from memory_service.core.parsing.service import ParserService
from memory_service.core.parsing.silero_adapter import (
    FRAME_SIZE,
    SILERO_MAX_BYTES,
    SILERO_MAX_SECONDS,
    SILERO_NAME,
    SILERO_VERSION,
    _frame_coordinates,
    _summary,
    inspect_wav,
    verify_silero_response,
)
from memory_service.core.parsing.windows_launcher import SILERO_RUNTIME_ID
from memory_service.core.parsing.worker import _PROTOCOL, _encode_json_bounded, _OutputLimitExceeded
from memory_service.core.source_intake import (
    IntakeDeniedError,
    IntakeIntegrityError,
    _request_fingerprint,
)
from memory_service.core.source_store import SourceIntegrityError

_MEDIA = "audio/wav"
_CAP = "adapter_output_byte_limit_reached"
_ASR = "asr_adapter_not_enabled"
_WIRE = "normalized_output_exceeded_limit"
_BASELINE = (MediaAdapter.name, MediaAdapter.version)
_SILERO = (SILERO_NAME, SILERO_VERSION)
_PROVENANCE = Provenance(kind="synthetic_speech_fixture")
_WORKER_FAILURE = ("parser_worker_error:ParserWorkerError", "adapter_error:ParserWorkerError")
Profile = Literal["rms", "silero"]
Label = Literal["speech", "non_speech", "uncertain"]


@dataclass(frozen=True)
class SpeechInterval:
    start: int
    end: int
    label: Label


@dataclass(frozen=True)
class ActivityWindow:
    start: int
    end: int
    active: bool


@dataclass(frozen=True)
class SpeechFixture:
    filename: str
    data: bytes
    sha256: str
    rate: int
    samples: int
    reference: tuple[SpeechInterval, ...]

    def validate(self) -> SourceAudio:
        if (
            not isinstance(self.filename, str)
            or not self.filename.endswith(".wav")
            or not self.filename.isprintable()
            or len(self.filename) > 256
            or any(c in self.filename for c in "/\\:")
            or not isinstance(self.data, bytes)
            or len(self.data) > SILERO_MAX_BYTES
            or sha256(self.data).hexdigest() != self.sha256
            or type(self.rate) is not int
            or type(self.samples) is not int
        ):
            raise ValidationError("Speech fixture requires frozen bounded WAV bytes and filename")
        try:
            audio = inspect_pcm_wav(
                self.data, _MEDIA, max_bytes=SILERO_MAX_BYTES, max_seconds=SILERO_MAX_SECONDS
            )
        except WavRejection as exc:
            raise ValidationError("Speech fixture WAV is outside the admitted PCM profile") from exc
        if (audio.rate, audio.samples) != (self.rate, self.samples):
            raise ValidationError("Speech reference clock differs from the frozen WAV")
        if _reference_extent(self.reference) != audio.samples:
            raise ValidationError(
                "Reference must cover the original samples, with explicit uncertainty"
            )
        return audio


@dataclass(frozen=True)
class ActivityScore:
    speech: int
    non_speech: int
    uncertain: int
    missed_speech: int
    false_alarm: int
    uncovered_assessed: int
    speech_boundary_absolute_error: tuple[int, ...] | None

    @property
    def miss_rate(self) -> float | None:
        return (
            self.missed_speech / self.speech
            if self.speech and not self.uncovered_assessed
            else None
        )

    @property
    def false_alarm_rate(self) -> float | None:
        return (
            self.false_alarm / self.non_speech
            if self.non_speech and not self.uncovered_assessed
            else None
        )

    @property
    def speech_prevalence(self) -> float | None:
        assessed = self.speech + self.non_speech
        return self.speech / assessed if assessed else None


def _reference_extent(reference: tuple[SpeechInterval, ...]) -> int:
    cursor = 0
    for interval in reference:
        if (
            type(interval.start) is not int
            or type(interval.end) is not int
            or not cursor == interval.start < interval.end
            or interval.label not in ("speech", "non_speech", "uncertain")
        ):
            raise ValidationError("Reference intervals must form an ordered source partition")
        cursor = interval.end
    if not cursor:
        raise ValidationError("A speech reference must cover at least one source sample")
    return cursor


def score_activity(
    reference: tuple[SpeechInterval, ...], windows: tuple[ActivityWindow, ...]
) -> ActivityScore:
    """Intersect half-open decisions and labels on the integer original sample clock."""
    end_sample = _reference_extent(reference)
    speech = non_speech = uncertain = missed = false_alarm = uncovered = 0
    previous = 0
    for window in windows:
        if (
            type(window.start) is not int
            or type(window.end) is not int
            or not previous <= window.start < window.end <= end_sample
            or type(window.active) is not bool
        ):
            raise ValidationError("Activity windows must be bounded ordered intervals")
        previous = window.end
    offset = 0
    for interval in reference:
        size = interval.end - interval.start
        if interval.label == "uncertain":
            uncertain += size
            continue
        while offset < len(windows) and windows[offset].end <= interval.start:
            offset += 1
        covered = active = 0
        for index in range(offset, len(windows)):
            window = windows[index]
            if window.start >= interval.end:
                break
            overlap = min(window.end, interval.end) - max(window.start, interval.start)
            covered += overlap
            active += overlap if window.active else 0
        uncovered += size - covered
        if interval.label == "speech":
            speech += size
            missed += covered - active
        else:
            non_speech += size
            false_alarm += active
    boundaries = None
    if not uncovered and not uncertain:
        actual = _speech_spans(windows, lambda window: window.active)
        expected = _speech_spans(reference, lambda interval: interval.label == "speech")
        boundaries = _paired_boundary_errors(actual, expected)
    return ActivityScore(speech, non_speech, uncertain, missed, false_alarm, uncovered, boundaries)


def _speech_spans(items, positive) -> list[tuple[int, int]]:
    spans = []
    for item in items:
        if positive(item):
            start = spans.pop()[0] if spans and spans[-1][1] == item.start else item.start
            spans.append((start, item.end))
    return spans


def _paired_boundary_errors(actual, expected) -> tuple[int, ...] | None:
    if not actual or len(actual) != len(expected):
        return None
    errors = []
    for index, ((left, right), (start, end)) in enumerate(zip(actual, expected, strict=True)):
        if max(left, start) >= min(right, end) or (
            index and (left < expected[index - 1][1] or start < actual[index - 1][1])
        ):
            return None
        errors.extend((abs(left - start), abs(right - end)))
    return tuple(errors)


@dataclass(frozen=True)
class SpeechAttempt:
    profile: Profile
    call: FixtureDispatch
    limits: ParserLimits
    ordinal: int = 1


@dataclass(frozen=True)
class SpeechEvidence:
    outcome: str
    windows: tuple[ActivityWindow, ...] = ()
    elapsed_ms: int | None = None

    @property
    def covered_samples(self) -> int:
        return sum(item.end - item.start for item in self.windows)


@dataclass(frozen=True)
class SpeechComparison:
    baseline: SpeechEvidence
    silero: SpeechEvidence
    production_rms: ActivityScore | None = None
    matched_rms: ActivityScore | None = None
    silero_score: ActivityScore | None = None
    comparison_unavailable_reason: Literal["inconsistent_limits"] | None = None
    evidence_grade: Literal["engineering_fixture"] = field(
        default="engineering_fixture", init=False
    )
    publishable: Literal[False] = field(default=False, init=False)


@dataclass(frozen=True)
class SpeechRun:
    receipt: IntakeReceipt
    baseline: SpeechAttempt
    silero: SpeechAttempt
    preserved: bool
    comparison: SpeechComparison


def _make_attempt(
    parser, receipt: IntakeReceipt, reader: CallerContext, profile: Profile, ordinal: int
) -> SpeechAttempt:
    evaluate = None
    if profile == "silero":

        def evaluate():
            return parser.evaluate_silero_source(
                caller=reader, receipt=receipt, scope_id=receipt.scope_id
            )

    call = observe_fixture_parse(
        parser, reader=reader, receipt=receipt, attempt_number=ordinal, evaluate=evaluate
    )
    return SpeechAttempt(profile, call, parser.limits, ordinal)


def _preserved(fixture, receipt, parser, reader) -> bool:
    try:
        read = parser.source_intake.read_source(
            caller=reader, source_id=receipt.source_id, scope_id=receipt.scope_id
        )
        with read.stream as stream:
            return (
                (read.item.source_id, read.item.scope_id) == (receipt.source_id, receipt.scope_id)
                and read.item.source_metadata == {"filename": fixture.filename}
                and read.item.provenance == _PROVENANCE
                and read.item.declared_media_type == _MEDIA
                and read.item.content_digest
                == ContentDigest(algorithm="sha256", value=fixture.sha256)
                and stream.read(len(fixture.data) + 1) == fixture.data
            )
    except IntakeDeniedError:
        raise
    except (LookupError, IntakeIntegrityError, SourceIntegrityError, OSError):
        return False


def run_speech_fixture(
    fixture: SpeechFixture,
    parser: ParserService,
    *,
    writer: CallerContext,
    reader: CallerContext,
    scope_id: str,
    previous: SpeechRun | None = None,
    retry: Profile | None = None,
) -> SpeechRun:
    fixture.validate()
    common_limits = worker_limits_for_runtime(SILERO_RUNTIME_ID, parser.limits)
    if common_limits != parser.limits:
        parser = ParserService(parser.source_intake, parser.registry, limits=common_limits)
    if (previous is None) != (retry is None) or retry not in {None, "rms", "silero"}:
        raise ValidationError("A speech retry requires the original run and one profile")
    if previous and (previous.receipt.scope_id != scope_id or not previous.preserved):
        raise ValidationError("Speech retry requires the authorized verified original")
    receipt = parser.source_intake.accept(
        caller=writer,
        scope_id=scope_id,
        idempotency_key=stable_application_id("speech-fixture", scope_id, fixture.filename),
        stream=BytesIO(fixture.data),
        declared_media_type=_MEDIA,
        provenance=_PROVENANCE,
        source_metadata={"filename": fixture.filename},
    )
    if previous is not None and receipt != previous.receipt:
        raise ValidationError("Speech retry changed the original durable receipt")
    baseline = (
        previous.baseline
        if previous and retry != "rms"
        else _make_attempt(
            parser, receipt, reader, "rms", 1 if previous is None else previous.baseline.ordinal + 1
        )
    )
    silero = (
        previous.silero
        if previous and retry != "silero"
        else _make_attempt(
            parser,
            receipt,
            reader,
            "silero",
            1 if previous is None else previous.silero.ordinal + 1,
        )
    )
    if previous:
        old = previous.baseline if retry == "rms" else previous.silero
        new = baseline if retry == "rms" else silero
        if (
            old.call.result is not None
            and new.call.result is not None
            and (old.call.result.processing_run.run_id == new.call.result.processing_run.run_id)
        ):
            raise ValidationError("Speech retry must produce a fresh parser run")
    preserved = _preserved(fixture, receipt, parser, reader)
    comparison = score_speech_fixture(fixture, receipt, baseline, silero, preserved)
    return SpeechRun(receipt, baseline, silero, preserved, comparison)


def _canonical(model) -> str:
    return canonical_json(model.model_dump(mode="json"))


def _audio_block(digest, index, kind, value, locator, warnings=()) -> ParseBlock:
    return ParseBlock(
        block_id=f"adapter-block-{index}",
        kind=kind,
        value=value,
        locator=locator,
        warnings=warnings,
        source_digest=digest,
        run_id="m6-isolated-worker",
        selector_version="m6-locator.v1",
    )


def _rms(frames, width: int):
    for start in range(0, len(frames), width):
        frame = frames[start : start + width]
        yield start, frame


def _production_rms_output(
    waveform, audio: SourceAudio, digest: ContentDigest, limits: ParserLimits
):
    """Build the reference geometry and energy from the native Int16/32768 samples."""
    import numpy as np

    duration = audio.samples / audio.rate
    tracks = [
        _audio_block(
            digest,
            0,
            "audio_stream_metadata",
            {
                "codec": "pcm_s16le",
                "sample_rate_hz": audio.rate,
                "channels": 1,
                "duration_seconds": duration,
                "transcription_available": False,
            },
            Locator(
                kind="audio_presentation_interval",
                coordinates={"start_seconds": 0.0, "end_seconds": duration},
                original_label="audio stream interval; no speech transcript produced",
            ),
            (_ASR, "audio_content_preserved_without_transcript"),
        )
    ]
    windows = []
    width = audio.rate // 2
    for index, (start, frame) in enumerate(_rms(waveform.astype(np.float64), width)):
        score = float(np.sqrt(np.mean(np.square(frame))))
        active = score >= 0.01
        start_seconds = index * 500 / 1000
        tracks.append(
            _audio_block(
                digest,
                index + 1,
                "audio_rms_window",
                {
                    "rms_normalized": score,
                    "energy_activity_candidate": active,
                    "is_speech": None,
                },
                Locator(
                    kind="audio_presentation_interval",
                    coordinates={
                        "start_seconds": start_seconds,
                        "end_seconds": start_seconds + len(frame) / audio.rate,
                    },
                    original_label="RMS activity estimate; this does not identify speech",
                ),
                ("rms_is_not_speech_detection",),
            )
        )
        windows.append(ActivityWindow(start, start + len(frame), active))
    budget = OutputBudget(limits.max_output_bytes)
    for count, block in enumerate(tracks):
        try:
            budget.reserve_block(block.model_dump(mode="python"))
        except ParserOutputBudgetExceeded:
            return (
                _cap_output(tuple(tracks[:count])),
                tuple(windows[: max(count - 1, 0)]),
                "output_limit",
            )
    count = len(windows)
    ledgers = (
        CompletenessLedger(
            unit_name="audio_rms_windows",
            expected=count,
            attempted=count,
            completed=count,
            failed=0,
            skipped=0,
            verifiable=True,
        ),
        CompletenessLedger(
            unit_name="audio_transcript",
            expected=1,
            attempted=0,
            completed=0,
            skipped=1,
            failed=0,
            reasons=(_ASR,),
            verifiable=True,
        ),
    )
    return (
        AdapterOutput(
            blocks=tuple(tracks),
            completeness=ledgers,
            warnings=(_ASR,),
            status=ProcessingState.PARTIAL,
        ),
        tuple(windows),
        "full",
    )


def _cap_output(blocks: tuple[ParseBlock, ...]) -> AdapterOutput:
    return AdapterOutput(
        blocks=blocks,
        status=ProcessingState.PARTIAL,
        warnings=(_CAP,),
        completeness=(
            CompletenessLedger(
                unit_name="adapter_output_blocks",
                expected=None,
                attempted=len(blocks) + 1,
                completed=len(blocks),
                skipped=1,
                failed=0,
                reasons=(_CAP,),
                verifiable=False,
            ),
        ),
    )


def _wire_fits(detection, identity, output, limit: int) -> bool:
    try:
        _encode_json_bounded(
            {
                "protocol": _PROTOCOL,
                "detection": detection,
                "adapter_name": identity[0],
                "adapter_version": identity[1],
                "output": output,
            },
            limit,
        )
    except _OutputLimitExceeded:
        return False
    return True


def _process_binding(receipt, attempt, digest) -> bool:
    result = attempt.call.result
    if result is None or type(attempt.ordinal) is not int or attempt.ordinal < 1:
        return False
    run = result.processing_run
    if attempt.profile == "rms":
        expected = (
            receipt.processing_run_id
            if attempt.ordinal == 1
            else stable_application_id(
                "processing-run-attempt", receipt.processing_run_id, str(attempt.ordinal)
            )
        )
        valid_id = run.run_id == expected
    else:
        valid_id = (
            run.run_id.startswith("parser-evaluation-run_")
            and run.run_id != receipt.processing_run_id
        )
    return (
        valid_id
        and (result.source_id, result.scope_id, result.source_digest)
        == (receipt.source_id, receipt.scope_id, digest)
        and run.source_id == receipt.source_id
        and run.configuration_version == attempt.limits.config_version
        and run.output_ids == tuple(block.block_id for block in result.blocks)
    )


def _silero_windows(fixture, audio, attempt, digest) -> tuple[tuple[ActivityWindow, ...], str]:
    reply = attempt.call.reply
    limits = attempt.limits
    try:
        verify_silero_response(
            fixture.data,
            _MEDIA,
            reply.detection,
            reply.output,
            reply.adapter_name,
            reply.adapter_version,
            limits,
        )
    except (TypeError, ValueError):
        return (), "invalid_evidence"
    output = reply.output
    try:
        inspect_wav(fixture.data, _MEDIA, limits)
    except WavRejection:
        return (), "unsupported"
    expected = (audio.model_samples + FRAME_SIZE - 1) // FRAME_SIZE
    budget = OutputBudget(limits.max_output_bytes)
    try:
        for block in output.blocks:
            budget.reserve_block(block.model_dump(mode="python"))
    except ParserOutputBudgetExceeded:
        return (), "invalid_evidence"
    if _CAP in output.warnings:
        # A finite [0, 1] float fits well within 32 characters in the worker encoder.
        # If even this larger next block fits, the reported stop is impossible.
        next_block = _audio_block(
            digest,
            len(output.blocks),
            "audio_vad_frame_probability",
            {"speech_probability": "0" * 32, "speech_candidate": False},
            Locator(
                kind="audio_source_sample_interval",
                coordinates=_frame_coordinates(audio, len(output.blocks)),
            ),
        )
        try:
            budget.reserve_block(next_block.model_dump(mode="python"))
        except ParserOutputBudgetExceeded:
            pass
        else:
            return (), "invalid_evidence"
    windows = tuple(
        ActivityWindow(
            block.locator.coordinates["start_sample"],
            block.locator.coordinates["end_sample_exclusive"],
            block.value["speech_candidate"],
        )
        for block in output.blocks
    )
    outcome = (
        "full"
        if len(windows) == expected
        else "output_limit"
        if _CAP in output.warnings
        else "inference_failed"
    )
    return windows, outcome


def _verify_attempt(fixture, receipt, attempt, audio, waveform, digest) -> SpeechEvidence:
    call, limits = attempt.call, attempt.limits
    if limits != worker_limits_for_runtime(SILERO_RUNTIME_ID, limits) or not _process_binding(
        receipt, attempt, digest
    ):
        return SpeechEvidence("invalid_evidence")
    result = call.result
    run = result.processing_run
    elapsed = result.elapsed_ms
    runtime_id = SILERO_RUNTIME_ID if attempt.profile == "silero" else None
    expected_dispatch = (
        DispatchInput(fixture.sha256, _MEDIA, {"filename": fixture.filename}, runtime_id),
    )
    input_cap = (
        min(limits.max_input_bytes, SILERO_MAX_BYTES) if runtime_id else limits.max_input_bytes
    )
    if len(fixture.data) > input_cap:
        valid = (
            not call.inputs
            and not call.worker_configurations
            and call.error is None
            and call.reply is None
            and not result.blocks
            and not result.completeness
            and run.status == ProcessingState.FAILED
            and result.detection.subtype == "input_over_limit"
            and run.warnings == ("source exceeds the configured M6 input-byte limit",)
        )
        return SpeechEvidence("input_limit" if valid else "invalid_evidence", elapsed_ms=elapsed)
    if call.inputs != expected_dispatch or call.worker_configurations != (
        (limits, runtime_id is None),
    ):
        return SpeechEvidence("invalid_evidence", elapsed_ms=elapsed)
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
            return SpeechEvidence("invalid_evidence", elapsed_ms=elapsed)
        if call.error.deadline_phase == "exchange":
            return SpeechEvidence("timeout", elapsed_ms=elapsed)
        if str(call.error) == f"isolated parser failed: {_WIRE}":
            outcome = _verified_wire_limit(fixture, audio, waveform, digest, attempt)
            return SpeechEvidence(outcome, elapsed_ms=elapsed)
        return SpeechEvidence("worker_failed", elapsed_ms=elapsed)
    reply = call.reply
    identity = _SILERO if runtime_id else _BASELINE
    expected_detection = detect_input(
        fixture.data, declared_media_type=_MEDIA, source_metadata={"filename": fixture.filename}
    )
    if (
        reply is None
        or (reply.adapter_name, reply.adapter_version) != identity
        or (run.tool_name, run.tool_version) != identity
        or result.detection != reply.detection
        or reply.detection != expected_detection
        or not reply.detection.supported
        or (reply.detection.family, reply.detection.subtype) != (InputFamily.AUDIO, "wav")
        or result.completeness != reply.output.completeness
        or run.status != reply.output.status
        or run.warnings != (*reply.detection.warnings, *reply.output.warnings)
        or not _wire_fits(reply.detection, identity, reply.output, limits.max_output_bytes)
        or not _check_blocks(reply, result, digest)
    ):
        return SpeechEvidence("invalid_evidence", elapsed_ms=elapsed)
    try:
        if any(
            canonical_json(raw.model_dump(mode="json", exclude={"block_id", "run_id"}))
            != canonical_json(bound.model_dump(mode="json", exclude={"block_id", "run_id"}))
            for raw, bound in zip(reply.output.blocks, result.blocks, strict=True)
        ):
            return SpeechEvidence("invalid_evidence", elapsed_ms=elapsed)
        if runtime_id:
            windows, outcome = _silero_windows(fixture, audio, attempt, digest)
        elif (
            audio.rate == PCM_RATE
            and audio.samples <= limits.max_media_seconds * audio.rate
            and limits.audio_rms_window_ms == 500
        ):
            expected, windows, outcome = _production_rms_output(waveform, audio, digest, limits)
            if _canonical(reply.output) != _canonical(expected):
                return SpeechEvidence("invalid_evidence", elapsed_ms=elapsed)
        else:
            return SpeechEvidence("outside_scored_profile", elapsed_ms=elapsed)
    except (ValueError, TypeError, RecursionError):
        return SpeechEvidence("invalid_evidence", elapsed_ms=elapsed)
    return SpeechEvidence(outcome, windows, elapsed)


def _verified_wire_limit(fixture, audio, waveform, digest, attempt) -> str:
    limits = attempt.limits
    try:
        _encode_json_bounded({"protocol": _PROTOCOL, "error": _WIRE}, limits.max_output_bytes)
    except _OutputLimitExceeded:
        return "invalid_evidence"
    detection = detect_input(
        fixture.data, declared_media_type=_MEDIA, source_metadata={"filename": fixture.filename}
    )
    if attempt.profile == "rms":
        if (
            waveform is None
            or limits.audio_rms_window_ms != 500
            or audio.samples > limits.max_media_seconds * audio.rate
        ):
            return "unverified_wire_limit"
        expected = (_production_rms_output(waveform, audio, digest, limits)[0],)
        identity = _BASELINE
    else:
        try:
            inspect_wav(fixture.data, _MEDIA, limits)
        except WavRejection:
            return "unverified_wire_limit"
        count = (audio.model_samples + FRAME_SIZE - 1) // FRAME_SIZE
        expected = tuple(
            _summary((), count, False, stop)
            for stop in (_CAP, "vad_inference_failed", "vad_wave_decode_mismatch")
        )
        identity = _SILERO
    if not any(
        _wire_fits(detection, identity, output, limits.max_output_bytes) for output in expected
    ):
        return "wire_limit"
    return "invalid_evidence" if attempt.profile == "rms" else "unverified_wire_limit"


def score_speech_fixture(
    fixture: SpeechFixture,
    receipt: IntakeReceipt,
    baseline: SpeechAttempt,
    silero: SpeechAttempt,
    preserved: bool,
) -> SpeechComparison:
    audio = fixture.validate()
    digest = ContentDigest(algorithm="sha256", value=fixture.sha256)
    fingerprint = _request_fingerprint(
        scope_id=receipt.scope_id,
        digest=fixture.sha256,
        declared_media_type=_MEDIA,
        provenance=_PROVENANCE,
        source_metadata={"filename": fixture.filename},
    )
    if (
        not preserved
        or receipt.request_fingerprint != fingerprint
        or baseline.profile != "rms"
        or silero.profile != "silero"
        or receipt.source_id != stable_application_id("source", receipt.intake_id)
        or receipt.processing_run_id != stable_application_id("processing-run", receipt.intake_id)
    ):
        return SpeechComparison(
            SpeechEvidence("invalid_evidence"), SpeechEvidence("invalid_evidence")
        )
    if audio.rate != PCM_RATE:
        # The worker verifies converted geometry. Matched resampled RMS is a later profile.
        result = _verify_attempt(fixture, receipt, silero, audio, None, digest)
        return SpeechComparison(SpeechEvidence("outside_scored_profile"), result)
    waveform = read_waveform(fixture.data, audio)
    baseline_evidence = _verify_attempt(fixture, receipt, baseline, audio, waveform, digest)
    silero_evidence = _verify_attempt(fixture, receipt, silero, audio, waveform, digest)
    if baseline_evidence.outcome != "full" or silero_evidence.outcome != "full":
        return SpeechComparison(baseline_evidence, silero_evidence)
    if baseline.limits != silero.limits:
        return SpeechComparison(
            baseline_evidence, silero_evidence, comparison_unavailable_reason="inconsistent_limits"
        )
    matched = tuple(
        ActivityWindow(
            start,
            start + len(frame),
            sqrt(sum(float(sample) ** 2 for sample in frame) / FRAME_SIZE) >= 0.01,
        )
        for start, frame in _rms(waveform, FRAME_SIZE)
    )
    return SpeechComparison(
        baseline_evidence,
        silero_evidence,
        score_activity(fixture.reference, baseline_evidence.windows),
        score_activity(fixture.reference, matched),
        score_activity(fixture.reference, silero_evidence.windows),
    )
