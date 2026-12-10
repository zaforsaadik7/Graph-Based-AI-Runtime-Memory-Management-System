"""Source-linked, bounded transcript evidence for multilingual Whisper Base."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path

from memory_service.core.contracts import Locator, ProcessingState
from memory_service.core.parsing.deterministic import _block
from memory_service.core.parsing.models import (
    AdapterOutput,
    CompletenessLedger,
    Detection,
    InputFamily,
    ParseContext,
    ParserLimits,
)
from memory_service.core.parsing.output_budget import ParserOutputBudgetExceeded
from memory_service.core.parsing.pcm_wav import (
    SourceAudio,
    WavRejection,
    inspect_pcm_wav,
    read_waveform,
)
from memory_service.core.parsing.whisper_backend import (
    WHISPER_LANGUAGES,
    configure_whisper_scratch,
    decode_whisper,
    open_whisper,
    whisper_decode_params,
)

WHISPER_NAME = "whisper-base-cpu-transcript-evaluation"
WHISPER_VERSION = "1.5.1+m6.1"
WHISPER_ROUTE = (InputFamily.AUDIO, "wav")
WHISPER_MAX_BYTES = 4 * 1024**2
WHISPER_MAX_SECONDS = 15
_MAX_SEGMENTS = 64
_MAX_TEXT_BYTES = 8 * 1024
_SEGMENT = "audio_asr_transcript_segment"
_UNVERIFIED = "asr_transcript_unverified"
_NO_TEXT = "asr_evaluated_no_text"
_NO_TIMING = "asr_segment_timing_unverified"
_END_CLIP = "asr_last_tick_clipped_to_source"
_NATIVE_FAILURE = "asr_native_decode_failed"
_WAV_MISMATCH = "asr_wav_decode_mismatch"
_INVALID_TEXT = "asr_invalid_segment_text"
_TEXT_LIMIT = "asr_transcript_text_limit"
_SEGMENT_LIMIT = "asr_transcript_segment_limit"
_OUTPUT_LIMIT = "adapter_output_byte_limit_reached"
_STOP_REASONS = frozenset({
    _NATIVE_FAILURE, _WAV_MISMATCH, _INVALID_TEXT, _TEXT_LIMIT, _SEGMENT_LIMIT, _OUTPUT_LIMIT,
})


def inspect_whisper_wav(data: bytes, media: str, limits: ParserLimits) -> SourceAudio:
    try:
        audio = inspect_pcm_wav(
            data, media, max_bytes=min(limits.max_input_bytes, WHISPER_MAX_BYTES),
            max_seconds=min(limits.max_media_seconds, WHISPER_MAX_SECONDS),
        )
    except WavRejection as exc:
        raise WavRejection(f"asr_{exc}") from exc
    if audio.samples * 10 < audio.rate:
        raise WavRejection("asr_audio_too_short")
    return audio


def _rejection(reason: str) -> AdapterOutput:
    return AdapterOutput(status=ProcessingState.UNSUPPORTED, warnings=(reason,))


def _frame_limit(limits: ParserLimits) -> int:
    return min(limits.max_frames, _MAX_SEGMENTS)


def _segment_location(
    audio: SourceAudio, index: int, total: int, start: int | None, end: int | None,
    previous_end: int | None,
) -> tuple[Locator, tuple[str, ...], int | None]:
    coordinates = {"segment_index_zero_based": index}
    if (previous_end is not None and type(start) is int and type(end) is int
            and previous_end <= start < end):
        start_sample = start * audio.rate // 100
        end_sample = end * audio.rate // 100
        overrun = end * audio.rate - audio.samples * 100
        clip_end = index == total - 1 and 0 < overrun <= audio.rate
        if start_sample < min(end_sample, audio.samples) and (overrun <= 0 or clip_end):
            return (
                Locator(
                    kind="audio_source_sample_interval",
                    coordinates={
                        **coordinates, "start_sample": start_sample,
                        "end_sample_exclusive": min(end_sample, audio.samples),
                        "sample_rate_hz": audio.rate,
                    },
                ),
                (_END_CLIP,) if clip_end else (),
                end,
            )
    return (
        Locator(kind="audio_source_transcript_fragment", coordinates=coordinates),
        (_NO_TIMING,),
        None,  # An invalid interval breaks the verified timing sequence for the remaining text.
    )


def _summary(blocks, expected: int | None, stop: str | None) -> AdapterOutput:
    completed = len(blocks)
    failed = int(stop in {_INVALID_TEXT, _NATIVE_FAILURE, _WAV_MISMATCH})
    warnings = dict.fromkeys([_UNVERIFIED])
    for block in blocks:
        warnings.update(dict.fromkeys(block.warnings))
    if stop:
        warnings[stop] = None
    elif not completed:
        warnings[_NO_TEXT] = None
    return AdapterOutput(
        status=ProcessingState.FAILED if failed and not completed else ProcessingState.PARTIAL,
        blocks=blocks, warnings=tuple(warnings),
        completeness=(CompletenessLedger(
            unit_name="asr_native_segments", expected=expected, attempted=completed + failed,
            completed=completed, failed=failed,
            skipped=0 if expected is None else expected - completed - failed,
            reasons=tuple(warnings), verifiable=False,
        ),),
    )


class WhisperBaseAdapter:
    name = WHISPER_NAME
    version = WHISPER_VERSION
    requires_isolation = True
    supported_routes = frozenset({WHISPER_ROUTE})

    def __init__(
        self, limits: ParserLimits, package_root: Path, model_path: Path,
        scratch: Path, language: str,
    ) -> None:
        self.limits = limits
        self.package_root = package_root
        self.model_path = model_path
        self.scratch = scratch
        self.language = language

    def parse(self, data: bytes, context: ParseContext) -> AdapterOutput:
        try:
            audio = inspect_whisper_wav(data, context.source.declared_media_type, self.limits)
        except WavRejection as exc:
            return _rejection(str(exc))
        try:
            configure_whisper_scratch(self.scratch)
            samples = read_waveform(data, audio)
            with open_whisper(self.package_root, self.model_path) as (binding, native):
                params = whisper_decode_params(binding, self.language)
                count = decode_whisper(binding, native, params, samples)
                return self._collect(binding, native, audio, context, count)
        except WavRejection:
            return _summary((), None, _WAV_MISMATCH)
        except Exception:
            # Third-party diagnostics and source text do not enter worker error messages.
            return _summary((), None, _NATIVE_FAILURE)

    def _collect(self, binding, native, audio, context, count) -> AdapterOutput:
        previous_end: int | None = 0
        characters = text_bytes = 0
        max_segments = _frame_limit(self.limits)
        stop = _SEGMENT_LIMIT if count > max_segments else None
        for index in range(min(count, max_segments)):
            try:
                raw = binding.whisper_full_get_segment_text(native, index)
                start = binding.whisper_full_get_segment_t0(native, index)
                end = binding.whisper_full_get_segment_t1(native, index)
            except Exception:
                stop = _NATIVE_FAILURE
                break
            if type(raw) is not bytes:
                stop = _INVALID_TEXT
                break
            if text_bytes + len(raw) > _MAX_TEXT_BYTES:
                stop = _TEXT_LIMIT
                break
            try:
                message = raw.decode("utf-8", errors="strict")
            except UnicodeDecodeError:
                stop = _INVALID_TEXT
                break
            if not message.strip() or "\x00" in message:
                stop = _INVALID_TEXT
                break
            if characters + len(message) > self.limits.max_text_characters:
                stop = _TEXT_LIMIT
                break
            start = start if type(start) is int and -(2**63) <= start < 2**63 else None
            end = end if type(end) is int and -(2**63) <= end < 2**63 else None
            locator, warnings, previous_end = _segment_location(
                audio, index, count, start, end, previous_end,
            )
            try:
                _block(
                    context, index=index, kind=_SEGMENT, text=message, locator=locator,
                    value={"language": self.language, "native_start_tick": start,
                           "native_end_tick": end}, warnings=warnings,
                )
            except ParserOutputBudgetExceeded:
                stop = _OUTPUT_LIMIT
                break
            text_bytes += len(raw)
            characters += len(message)
        return _summary(context.partial_output_blocks(), count, stop)


def verify_whisper_response(
    data: bytes, media: str, language: str, detection: Detection, output: AdapterOutput,
    name: str, version: str, limits: ParserLimits,
) -> None:
    if language not in WHISPER_LANGUAGES:
        raise ValueError("Whisper worker lacks a trusted language")
    if (detection.family, detection.subtype) != WHISPER_ROUTE:
        if ((data[:4], data[8:12]) != (b"RIFF", b"WAVE")
                and (name, version) == ("unsupported-content-router", "0.1.0")
                and output.status == ProcessingState.UNSUPPORTED
                and not output.blocks and not output.completeness):
            return
        raise ValueError("Whisper worker returned an unsupported route")
    if (name, version) != (WHISPER_NAME, WHISPER_VERSION) or not detection.supported:
        raise ValueError("Whisper worker returned a different candidate or detection")
    try:
        audio = inspect_whisper_wav(data, media, limits)
    except WavRejection as exc:
        if output == _rejection(str(exc)):
            return
        raise ValueError("Whisper response disagrees with WAV preflight") from exc

    if len(output.completeness) != 1:
        raise ValueError("Whisper response is missing its segment ledger")
    expected = output.completeness[0].expected
    stops = [reason for reason in output.warnings if reason in _STOP_REASONS]
    stop = stops[0] if len(stops) == 1 else None
    completed = len(output.blocks)
    if len(stops) > 1 or not _valid_counts(completed, expected, stop, limits):
        raise ValueError("Whisper response has inconsistent segment coverage")
    if expected is not None:
        _verify_segments(data, language, audio, output.blocks, expected, limits)
    if output != _summary(output.blocks, expected, stop):
        raise ValueError("Whisper worker returned inconsistent status or ledgers")


def _valid_counts(completed: int, expected: int | None, stop: str | None, limits) -> bool:
    cap = _frame_limit(limits)
    if completed > cap:
        return False
    if expected is None:
        return completed == 0 and stop in {_NATIVE_FAILURE, _WAV_MISMATCH}
    if expected < completed or stop == _WAV_MISMATCH:
        return False
    if stop == _SEGMENT_LIMIT:
        return completed == cap and expected > cap
    return (expected > completed) if stop else (expected == completed)


def _verify_segments(data, language, audio, blocks, expected, limits):
    digest = sha256(data).hexdigest()
    previous_end: int | None = 0
    characters = text_bytes = 0
    for index, block in enumerate(blocks):
        message = block.text
        value = block.value
        if (
            block.kind != _SEGMENT or not message or not message.strip() or "\x00" in message
            or block.source_digest.algorithm != "sha256" or block.source_digest.value != digest
            or block.run_id != "m6-isolated-worker" or block.block_id != f"adapter-block-{index}"
            or block.selector_version != "m6-locator.v1" or not isinstance(value, dict)
            or set(value) != {"language", "native_start_tick", "native_end_tick"}
            or value["language"] != language
        ):
            raise ValueError("Whisper worker returned invalid transcript evidence")
        start, end = value["native_start_tick"], value["native_end_tick"]
        if any(tick is not None and (
            type(tick) is not int or not -(2**63) <= tick < 2**63
        ) for tick in (start, end)):
            raise ValueError("Whisper worker returned invalid native ticks")
        locator, warnings, previous_end = _segment_location(
            audio, index, expected, start, end, previous_end,
        )
        if block.locator != locator or block.warnings != warnings or any(
            type(field) is not int for field in block.locator.coordinates.values()
        ):
            raise ValueError("Whisper worker returned invalid source timing")
        characters += len(message)
        text_bytes += len(message.encode("utf-8", errors="strict"))
        if characters > limits.max_text_characters or text_bytes > _MAX_TEXT_BYTES:
            raise ValueError("Whisper worker exceeded the transcript text budget")
