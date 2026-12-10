"""Bounded speech-activity evaluation for the pinned Silero VAD v6.2.3 model."""

from __future__ import annotations

import math
import os
import tempfile
from hashlib import sha256
from pathlib import Path

from memory_service.core.contracts import Locator, ProcessingState
from memory_service.core.parsing.deterministic import _block
from memory_service.core.parsing.models import AdapterOutput, CompletenessLedger, InputFamily
from memory_service.core.parsing.output_budget import ParserOutputBudgetExceeded
from memory_service.core.parsing.pcm_wav import (
    PCM_RATE as MODEL_RATE,
)
from memory_service.core.parsing.pcm_wav import (
    SourceAudio,
    WavRejection,
    inspect_pcm_wav,
    read_waveform,
)

SILERO_NAME = "silero-vad-cpu-onnx-evaluation"
SILERO_VERSION = "6.2.3+m6.1"
SILERO_ROUTE = (InputFamily.AUDIO, "wav")
SILERO_MAX_BYTES = 4 * 1024**2
SILERO_MAX_SECONDS = 60
MODEL_PATH = Path("silero-vad") / "silero_vad.onnx"
FRAME_SIZE = 512
CONTEXT_SIZE = 64
THRESHOLD = 0.5
_NO_TRANSCRIPT = "vad_only_no_audio_transcript"
_NO_CANDIDATE = "vad_no_speech_candidate_detected"
_OUTPUT_STOP = "adapter_output_byte_limit_reached"
_MODEL_STOP = "vad_inference_failed"
_DECODE_STOP = "vad_wave_decode_mismatch"
_SOURCE_FRAME = "audio_source_sample_interval"


def inspect_wav(data: bytes, declared_media_type: str, limits) -> SourceAudio:
    try:
        return inspect_pcm_wav(
            data, declared_media_type,
            max_bytes=min(limits.max_input_bytes, SILERO_MAX_BYTES),
            max_seconds=min(limits.max_media_seconds, SILERO_MAX_SECONDS),
        )
    except WavRejection as exc:
        raise WavRejection(f"vad_{exc}") from exc


def _frame_count(audio: SourceAudio) -> int:
    return (audio.model_samples + FRAME_SIZE - 1) // FRAME_SIZE


def _frame_coordinates(audio: SourceAudio, index: int) -> dict[str, int]:
    model_start = index * FRAME_SIZE
    model_end = min(model_start + FRAME_SIZE, audio.model_samples)
    source_start = model_start * audio.rate // MODEL_RATE
    source_end = min(model_end * audio.rate // MODEL_RATE, audio.samples)
    return {
        "frame_index_zero_based": index,
        "start_sample": source_start,
        "end_sample_exclusive": source_end,
        "sample_rate_hz": audio.rate,
        "model_start_sample": model_start,
        "model_end_sample_exclusive": model_end,
        "model_sample_rate_hz": MODEL_RATE,
        "model_padding_samples": FRAME_SIZE - (model_end - model_start),
    }


def configure_silero_scratch(scratch: Path) -> None:
    scratch.mkdir()
    tempfile.tempdir = str(scratch)
    os.environ.update(
        USERPROFILE=str(scratch), TEMP=str(scratch), TMP=str(scratch),
        OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1",
    )


def open_silero_session(path: Path, *, profile_prefix: Path | None = None):
    import onnxruntime as ort

    ort.disable_telemetry_events()
    options = ort.SessionOptions()
    options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    if profile_prefix is not None:
        options.enable_profiling = True
        options.profile_file_prefix = str(profile_prefix)
    session = ort.InferenceSession(str(path), sess_options=options,
                                   providers=["CPUExecutionProvider"])
    session.disable_fallback()
    if session.get_providers() != ["CPUExecutionProvider"]:
        raise ValueError("Silero session did not bind to the CPU provider")
    _check_signature(session.get_inputs(), {
        "input": ("tensor(float)", (1, FRAME_SIZE + CONTEXT_SIZE)),
        "state": ("tensor(float)", (2, 1, 128)),
        "sr": ("tensor(int64)", ()),
    })
    _check_signature(session.get_outputs(), {
        "output": ("tensor(float)", (1, 1)),
        "stateN": ("tensor(float)", (2, 1, 128)),
    })
    return session


def _check_signature(nodes, contract):
    if len(nodes) != len(contract) or {node.name for node in nodes} != set(contract):
        raise ValueError("Silero model names differ from the pinned ONNX contract")
    for node in nodes:
        kind, shape = contract[node.name]
        if node.type != kind or len(node.shape) != len(shape) or any(
            type(actual) is int and actual != expected
            for actual, expected in zip(node.shape, shape, strict=True)
        ):
            raise ValueError("Silero model shape or type differs from its ONNX contract")


def probabilities(session, samples):
    """Use fresh recurrent and audio context state for each evaluated waveform."""
    import numpy as np

    state = np.zeros((2, 1, 128), dtype=np.float32)
    model_input = np.zeros((1, CONTEXT_SIZE + FRAME_SIZE), dtype=np.float32)
    rate = np.array(MODEL_RATE, dtype=np.int64)
    for start in range(0, len(samples), FRAME_SIZE):
        frame = samples[start:start + FRAME_SIZE]
        model_input[0, CONTEXT_SIZE:CONTEXT_SIZE + len(frame)] = frame
        model_input[0, CONTEXT_SIZE + len(frame):] = 0
        score, next_state = session.run(
            ["output", "stateN"], {"input": model_input, "state": state, "sr": rate},
        )
        if (
            not isinstance(next_state, np.ndarray) or next_state.shape != (2, 1, 128)
            or next_state.dtype != np.float32 or not np.isfinite(next_state).all()
            or not isinstance(score, np.ndarray) or score.shape != (1, 1)
            or score.dtype != np.float32 or not (0 <= score[0, 0] <= 1)
        ):
            raise ValueError("Silero returned an invalid probability or recurrent state")
        state = next_state
        model_input[0, :CONTEXT_SIZE] = model_input[0, -CONTEXT_SIZE:]
        yield float(score[0, 0])


def _rejected(reason: str) -> AdapterOutput:
    return AdapterOutput(status=ProcessingState.UNSUPPORTED, warnings=(reason,))


def _summary(blocks, expected: int, had_speech: bool, stop: str | None) -> AdapterOutput:
    completed = len(blocks)
    failed = int(stop in {_MODEL_STOP, _DECODE_STOP})
    warnings = [_NO_TRANSCRIPT]
    if stop:
        warnings.append(stop)
    elif not had_speech:
        warnings.append(_NO_CANDIDATE)
    return AdapterOutput(
        status=ProcessingState.FAILED if failed and not completed else ProcessingState.PARTIAL,
        blocks=blocks, warnings=tuple(warnings),
        completeness=(
            CompletenessLedger(
                unit_name="vad_frames", expected=expected, attempted=completed + failed,
                completed=completed, failed=failed, skipped=expected - completed - failed,
                reasons=(stop,) if stop else (), verifiable=True,
            ),
            CompletenessLedger(
                unit_name="audio_transcript", expected=1, attempted=0, completed=0, failed=0,
                skipped=1, reasons=(_NO_TRANSCRIPT,), verifiable=True,
            ),
        ),
    )


class SileroVadAdapter:
    name = SILERO_NAME
    version = SILERO_VERSION
    requires_isolation = True
    supported_routes = frozenset({SILERO_ROUTE})

    def __init__(self, limits, model_path: Path, scratch: Path) -> None:
        self.limits = limits
        self.model_path = model_path
        self.scratch = scratch

    def parse(self, data, context) -> AdapterOutput:
        try:
            audio = inspect_wav(data, context.source.declared_media_type, self.limits)
        except WavRejection as exc:
            return _rejected(str(exc))

        stop = None
        had_speech = False
        try:
            configure_silero_scratch(self.scratch)
            samples = read_waveform(data, audio)
            session = open_silero_session(self.model_path)
            for index, probability in enumerate(probabilities(session, samples)):
                speech_candidate = probability >= THRESHOLD
                _block(
                    context, index=index, kind="audio_vad_frame_probability",
                    locator=Locator(
                        kind=_SOURCE_FRAME, coordinates=_frame_coordinates(audio, index),
                    ),
                    value={"speech_probability": probability, "speech_candidate": speech_candidate},
                )
                had_speech |= speech_candidate
        except WavRejection:
            stop = _DECODE_STOP
        except ParserOutputBudgetExceeded:
            stop = _OUTPUT_STOP
        except Exception:
            # Keep third-party diagnostics and source content inside the worker.
            stop = _MODEL_STOP
        return _summary(context.partial_output_blocks(), _frame_count(audio), had_speech, stop)


def verify_silero_response(data, declared_media_type, detection, output, name, version, limits):
    """Recheck the response against source bytes and the bounded output contract."""
    if (detection.family, detection.subtype) != SILERO_ROUTE:
        if ((data[:4], data[8:12]) != (b"RIFF", b"WAVE")
                and (name, version) == ("unsupported-content-router", "0.1.0")
                and output.status == ProcessingState.UNSUPPORTED
                and not output.blocks and not output.completeness):
            return
        raise ValueError("Silero worker returned evidence for an unsupported route")
    if (name, version) != (SILERO_NAME, SILERO_VERSION) or not detection.supported:
        raise ValueError("Silero worker returned a different runtime or detection")
    try:
        audio = inspect_wav(data, declared_media_type, limits)
    except WavRejection as exc:
        if output == _rejected(str(exc)):
            return
        raise ValueError("Silero response disagrees with WAV preflight") from exc

    digest = sha256(data).hexdigest()
    stops = [
        reason for reason in (_OUTPUT_STOP, _MODEL_STOP, _DECODE_STOP)
        if reason in output.warnings
    ]
    if len(stops) > 1 or len(output.blocks) > _frame_count(audio) or (
        bool(stops) != (len(output.blocks) < _frame_count(audio))
    ):
        raise ValueError("Silero response has inconsistent frame coverage")
    if _DECODE_STOP in stops and output.blocks:
        raise ValueError("Silero emitted frame evidence after a decode mismatch")
    had_speech = False
    for index, block in enumerate(output.blocks):
        coordinates = block.locator.coordinates
        if (
            block.locator.kind != _SOURCE_FRAME or coordinates != _frame_coordinates(audio, index)
            or any(type(value) is not int for value in coordinates.values())
            or block.locator.original_label is not None
            or block.source_digest.algorithm != "sha256" or block.source_digest.value != digest
            or block.block_id != f"adapter-block-{index}" or block.run_id != "m6-isolated-worker"
            or block.kind != "audio_vad_frame_probability" or block.text is not None
            or block.selector_version != "m6-locator.v1" or block.warnings
        ):
            raise ValueError("Silero worker returned invalid source-linked frame evidence")
        value = block.value
        if not isinstance(value, dict) or set(value) != {"speech_probability", "speech_candidate"}:
            raise ValueError("Silero worker returned an invalid frame value")
        score, flagged = value["speech_probability"], value["speech_candidate"]
        if (type(score) is not float or not math.isfinite(score) or not (0 <= score <= 1)
                or flagged is not (score >= THRESHOLD)):
            raise ValueError("Silero worker returned inconsistent speech evidence")
        had_speech |= flagged

    expected = _summary(output.blocks, _frame_count(audio), had_speech, stops[0] if stops else None)
    if output != expected:
        raise ValueError("Silero worker returned inconsistent status or ledgers")
