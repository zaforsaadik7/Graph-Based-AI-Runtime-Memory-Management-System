"""Bounded local media inspection; ASR and visual interpretation stay separate."""

from __future__ import annotations

import base64
import math
import re
from fractions import Fraction
from io import BytesIO

from memory_service.core.contracts import Locator, ProcessingState
from memory_service.core.parsing.deterministic import _block
from memory_service.core.parsing.models import (
    AdapterOutput,
    CompletenessLedger,
    InputFamily,
    ParseContext,
    ParserLimits,
)
from memory_service.core.parsing.output_budget import ParserOutputBudgetExceeded

VIDEO_TRACK_LIMIT = 64
VIDEO_TRACK_BLOCK = "video_track_metadata"
VIDEO_TRACK_LEDGER = "video_tracks"
VIDEO_TRACK_COUNT_LIMIT = "video_track_count_limit"
VIDEO_TRACK_BYTE_LIMIT = "video_track_output_byte_limit"
VIDEO_CONTAINER_UNREADABLE = "video_container_unreadable"
VIDEO_ROSTER_UNAVAILABLE = "video_stream_roster_unavailable"
VIDEO_RESPONSE_HEADROOM = 1024
VIDEO_FRAME_SAMPLES = "video_frames_are_samples_not_complete_visual_understanding"
VIDEO_FRAME_BYTE_LIMIT = "video_sample_frame_output_limit_reached"
VIDEO_FRAME_DECODE_FAILED = "video_sample_decode_failed"
VIDEO_FRAME_IMAGE_FAILED = "video_sample_image_failed"
VIDEO_FRAME_TIMING_UNCERTAIN = "video_frame_timing_uncertain"
VIDEO_FRAME_MISSES = "some_video_frame_samples_not_decoded"
VIDEO_TRACK_TYPES = frozenset({"video", "audio", "subtitle", "data", "attachment", "other"})
_CODEC_NAME = re.compile(r"[a-zA-Z0-9_.-]{1,64}")


class MediaAdapter:
    name = "bounded-pyav-media-inspector"
    version = "1.2.0"
    requires_isolation = True
    supported_routes = frozenset(
        {
            (InputFamily.AUDIO, "wav"),
            (InputFamily.AUDIO, "mp3"),
            (InputFamily.AUDIO, "m4a"),
            (InputFamily.AUDIO, "flac"),
            (InputFamily.AUDIO, "ogg"),
            (InputFamily.VIDEO, "avi"),
            (InputFamily.VIDEO, "mp4"),
            (InputFamily.VIDEO, "webm"),
            (InputFamily.VIDEO, "mkv"),
            (InputFamily.VIDEO, "matroska"),
        }
    )

    def __init__(self, limits: ParserLimits | None = None):
        self.limits = limits or ParserLimits()

    def parse(self, data: bytes, context: ParseContext) -> AdapterOutput:
        import av

        try:
            container = av.open(BytesIO(data), mode="r")
        except av.FFmpegError:
            if context.detection.family == InputFamily.VIDEO:
                return _partial(VIDEO_CONTAINER_UNREADABLE)
            raise
        try:
            if context.detection.family == InputFamily.AUDIO:
                return self._audio(container, context)
            return self._video(container, context)
        finally:
            container.close()

    def _audio(self, container, context: ParseContext) -> AdapterOutput:
        streams = [stream for stream in container.streams if stream.type == "audio"]
        if not streams:
            return _partial("audio_stream_missing")
        stream = streams[0]
        duration = _duration_seconds(stream, container)
        if duration is None:
            return _partial("audio_duration_unavailable")
        if duration > self.limits.max_media_seconds:
            return _partial("audio_duration_limit_exceeded")
        rate = stream.rate or 0
        channels = len(stream.codec_context.layout.channels) if stream.codec_context.layout else 0
        blocks = [
            _block(
                context,
                index=0,
                kind="audio_stream_metadata",
                value={
                    "codec": stream.codec_context.name,
                    "sample_rate_hz": rate,
                    "channels": channels,
                    "duration_seconds": duration,
                    "transcription_available": False,
                },
                locator=Locator(
                    kind="audio_presentation_interval",
                    coordinates={"start_seconds": 0.0, "end_seconds": duration},
                    original_label="audio stream interval; no speech transcript produced",
                ),
                warnings=("asr_adapter_not_enabled", "audio_content_preserved_without_transcript"),
            )
        ]
        energy_ledger = self._audio_energy(container, stream, context, blocks)
        return AdapterOutput(
            blocks=tuple(blocks),
            completeness=(
                energy_ledger,
                CompletenessLedger(
                    unit_name="audio_transcript",
                    expected=1,
                    attempted=0,
                    completed=0,
                    skipped=1,
                    failed=0,
                    reasons=("asr_adapter_not_enabled",),
                    verifiable=True,
                ),
            ),
            warnings=("asr_adapter_not_enabled",),
            status=ProcessingState.PARTIAL,
        )

    def _audio_energy(self, container, stream, context, blocks):
        import numpy as np

        sample_rate = stream.rate or 0
        if sample_rate <= 0:
            return _failed_ledger("audio_rms_windows", "audio_sample_rate_unavailable")
        channels = len(stream.codec_context.layout.channels) if stream.codec_context.layout else 1
        window_ms = self.limits.audio_rms_window_ms
        target_samples = max(1, sample_rate * window_ms // 1000 * channels)
        expected = (
            math.ceil(float(stream.duration * stream.time_base) * 1000 / window_ms)
            if stream.duration is not None and stream.time_base is not None
            else None
        )
        chunks = []
        sample_count = 0
        window_index = 0
        warnings = []

        def emit_window(final: bool = False) -> None:
            nonlocal chunks, sample_count, window_index
            if not sample_count:
                return
            values = np.concatenate(chunks)
            rms = float(np.sqrt(np.mean(np.square(values))))
            start = window_index * window_ms / 1000
            end = start + sample_count / (sample_rate * channels)
            blocks.append(
                _block(
                    context,
                    index=len(blocks),
                    kind="audio_rms_window",
                    value={
                        "rms_normalized": rms,
                        "energy_activity_candidate": rms >= 0.01,
                        "is_speech": None,
                    },
                    locator=Locator(
                        kind="audio_presentation_interval",
                        coordinates={"start_seconds": start, "end_seconds": end},
                        original_label="RMS activity estimate; this does not identify speech",
                    ),
                    warnings=("rms_is_not_speech_detection",),
                )
            )
            window_index += 1
            chunks = []
            sample_count = 0

        for frame in container.decode(stream):
            if frame.pts is not None and frame.time_base is not None:
                timestamp = float(frame.pts * frame.time_base)
                if timestamp > self.limits.max_media_seconds:
                    warnings.append("audio_duration_limit_reached_during_decode")
                    break
            frame_values = frame.to_ndarray()
            if frame_values.dtype.kind not in {"i", "u", "f"}:
                warnings.append("audio_sample_type_not_supported_for_rms")
                continue
            values = frame_values.astype(np.float64, copy=False)
            if frame_values.dtype.kind in {"i", "u"}:
                bounds = np.iinfo(frame_values.dtype)
                divisor = max(abs(bounds.min), abs(bounds.max))
                if divisor:
                    values = values / divisor
            values = values.reshape(-1)
            cursor = 0
            while cursor < values.size:
                take = min(target_samples - sample_count, values.size - cursor)
                chunks.append(values[cursor : cursor + take])
                sample_count += take
                cursor += take
                if sample_count == target_samples:
                    emit_window()
        emit_window(final=True)
        return CompletenessLedger(
            unit_name="audio_rms_windows",
            expected=expected,
            attempted=window_index,
            completed=window_index,
            skipped=max(0, expected - window_index) if expected is not None else 0,
            failed=0,
            reasons=tuple(warnings),
            verifiable=expected is not None,
        )

    def _video(self, container, context: ParseContext) -> AdapterOutput:
        import av

        tracks = []
        expected = len(container.streams)
        if not expected:
            # Opening a header-only or truncated MP4 does not establish its track roster.
            return _partial(VIDEO_ROSTER_UNAVAILABLE)
        # Leave room for the independent inventory, frame, and audio ledgers on the wire.
        context.configure_output_budget(video_block_budget(self.limits.max_output_bytes))
        reason = None
        for stream in container.streams:
            if len(tracks) == VIDEO_TRACK_LIMIT:
                reason = VIDEO_TRACK_COUNT_LIMIT
                break
            try:
                tracks.append(_video_track(context, stream, len(tracks)))
            except ParserOutputBudgetExceeded:
                reason = VIDEO_TRACK_BYTE_LIMIT
                break
        ledger = CompletenessLedger(
            unit_name=VIDEO_TRACK_LEDGER,
            expected=expected,
            attempted=len(tracks) + (reason == VIDEO_TRACK_BYTE_LIMIT),
            completed=len(tracks),
            skipped=expected - len(tracks) - (reason == VIDEO_TRACK_BYTE_LIMIT),
            failed=int(reason == VIDEO_TRACK_BYTE_LIMIT),
            reasons=(reason,) if reason else (),
            verifiable=True,
        )
        audio_seen = any(block.value["media_type"] == "audio" for block in tracks)
        if reason:
            sampled = _unsampled_video("video_frame_sampling_skipped_after_track_limit")
        else:
            try:
                sampled = self._sample_video(container, context, len(tracks))
            except (av.FFmpegError, ParserOutputBudgetExceeded) as exc:
                retained = context.partial_output_blocks()[len(tracks) :]
                stop = (
                    VIDEO_FRAME_BYTE_LIMIT
                    if isinstance(exc, ParserOutputBudgetExceeded)
                    else VIDEO_FRAME_DECODE_FAILED
                )
                sampled = _unsampled_video(stop, retained)
        warnings = ((reason,) if reason else ()) + sampled.warnings
        ledgers = (ledger, *sampled.completeness)
        if audio_seen or reason:
            audio_reason = (
                "asr_adapter_not_enabled" if audio_seen else "video_audio_tracks_unobserved"
            )
            ledgers = (
                *ledgers,
                CompletenessLedger(
                    unit_name="video_audio_transcript",
                    expected=1 if audio_seen else None,
                    attempted=0,
                    completed=0,
                    skipped=int(audio_seen),
                    failed=0,
                    reasons=(audio_reason,),
                    verifiable=audio_seen,
                ),
            )
            warnings = (*warnings, "video_audio_not_transcribed" if audio_seen else audio_reason)
        return AdapterOutput(
            blocks=(*tracks, *sampled.blocks),
            completeness=ledgers,
            warnings=warnings,
            status=ProcessingState.PARTIAL,
        )

    def _sample_video(self, container, context: ParseContext, offset: int) -> AdapterOutput:
        from av import FFmpegError
        from av.stream import Disposition

        stream = next(
            (
                stream
                for stream in container.streams
                if stream.type == "video" and not stream.disposition & Disposition.attached_pic
            ),
            None,
        )
        audio_count = sum(stream.type == "audio" for stream in container.streams)
        if stream is None:
            return _unsampled_video("video_stream_missing")
        if stream.codec_context is None:
            return _unsampled_video("video_codec_unavailable")
        stream_base = stream.time_base
        start = getattr(stream, "start_time", None)
        origin = Fraction(start) * stream_base if start is not None and stream_base else None
        duration = (
            Fraction(stream.duration) * stream_base
            if stream.duration is not None and stream_base
            else Fraction(container.duration, 1_000_000)
            if container.duration is not None
            else None
        )
        if duration is None or duration <= 0:
            return _unsampled_video("video_duration_unavailable")
        if duration > self.limits.max_media_seconds:
            return _unsampled_video("video_duration_limit_exceeded")
        rate = float(stream.average_rate) if stream.average_rate else None
        interval = self.limits.media_sample_interval_seconds
        target_count = video_sample_count(duration, self.limits)
        clip_end = min(duration, target_count * interval)
        stream_identity = _video_stream_identity(context, stream)
        blocks = [
            _block(
                context,
                index=offset,
                kind="video_stream_metadata",
                value={
                    "codec": stream.codec_context.name,
                    "width": stream.codec_context.width,
                    "height": stream.codec_context.height,
                    "average_frame_rate": rate,
                    "duration_seconds": float(duration),
                    "exact_duration": str(duration),
                    "stream_start_time": str(origin) if origin is not None else None,
                    "audio_stream_count": audio_count,
                    "audio_transcription_available": False,
                },
                locator=Locator(
                    kind="video_presentation_interval",
                    coordinates={
                        **stream_identity,
                        "start_seconds": 0.0,
                        "end_seconds": float(duration),
                    },
                    original_label="container presentation-time interval",
                ),
            )
        ]
        last_slot = -1
        previous_time = None
        timing_uncertain = False
        failed = 0
        stop = None
        try:
            for frame in container.decode(stream):
                base = frame.time_base
                if (
                    frame.pts is None
                    or base is None
                    or base <= 0
                    or getattr(frame, "is_corrupt", False)
                ):
                    timing_uncertain = True
                    continue
                timestamp = Fraction(frame.pts) * base
                if previous_time is not None and timestamp <= previous_time:
                    timing_uncertain = True
                    continue
                previous_time = timestamp
                if timestamp < 0:
                    continue
                if timestamp >= clip_end:
                    break
                # A decoded frame belongs to one half-open sampling slot.
                slot = timestamp // interval
                if slot == last_slot:
                    continue
                try:
                    image = frame.to_image()
                    buffer = BytesIO()
                    image.save(buffer, format="JPEG", quality=75, optimize=True)
                    encoded = buffer.getvalue()
                except (FFmpegError, OSError, ValueError, RuntimeError):
                    stop = VIDEO_FRAME_IMAGE_FAILED
                    failed = 1
                    break
                if len(encoded) > self.limits.max_output_bytes // target_count:
                    stop = VIDEO_FRAME_BYTE_LIMIT
                    failed = 1
                    break
                try:
                    blocks.append(
                        _block(
                            context,
                            index=offset + len(blocks),
                            kind="video_sample_frame",
                            value={
                                "presentation_time_seconds": float(timestamp),
                                "pixel_width": image.width,
                                "pixel_height": image.height,
                                "encoding": "jpeg-base64",
                                "image_base64": base64.b64encode(encoded).decode("ascii"),
                            },
                            locator=Locator(
                                kind="video_frame_timestamp",
                                coordinates={
                                    **stream_identity,
                                    "target_index": slot,
                                    "target_seconds": slot * interval,
                                    "presentation_time_seconds": float(timestamp),
                                    "frame_pts": int(frame.pts),
                                    "time_base": str(Fraction(base)),
                                },
                                original_label="decoded frame at source presentation timestamp",
                            ),
                        )
                    )
                except ParserOutputBudgetExceeded:
                    stop = VIDEO_FRAME_BYTE_LIMIT
                    failed = 1
                    break
                last_slot = slot
                if slot == target_count - 1:
                    break
        except FFmpegError:
            stop = VIDEO_FRAME_DECODE_FAILED
        completed = len(blocks) - 1
        attempted = completed + failed
        warnings = [VIDEO_FRAME_SAMPLES]
        if timing_uncertain:
            warnings.append(VIDEO_FRAME_TIMING_UNCERTAIN)
        if stop:
            warnings.append(stop)
        if completed < target_count:
            warnings.append(VIDEO_FRAME_MISSES)
        frame_ledger = CompletenessLedger(
            unit_name="sampled_video_frames",
            expected=target_count,
            attempted=attempted,
            completed=completed,
            skipped=target_count - attempted,
            failed=failed,
            reasons=tuple(warnings),
            verifiable=True,
        )
        return AdapterOutput(
            blocks=tuple(blocks),
            completeness=(frame_ledger,),
            warnings=tuple(warnings),
            status=ProcessingState.PARTIAL,
        )


def _video_stream_identity(context: ParseContext, stream) -> dict:
    # FFmpeg stores the unsigned MP4 track ID in a signed C int.
    mp4_id = (stream.id & 0xFFFF_FFFF or None) if context.detection.subtype == "mp4" else None
    return {"stream_index": stream.index, "mp4_track_id": mp4_id}


def _video_track(context: ParseContext, stream, ordinal: int):
    from av.stream import Disposition

    media_type = stream.type if stream.type in VIDEO_TRACK_TYPES else "other"
    stream_identity = _video_stream_identity(context, stream)
    codec_name = getattr(stream.codec_context, "name", None)
    codec = (
        codec_name if isinstance(codec_name, str) and _CODEC_NAME.fullmatch(codec_name) else None
    )
    attached_pic = media_type == "video" and bool(stream.disposition & Disposition.attached_pic)
    availability = "decode_not_tested"
    if attached_pic or media_type not in ("video", "audio"):
        availability = "inventory_only"
    elif codec is None:
        availability = "codec_unknown"
    return _block(
        context,
        index=ordinal,
        kind=VIDEO_TRACK_BLOCK,
        value={
            "media_type": media_type,
            "mp4_track_id": stream_identity["mp4_track_id"],
            "codec": codec,
            "attached_picture": attached_pic,
            "availability": availability,
        },
        locator=Locator(kind="video_container_stream", coordinates={"stream_index": stream.index}),
    )


def video_block_budget(wire_limit: int) -> int:
    return max(1, wire_limit - VIDEO_RESPONSE_HEADROOM)


def video_sample_count(duration: Fraction, limits: ParserLimits) -> int:
    return min(
        limits.max_frames, max(1, math.ceil(duration / limits.media_sample_interval_seconds))
    )


def _unsampled_video(reason: str, blocks=()) -> AdapterOutput:
    completed = sum(block.kind == "video_sample_frame" for block in blocks)
    return AdapterOutput(
        blocks=tuple(blocks),
        completeness=(
            CompletenessLedger(
                unit_name="sampled_video_frames",
                expected=None,
                attempted=completed,
                completed=completed,
                skipped=0,
                failed=0,
                reasons=(reason,),
                verifiable=False,
            ),
        ),
        warnings=(reason,),
        status=ProcessingState.PARTIAL,
    )


def _duration_seconds(stream, container) -> float | None:
    if stream.duration is not None and stream.time_base is not None:
        return float(stream.duration * stream.time_base)
    if container.duration is not None:
        return float(container.duration / 1_000_000)
    return None


def _partial(reason: str) -> AdapterOutput:
    return AdapterOutput(
        completeness=(
            CompletenessLedger(
                unit_name="media_stream",
                expected=1,
                attempted=1,
                completed=0,
                skipped=0,
                failed=1,
                reasons=(reason,),
                verifiable=True,
            ),
        ),
        warnings=(reason,),
        status=ProcessingState.PARTIAL,
    )


def _failed_ledger(unit_name: str, reason: str) -> CompletenessLedger:
    return CompletenessLedger(
        unit_name=unit_name,
        expected=1,
        attempted=1,
        completed=0,
        skipped=0,
        failed=1,
        reasons=(reason,),
        verifiable=True,
    )
