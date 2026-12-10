import math
import struct
import wave
from fractions import Fraction
from hashlib import sha256
from io import BytesIO
from types import SimpleNamespace

import pytest

from memory_service.core.contracts import ContentDigest, ProcessingState, Provenance, SourceItem
from memory_service.core.parsing.detection import detect_input
from memory_service.core.parsing.media_adapters import (
    VIDEO_FRAME_TIMING_UNCERTAIN,
    VIDEO_TRACK_BLOCK,
    VIDEO_TRACK_COUNT_LIMIT,
    VIDEO_TRACK_LEDGER,
    VIDEO_TRACK_LIMIT,
    MediaAdapter,
)
from memory_service.core.parsing.models import InputFamily, ParseContext, ParserLimits


def _context(data: bytes, filename: str, family: InputFamily, subtype: str) -> ParseContext:
    source = SourceItem(
        source_id="source:media-fixture",
        scope_id="scope:fixture",
        payload_ref="filecas://fixture",
        declared_media_type="application/octet-stream",
        recorded_at="2026-12-03T00:00:00Z",
        provenance=Provenance(kind="fixture"),
        content_digest=ContentDigest(algorithm="sha256", value=sha256(data).hexdigest()),
        source_metadata={"filename": filename},
    )
    detection = detect_input(
        data,
        declared_media_type=source.declared_media_type,
        source_metadata=source.source_metadata,
    ).model_copy(update={"family": family, "subtype": subtype, "supported": True})
    return ParseContext(
        source_id=source.source_id,
        scope_id=source.scope_id,
        digest=source.content_digest,
        run_id="run:fixture",
        parser_version="test-media.v1",
        source=source,
        detection=detection,
    )


def _wav(duration: float = 1.0, sample_rate: int = 8000) -> bytes:
    buffer = BytesIO()
    frame_count = int(duration * sample_rate)
    with wave.open(buffer, "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(sample_rate)
        stream.writeframes(b"\x00\x00" * frame_count)
    return buffer.getvalue()


def _tone_wav(duration: float = 1.0, sample_rate: int = 8000) -> bytes:
    buffer = BytesIO()
    frames = [
        int(12_000 * math.sin(2 * math.pi * 440 * index / sample_rate))
        for index in range(int(duration * sample_rate))
    ]
    with wave.open(buffer, "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(sample_rate)
        stream.writeframes(struct.pack(f"<{len(frames)}h", *frames))
    return buffer.getvalue()


def test_wav_metadata_is_not_misreported_as_a_transcription():
    pytest.importorskip("av")
    data = _wav()

    output = MediaAdapter().parse(data, _context(data, "quiet.wav", InputFamily.AUDIO, "wav"))

    assert output.status == ProcessingState.PARTIAL
    assert output.blocks[0].value["duration_seconds"] == pytest.approx(1.0, abs=0.01)
    assert output.blocks[0].value["sample_rate_hz"] == 8000
    assert output.blocks[0].value["transcription_available"] is False
    assert "asr_adapter_not_enabled" in output.warnings
    windows = [block for block in output.blocks if block.kind == "audio_rms_window"]
    assert len(windows) == 2
    assert windows[0].value["rms_normalized"] == 0
    assert windows[0].value["energy_activity_candidate"] is False
    assert windows[0].value["is_speech"] is None


def test_rms_activity_candidate_does_not_claim_tone_is_speech():
    pytest.importorskip("av")
    data = _tone_wav()

    output = MediaAdapter().parse(data, _context(data, "tone.wav", InputFamily.AUDIO, "wav"))

    windows = [block for block in output.blocks if block.kind == "audio_rms_window"]
    assert windows[0].value["rms_normalized"] > 0.01
    assert windows[0].value["energy_activity_candidate"] is True
    assert windows[0].value["is_speech"] is None


def test_audio_duration_limit_fails_closed():
    pytest.importorskip("av")
    data = _wav(duration=2)

    output = MediaAdapter(ParserLimits(max_media_seconds=1)).parse(
        data, _context(data, "long.wav", InputFamily.AUDIO, "wav")
    )

    assert output.status == ProcessingState.PARTIAL
    assert output.blocks == ()
    assert "audio_duration_limit_exceeded" in output.warnings


def _mp4() -> bytes:
    av = pytest.importorskip("av")
    buffer = BytesIO()
    container = av.open(buffer, mode="w", format="mp4")
    stream = container.add_stream("mpeg4", rate=2)
    stream.width = 64
    stream.height = 48
    stream.pix_fmt = "yuv420p"
    from PIL import Image

    for color in ("red", "green", "blue"):
        frame = av.VideoFrame.from_image(Image.new("RGB", (64, 48), color))
        for packet in stream.encode(frame):
            container.mux(packet)
    for packet in stream.encode():
        container.mux(packet)
    container.close()
    return buffer.getvalue()


def test_mp4_frames_retain_presentation_timestamps_and_are_sampled():
    pytest.importorskip("PIL.Image")
    data = _mp4()

    output = MediaAdapter(ParserLimits(media_sample_interval_seconds=1, max_frames=3)).parse(
        data, _context(data, "short.mp4", InputFamily.VIDEO, "mp4")
    )

    assert output.status == ProcessingState.PARTIAL
    frames = [block for block in output.blocks if block.kind == "video_sample_frame"]
    assert len(frames) == 2
    assert [frame.locator.coordinates["presentation_time_seconds"] for frame in frames] == [
        0.0,
        1.0,
    ]
    assert frames[0].value["encoding"] == "jpeg-base64"
    assert frames[0].value["image_base64"]


def test_track_cap_inventory_only_and_frame_decode_error():
    av = pytest.importorskip("av")
    data = _mp4()
    context = _context(data, "short.mp4", InputFamily.VIDEO, "mp4")
    stream = SimpleNamespace(
        index=0,
        id=71,
        type="video",
        codec_context=SimpleNamespace(name="h264", width=10, height=10),
        disposition=av.stream.Disposition(0),
        duration=1,
        time_base=Fraction(1, 1),
        average_rate=1,
    )
    caption = replace_stream(stream, index=1, id=9, type="subtitle", codec_context=None)
    unknown = replace_stream(stream, index=2, id=46, type="audio", codec_context=None)
    cover = replace_stream(stream, index=3, id=85, disposition=av.stream.Disposition.attached_pic)
    adapter = MediaAdapter()

    def fail(_stream):
        raise av.InvalidDataError(0, "controlled decode failure")

    outcome = adapter._video(
        SimpleNamespace(streams=(stream, caption, unknown, cover), decode=fail), context
    )
    assert [block.value["availability"] for block in outcome.blocks[:4]] == [
        "decode_not_tested",
        "inventory_only",
        "codec_unknown",
        "inventory_only",
    ]
    assert (
        outcome.completeness[0].is_complete()
        and outcome.completeness[0].unit_name == VIDEO_TRACK_LEDGER
    )
    assert outcome.completeness[1].reasons == (
        "video_frames_are_samples_not_complete_visual_understanding",
        "video_sample_decode_failed",
        "some_video_frame_samples_not_decoded",
    )
    assert outcome.warnings[-1] == "video_audio_not_transcribed"
    assert outcome.completeness[2].reasons == ("asr_adapter_not_enabled",)
    assert all(block.kind == VIDEO_TRACK_BLOCK for block in outcome.blocks[:4])

    def image_failure():
        raise OSError("controlled JPEG conversion failure")

    broken = SimpleNamespace(pts=0, time_base=Fraction(1), to_image=image_failure)
    context = _context(data, "short.mp4", InputFamily.VIDEO, "mp4")
    outcome = adapter._video(
        SimpleNamespace(streams=(stream, unknown), decode=lambda _: (broken,)),
        context,
    )
    assert outcome.completeness[0].is_complete()
    frame = outcome.completeness[1]
    assert "video_sample_image_failed" in frame.reasons
    assert (frame.expected, frame.attempted, frame.completed, frame.failed) == (1, 1, 0, 1)
    assert outcome.completeness[2].reasons == ("asr_adapter_not_enabled",)

    streams = tuple(
        replace_stream(caption, index=i, id=i + 1) for i in range(VIDEO_TRACK_LIMIT + 1)
    )
    context = _context(data, "short.mp4", InputFamily.VIDEO, "mp4")
    capped = adapter._video(SimpleNamespace(streams=streams), context)
    assert len(capped.blocks) == VIDEO_TRACK_LIMIT and capped.warnings[0] == VIDEO_TRACK_COUNT_LIMIT
    assert capped.completeness[0].skipped == 1 and not capped.completeness[0].is_complete()
    assert capped.completeness[1].reasons == ("video_frame_sampling_skipped_after_track_limit",)
    assert capped.completeness[2].reasons == ("video_audio_tracks_unobserved",)


def replace_stream(stream, **fields):
    return SimpleNamespace(**{**vars(stream), **fields})


def test_frame_windows_keep_pts_gaps_and_flag_bad_timing():
    av = pytest.importorskip("av")
    image = pytest.importorskip("PIL.Image")
    data = _mp4()
    stream = SimpleNamespace(
        index=0,
        id=71,
        type="video",
        codec_context=SimpleNamespace(name="h264", width=8, height=8),
        disposition=av.stream.Disposition(0),
        duration=40,
        time_base=Fraction(1, 10),
        start_time=0,
        average_rate=10,
    )

    def frame(pts, base=Fraction(1, 10)):
        return SimpleNamespace(
            pts=pts, time_base=base, to_image=lambda: image.new("RGB", (8, 8), "blue")
        )

    tested = (frame(0), frame(None), frame(5, Fraction(0)), frame(0), frame(30), frame(40))
    adapter = MediaAdapter(ParserLimits(media_sample_interval_seconds=1))
    context = _context(data, "timing.mp4", InputFamily.VIDEO, "mp4")
    result = adapter._video(SimpleNamespace(streams=(stream,), decode=lambda _: tested), context)
    frames = [block for block in result.blocks if block.kind == "video_sample_frame"]
    assert [row.locator.coordinates["target_index"] for row in frames] == [0, 3]
    assert [row.locator.coordinates["frame_pts"] for row in frames] == [0, 30]
    assert [row.locator.coordinates["mp4_track_id"] for row in frames] == [71, 71]
    assert VIDEO_FRAME_TIMING_UNCERTAIN in result.warnings
    ledger = result.completeness[1]
    assert (ledger.expected, ledger.completed, ledger.skipped) == (4, 2, 2)

    # An exact frame at the clip end is outside its half-open presentation interval.
    end_only = SimpleNamespace(streams=(stream,), decode=lambda _: (frame(0), frame(40)))
    context = _context(data, "end-timing.mp4", InputFamily.VIDEO, "mp4")
    bound = adapter._video(end_only, context)
    assert bound.completeness[1].completed == 1
