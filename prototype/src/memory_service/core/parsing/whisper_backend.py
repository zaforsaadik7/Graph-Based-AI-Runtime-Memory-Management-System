"""In-process entry point for the pinned multilingual Whisper Base binding."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path

WHISPER_MODEL_PATH = Path("whisper-base") / "ggml-base.bin"
WHISPER_LANGUAGES = frozenset({"en", "bn"})

_DECODE_OPTIONS = {
    "n_threads": 2,
    "n_max_text_ctx": 128,
    "max_tokens": 64,
    "offset_ms": 0,
    "duration_ms": 0,
    "translate": False,
    "no_context": True,
    "no_timestamps": False,
    "single_segment": False,
    "print_special": False,
    "print_progress": False,
    "print_realtime": False,
    "print_timestamps": False,
    "token_timestamps": False,
    "tdrz_enable": False,
    "detect_language": False,
    "carry_initial_prompt": False,
    "temperature": 0.0,
    "temperature_inc": 0.0,
    "no_speech_thold": 0.6,
    "logprob_thold": -1.0,
    "vad": False,
}


class WhisperRuntimeError(RuntimeError):
    """The candidate's native model or decoder could not produce a valid result."""


def configure_whisper_scratch(scratch: Path) -> None:
    scratch.mkdir()
    tempfile.tempdir = str(scratch)
    os.environ.update(
        USERPROFILE=str(scratch), TEMP=str(scratch), TMP=str(scratch),
        OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="2",
    )


@contextmanager
def open_whisper(package_root: Path, model_path: Path) -> Iterator[tuple]:
    # CPython's extension loader searches system directories and this explicit DLL directory.
    # The parent verifies this package root before starting the AppContainer.
    with os.add_dll_directory(str(package_root)):
        spec = find_spec("_pywhispercpp")
        if spec is None or not spec.origin or Path(spec.origin).resolve().parent != package_root:
            raise WhisperRuntimeError("native binding came from an unexpected package root")
        binding = import_module("_pywhispercpp")
        options = binding.whisper_context_default_params()
        options.use_gpu = False
        options.flash_attn = False
        options.dtw_token_timestamps = False
        initialization_error = False

        def record_initialization_log(level, _message):
            nonlocal initialization_error
            initialization_error |= level == 4  # GGML_LOG_LEVEL_ERROR in the pinned header.

        binding.whisper_log_set(record_initialization_log)
        try:
            context = binding.whisper_init_from_file_with_params(str(model_path), options)
        finally:
            binding.whisper_log_set(None)
        if context is None or initialization_error:
            raise WhisperRuntimeError("Whisper native context could not be created")
        try:
            # The pinned binding exposes the context as an opaque object. An underlying
            # native null dereference, if any, is contained by the supervisor.
            if (binding.whisper_model_type_readable(context) != "base"
                    or not binding.whisper_is_multilingual(context)):
                raise WhisperRuntimeError("loaded model is not the pinned multilingual Base")
            yield binding, context
        finally:
            binding.whisper_free(context)


def whisper_decode_params(binding, language: str):
    if language not in WHISPER_LANGUAGES or binding.whisper_lang_id(language) < 0:
        raise WhisperRuntimeError("invalid Whisper evaluation language")
    strategy = binding.whisper_sampling_strategy.WHISPER_SAMPLING_GREEDY
    params = binding.whisper_full_default_params(strategy)
    for name, value in _DECODE_OPTIONS.items():
        setattr(params, name, value)
    params.language = language
    params.greedy = {"best_of": 1}
    return params


def decode_whisper(binding, context, params, waveform) -> int:
    import numpy as np

    if (waveform.ndim != 1 or waveform.dtype != np.float32 or not waveform.flags.c_contiguous
            or not 1600 <= waveform.size <= 240_000 or not np.isfinite(waveform).all()):
        raise WhisperRuntimeError("Whisper requires a bounded contiguous PCM waveform")
    status = binding.whisper_full(context, params, waveform, waveform.size)
    if status != 0:
        raise WhisperRuntimeError("Whisper native decode failed")
    count = binding.whisper_full_n_segments(context)
    if type(count) is not int or count < 0:
        raise WhisperRuntimeError("Whisper native segment count is invalid")
    return count
