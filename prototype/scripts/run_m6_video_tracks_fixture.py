"""Run and verify a Windows video inventory through the optional isolated media route."""

from __future__ import annotations

import re
from base64 import b64decode
from binascii import Error as Base64Error
from dataclasses import dataclass, field
from fractions import Fraction
from hashlib import sha256
from io import BytesIO
from math import isfinite
from typing import Literal

from run_m6_fallback_fixture import (
    DispatchInput,
    FixtureDispatch,
    _check_blocks,
    _check_readback,
    observe_fixture_parse,
)
from score_m6_video_tracks_fixture import (
    InventoryScore,
    ObservedTrack,
    TrackIdentity,
    TrackReference,
    score_video_inventory,
)
from validate_m6_reference_dataset import ValidationError

from memory_service.core.contracts import (
    CallerContext,
    ContentDigest,
    IntakeReceipt,
    ProcessingState,
    Provenance,
)
from memory_service.core.neo4j_storage import canonical_json, stable_application_id
from memory_service.core.parsing.detection import detect_input
from memory_service.core.parsing.isolated import ParserCapacityError
from memory_service.core.parsing.media_adapters import (
    _CODEC_NAME,
    VIDEO_CONTAINER_UNREADABLE,
    VIDEO_FRAME_BYTE_LIMIT,
    VIDEO_FRAME_DECODE_FAILED,
    VIDEO_FRAME_IMAGE_FAILED,
    VIDEO_FRAME_MISSES,
    VIDEO_FRAME_SAMPLES,
    VIDEO_FRAME_TIMING_UNCERTAIN,
    VIDEO_ROSTER_UNAVAILABLE,
    VIDEO_TRACK_BLOCK,
    VIDEO_TRACK_BYTE_LIMIT,
    VIDEO_TRACK_COUNT_LIMIT,
    VIDEO_TRACK_LEDGER,
    VIDEO_TRACK_LIMIT,
    MediaAdapter,
    video_block_budget,
    video_sample_count,
)
from memory_service.core.parsing.models import InputFamily, Locator, ParseBlock, ParserLimits
from memory_service.core.parsing.output_budget import OutputBudget, ParserOutputBudgetExceeded
from memory_service.core.parsing.service import ParserService
from memory_service.core.parsing.worker import _PROTOCOL, _encode_json_bounded, _OutputLimitExceeded
from memory_service.core.source_intake import _request_fingerprint

_MEDIA = "video/mp4"
_PROVENANCE = Provenance(kind="synthetic_video_inventory_fixture")
_IDENTITY = (MediaAdapter.name, MediaAdapter.version)
_TIME_RATIO = re.compile(r"-?[0-9]{1,24}(?:/[1-9][0-9]{0,18})?")


@dataclass(frozen=True)
class VideoFixture:
    filename: str
    data: bytes
    sha256: str
    reference: TrackReference | None
    media_type: Literal["video/mp4"] = field(default=_MEDIA, init=False)

    @property
    def size(self) -> int:
        return len(self.data)

    def validate(self) -> None:
        if (
            not isinstance(self.filename, str)
            or not self.filename.endswith(".mp4")
            or not self.filename.isprintable()
            or len(self.filename) > 256
            or any(char in self.filename for char in "/\\:")
            or not isinstance(self.data, bytes)
            or not 12 <= self.size <= 256 * 1024
            or self.data[4:8] != b"ftyp"
            or sha256(self.data).hexdigest() != self.sha256
        ):
            raise ValidationError("Video fixture requires frozen bounded MP4 bytes and filename")
        if self.reference is not None:
            self.reference.validate()
            if self.reference.sha256 != self.sha256:
                raise ValidationError("Track reference is for different original bytes")


@dataclass(frozen=True)
class FrameSample:
    target: int
    pts: int
    time_base: Fraction

    @property
    def timestamp(self) -> Fraction:
        return self.pts * self.time_base


@dataclass(frozen=True)
class FrameEvidence:
    stream: TrackIdentity
    duration: Fraction
    origin: Fraction | None
    samples: tuple[FrameSample, ...]
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class VideoObservation:
    outcome: str
    tracks: tuple[ObservedTrack, ...] = ()
    score: InventoryScore | None = None
    expected_tracks: int | None = None
    detail: str | None = None
    frames: FrameEvidence | None = None
    evidence_grade: Literal["engineering_fixture"] = field(
        default="engineering_fixture", init=False
    )
    publishable: Literal[False] = field(default=False, init=False)


@dataclass(frozen=True)
class VideoRun:
    fixture: VideoFixture
    receipt: IntakeReceipt
    attempt: int
    call: FixtureDispatch
    preserved: bool
    observation: VideoObservation


def run_video_fixture(
    fixture: VideoFixture,
    parser: ParserService,
    *,
    writer: CallerContext,
    reader: CallerContext,
    scope_id: str,
    previous: VideoRun | None = None,
) -> VideoRun:
    fixture.validate()
    adapter = parser.registry.resolve(InputFamily.VIDEO, "mp4")
    if not isinstance(adapter, MediaAdapter) or not parser.registry.requires_pyav_media:
        raise ValidationError("Video engineering runs require the reviewed opt-in media route")
    if previous and (
        previous.fixture != fixture
        or previous.receipt.scope_id != scope_id
        or not previous.preserved
    ):
        raise ValidationError("Video retry requires the original authorized fixture")
    intake = parser.source_intake
    receipt = intake.accept(
        caller=writer,
        scope_id=scope_id,
        idempotency_key=stable_application_id(
            "video-inventory-fixture", scope_id, fixture.filename
        ),
        stream=BytesIO(fixture.data),
        declared_media_type=_MEDIA,
        provenance=_PROVENANCE,
        source_metadata={"filename": fixture.filename},
    )
    if previous and previous.receipt != receipt:
        raise ValidationError("Video retry changed the source receipt")
    attempt = previous.attempt + 1 if previous else 1
    call = observe_fixture_parse(parser, reader=reader, receipt=receipt, attempt_number=attempt)
    preserved, _ = _check_readback(intake, reader, receipt, fixture)
    observation = score_video_fixture(fixture, receipt, call, parser.limits, preserved, attempt)
    return VideoRun(fixture, receipt, attempt, call, preserved, observation)


def _track(block) -> ObservedTrack:
    value = block.value
    index = block.locator.coordinates.get("stream_index")
    if (
        block.locator != Locator(kind="video_container_stream", coordinates={"stream_index": index})
        or block.text is not None
        or block.warnings
        or not isinstance(value, dict)
        or value.keys()
        != {"media_type", "mp4_track_id", "codec", "attached_picture", "availability"}
    ):
        raise ValidationError("Malformed video inventory block")
    identity = TrackIdentity(index, value["media_type"], value["mp4_track_id"])
    if not isinstance(identity.media_type, str):
        raise ValidationError("Malformed media type")
    identity.validate()
    codec, picture = value["codec"], value["attached_picture"]
    if codec is not None and (not isinstance(codec, str) or not _CODEC_NAME.fullmatch(codec)):
        raise ValidationError("Malformed video codec metadata")
    if type(picture) is not bool or (picture and identity.media_type != "video"):
        raise ValidationError("Malformed attached picture flag")
    availability = value["availability"]
    expected = "decode_not_tested"
    if picture or identity.media_type not in ("video", "audio"):
        expected = "inventory_only"
    elif codec is None:
        expected = "codec_unknown"
    if availability != expected:
        raise ValidationError("Inconsistent video track availability")
    return ObservedTrack(identity, codec, picture, availability)


def _video_track_rows(output, limits, digest):
    units = tuple(item.unit_name for item in output.completeness)
    if units not in (
        (VIDEO_TRACK_LEDGER, "sampled_video_frames"),
        (VIDEO_TRACK_LEDGER, "sampled_video_frames", "video_audio_transcript"),
    ):
        raise ValidationError("Track inventory ledger is missing")
    ledger = output.completeness[0]
    track_blocks = tuple(block for block in output.blocks if block.kind == VIDEO_TRACK_BLOCK)
    count = len(track_blocks)
    if (
        count > VIDEO_TRACK_LIMIT
        or output.blocks[:count] != track_blocks
        or ledger.expected is None
        or ledger.completed != count
        or ledger.attempted != count + ledger.failed
        or ledger.expected != ledger.attempted + ledger.skipped
        or not ledger.verifiable
    ):
        raise ValidationError("Inconsistent video inventory ledger")
    if not ledger.is_complete():
        byte_limit = ledger.reasons == (VIDEO_TRACK_BYTE_LIMIT,)
        if (
            ledger.reasons not in ((VIDEO_TRACK_BYTE_LIMIT,), (VIDEO_TRACK_COUNT_LIMIT,))
            or output.warnings[:2]
            != (*ledger.reasons, "video_frame_sampling_skipped_after_track_limit")
            or len(output.blocks) != count
            or ledger.expected <= count
            or ledger.failed != int(byte_limit)
            or (byte_limit and count == VIDEO_TRACK_LIMIT)
            or (not byte_limit and count != VIDEO_TRACK_LIMIT)
        ):
            raise ValidationError("Inconsistent stopped video inventory")
    elif ledger.reasons or set(output.warnings) & {VIDEO_TRACK_BYTE_LIMIT, VIDEO_TRACK_COUNT_LIMIT}:
        raise ValidationError("Closed inventory reported a track cap")
    budget = OutputBudget(video_block_budget(limits.max_output_bytes))
    for block in output.blocks:
        budget.reserve_block(block.model_dump(mode="python"))
    if ledger.reasons == (VIDEO_TRACK_BYTE_LIMIT,):
        upper_bound = ParseBlock(
            block_id=f"adapter-block-{count}",
            kind=VIDEO_TRACK_BLOCK,
            locator=Locator(kind="video_container_stream", coordinates={"stream_index": 2**31 - 1}),
            value={
                "media_type": "attachment",
                "mp4_track_id": 2**32 - 1,
                "codec": "x" * 64,
                "attached_picture": False,
                "availability": "decode_not_tested",
            },
            source_digest=digest,
            run_id="m6-isolated-worker",
            selector_version="m6-locator.v1",
        )
        try:
            budget.reserve_block(upper_bound.model_dump(mode="python"))
        except ParserOutputBudgetExceeded:
            pass
        else:
            raise ValidationError("Reported video track output cap is impossible")
    observed = tuple(_track(block) for block in track_blocks)
    frame_evidence = _verify_supporting_progress(output, count, ledger, observed, limits)
    return observed, ledger, frame_evidence


def _verify_supporting_progress(output, track_count, inventory, observed, limits):
    complete = inventory.is_complete()
    frame = output.completeness[1]
    supporting = output.blocks[track_count:]
    evidence = _frame_evidence(supporting, observed, frame.reasons, limits)
    after_tracks = tuple(block.kind for block in supporting)
    if (
        (
            after_tracks
            and (
                after_tracks[0] != "video_stream_metadata"
                or any(kind != "video_sample_frame" for kind in after_tracks[1:])
            )
        )
        or frame.completed != after_tracks.count("video_sample_frame")
        or not complete
        and (
            supporting
            or frame.expected is not None
            or frame.reasons != ("video_frame_sampling_skipped_after_track_limit",)
        )
    ):
        raise ValidationError("Frame progress disagrees with the track inventory")
    if frame.expected is None:
        reasons_without_targets = {
            "video_stream_missing",
            "video_codec_unavailable",
            "video_duration_unavailable",
            "video_duration_limit_exceeded",
            "video_frame_sampling_skipped_after_track_limit",
            VIDEO_FRAME_BYTE_LIMIT,
            VIDEO_FRAME_DECODE_FAILED,
        }
        if (
            frame.verifiable
            or frame.attempted != frame.completed
            or frame.skipped
            or frame.failed
            or len(frame.reasons) != 1
            or frame.reasons[0] not in reasons_without_targets
            or complete
            and frame.reasons == ("video_frame_sampling_skipped_after_track_limit",)
            or supporting
            and frame.reasons not in ((VIDEO_FRAME_BYTE_LIMIT,), (VIDEO_FRAME_DECODE_FAILED,))
        ):
            raise ValidationError("Invalid video frame progress without a target roster")
    else:
        stops = tuple(
            reason
            for reason in frame.reasons
            if reason
            in (VIDEO_FRAME_DECODE_FAILED, VIDEO_FRAME_IMAGE_FAILED, VIDEO_FRAME_BYTE_LIMIT)
        )
        failed = int(any(stop != VIDEO_FRAME_DECODE_FAILED for stop in stops))
        expected_reasons = (
            VIDEO_FRAME_SAMPLES,
            *(
                (VIDEO_FRAME_TIMING_UNCERTAIN,)
                if VIDEO_FRAME_TIMING_UNCERTAIN in frame.reasons
                else ()
            ),
            *stops,
            *((VIDEO_FRAME_MISSES,) if frame.completed < frame.expected else ()),
        )
        if (
            evidence is None
            or frame.expected != video_sample_count(evidence.duration, limits)
            or len(stops) > 1
            or stops
            and frame.completed >= frame.expected
            or not frame.verifiable
            or frame.attempted != frame.completed + failed
            or frame.skipped != frame.expected - frame.attempted
            or frame.failed != failed
            or frame.reasons != expected_reasons
        ):
            raise ValidationError("Invalid bounded video frame sample progress")
    audio_seen = any(track.identity.media_type == "audio" for track in observed)
    if len(output.completeness) != (3 if audio_seen or not complete else 2):
        raise ValidationError("Audio progress disagrees with the track inventory")
    if audio_seen or not complete:
        audio = output.completeness[2]
        if (
            audio.expected,
            audio.attempted,
            audio.completed,
            audio.skipped,
            audio.failed,
            audio.verifiable,
        ) != (1 if audio_seen else None, 0, 0, int(audio_seen), 0, audio_seen) or audio.reasons != (
            ("asr_adapter_not_enabled",) if audio_seen else ("video_audio_tracks_unobserved",)
        ):
            raise ValidationError("Unexpected video audio coverage")
    expected_warnings = (*inventory.reasons, *frame.reasons)
    if audio_seen:
        expected_warnings = (*expected_warnings, "video_audio_not_transcribed")
    elif not complete:
        expected_warnings = (*expected_warnings, "video_audio_tracks_unobserved")
    if output.warnings != expected_warnings:
        raise ValidationError("Video stage warnings do not match recorded progress")
    return evidence


def _ratio(value) -> Fraction:
    if not isinstance(value, str) or not _TIME_RATIO.fullmatch(value):
        raise ValidationError("Invalid video timing ratio")
    return Fraction(value)


def _display_time(value, exact: Fraction) -> bool:
    return type(value) in (int, float) and isfinite(value) and value == float(exact)


def _frame_evidence(blocks, observed, reasons, limits) -> FrameEvidence | None:
    if not blocks:
        return None
    metadata, *frames = blocks
    selected = next(
        (
            track.identity
            for track in observed
            if track.identity.media_type == "video" and not track.attached_picture
        ),
        None,
    )
    if (
        metadata.kind != "video_stream_metadata"
        or selected is None
        or not isinstance(metadata.value, dict)
    ):
        raise ValidationError("Missing selected source video stream")
    duration = _ratio(metadata.value.get("exact_duration"))
    origin_value = metadata.value.get("stream_start_time")
    origin = None if origin_value is None else _ratio(origin_value)
    stream = {"stream_index": selected.stream_index, "mp4_track_id": selected.mp4_track_id}
    if (
        not 0 < duration <= limits.max_media_seconds
        or not _display_time(metadata.value.get("duration_seconds"), duration)
        or metadata.locator
        != Locator(
            kind="video_presentation_interval",
            coordinates={**stream, "start_seconds": 0.0, "end_seconds": float(duration)},
            original_label="container presentation-time interval",
        )
    ):
        raise ValidationError("Selected video track or duration does not match frame evidence")
    rows = []
    interval = limits.media_sample_interval_seconds
    target_count = video_sample_count(duration, limits)
    for block in frames:
        loc = block.locator.coordinates
        target, pts = loc.get("target_index"), loc.get("frame_pts")
        base = _ratio(loc.get("time_base"))
        if (
            block.kind != "video_sample_frame"
            or block.locator.kind != "video_frame_timestamp"
            or loc.keys()
            != {
                "target_index",
                "target_seconds",
                "frame_pts",
                "time_base",
                "stream_index",
                "mp4_track_id",
                "presentation_time_seconds",
            }
            or not isinstance(block.value, dict)
            or any(
                type(loc[key]) is not type(expected) or loc[key] != expected
                for key, expected in stream.items()
            )
            or type(target) is not int
            or not 0 <= target < target_count
            or type(loc["target_seconds"]) is not int
            or loc["target_seconds"] != target * interval
            or type(pts) is not int
            or not -(2**63) <= pts < 2**63
            or base <= 0
        ):
            raise ValidationError("Invalid video sample locator")
        timestamp = pts * base
        if (
            not target * interval <= timestamp < min(duration, (target + 1) * interval)
            or rows
            and target <= rows[-1].target
            or not _display_time(loc["presentation_time_seconds"], timestamp)
            or not _display_time(block.value.get("presentation_time_seconds"), timestamp)
        ):
            raise ValidationError("Video frame timing conflicts with its target interval")
        image = block.value.get("image_base64")
        if not isinstance(image, str) or block.value.get("encoding") != "jpeg-base64":
            raise ValidationError("Missing sampled frame image")
        try:
            payload = b64decode(image, validate=True)
        except (Base64Error, ValueError) as exc:
            raise ValidationError("Malformed frame image encoding") from exc
        if not payload.startswith(b"\xff\xd8") or not payload.endswith(b"\xff\xd9"):
            raise ValidationError("Sample is missing JPEG boundary markers")
        rows.append(FrameSample(target, pts, base))
    return FrameEvidence(selected, duration, origin, tuple(rows), reasons)


def score_video_fixture(
    fixture: VideoFixture,
    receipt: IntakeReceipt,
    call: FixtureDispatch,
    limits: ParserLimits,
    preserved: bool,
    attempt: int = 1,
) -> VideoObservation:
    fixture.validate()
    invalid = VideoObservation("invalid_evidence")
    metadata = {"filename": fixture.filename}
    if (
        not preserved
        or type(attempt) is not int
        or attempt < 1
        or receipt.source_id != stable_application_id("source", receipt.intake_id)
        or receipt.processing_run_id != stable_application_id("processing-run", receipt.intake_id)
        or receipt.request_fingerprint
        != _request_fingerprint(
            scope_id=receipt.scope_id,
            digest=fixture.sha256,
            declared_media_type=_MEDIA,
            provenance=_PROVENANCE,
            source_metadata=metadata,
        )
    ):
        return invalid
    result, reply = call.result, call.reply
    if result is None:
        if isinstance(call.error, ParserCapacityError) and not (
            reply or call.inputs or call.worker_configurations
        ):
            return VideoObservation("capacity")
        return invalid
    digest = ContentDigest(algorithm="sha256", value=fixture.sha256)
    run = result.processing_run
    run_id = (
        receipt.processing_run_id
        if attempt == 1
        else stable_application_id(
            "processing-run-attempt", receipt.processing_run_id, str(attempt)
        )
    )
    if (
        (result.source_id, result.scope_id, result.source_digest)
        != (receipt.source_id, receipt.scope_id, digest)
        or run.source_id != receipt.source_id
        or run.run_id != run_id
        or run.configuration_version != limits.config_version
        or run.output_ids != tuple(block.block_id for block in result.blocks)
    ):
        return invalid
    if fixture.size > limits.max_input_bytes:
        if (
            result.detection.subtype == "input_over_limit"
            and run.status == ProcessingState.FAILED
            and not (
                reply
                or call.error
                or call.inputs
                or call.worker_configurations
                or result.blocks
                or result.completeness
            )
        ):
            return VideoObservation("input_limit")
        return invalid
    if call.inputs != (
        DispatchInput(fixture.sha256, _MEDIA, metadata),
    ) or call.worker_configurations != ((limits, True),):
        return invalid
    if call.error is not None:
        if (
            reply
            or result.blocks
            or result.completeness
            or result.detection.supported
            or result.detection.subtype != "worker_failed"
            or run.status != ProcessingState.FAILED
            or run.warnings
            != ("parser_worker_error:ParserWorkerError", "adapter_error:ParserWorkerError")
        ):
            return invalid
        if call.error.deadline_phase is not None:
            return VideoObservation("timeout", detail=call.error.deadline_phase)
        return VideoObservation("worker_failed", detail=str(call.error))
    detection = detect_input(fixture.data, declared_media_type=_MEDIA, source_metadata=metadata)
    if (
        reply is None
        or (detection.family, detection.subtype, detection.supported)
        != (InputFamily.VIDEO, "mp4", True)
        or reply.detection != detection
        or result.detection != detection
        or (reply.adapter_name, reply.adapter_version) != _IDENTITY
        or (run.tool_name, run.tool_version) != _IDENTITY
    ):
        return invalid
    output = reply.output
    if (
        output.status != run.status
        or run.status != ProcessingState.PARTIAL
        or output.completeness != result.completeness
        or run.warnings != (*detection.warnings, *output.warnings)
        or not _check_blocks(reply, result, digest)
        or any(
            canonical_json(raw.model_dump(mode="json", exclude={"run_id", "block_id"}))
            != canonical_json(bound.model_dump(mode="json", exclude={"run_id", "block_id"}))
            for raw, bound in zip(output.blocks, result.blocks, strict=True)
        )
    ):
        return invalid
    try:
        _encode_json_bounded(
            {
                "protocol": _PROTOCOL,
                "detection": detection,
                "output": output,
                "adapter_name": _IDENTITY[0],
                "adapter_version": _IDENTITY[1],
            },
            limits.max_output_bytes,
        )
        if output.warnings in ((VIDEO_CONTAINER_UNREADABLE,), (VIDEO_ROSTER_UNAVAILABLE,)):
            if (
                not output.blocks
                and len(output.completeness) == 1
                and output.completeness[0].unit_name == "media_stream"
                and (
                    output.completeness[0].expected,
                    output.completeness[0].attempted,
                    output.completeness[0].completed,
                    output.completeness[0].skipped,
                    output.completeness[0].failed,
                    output.completeness[0].verifiable,
                )
                == (1, 1, 0, 0, 1, True)
                and output.completeness[0].reasons == output.warnings
            ):
                return VideoObservation(
                    "unreadable"
                    if output.warnings == (VIDEO_CONTAINER_UNREADABLE,)
                    else "roster_unavailable"
                )
            return invalid
        tracks, ledger, frame_evidence = _video_track_rows(output, limits, digest)
    except (ValidationError, ValueError, TypeError, OverflowError, _OutputLimitExceeded):
        return invalid
    complete = ledger.is_complete()
    score = (
        score_video_inventory(fixture.reference, tracks, complete=complete)
        if fixture.reference is not None
        else None
    )
    return VideoObservation(
        "complete" if complete else "partial",
        tracks,
        score,
        ledger.expected,
        ledger.reasons[0] if ledger.reasons else None,
        frame_evidence,
    )
