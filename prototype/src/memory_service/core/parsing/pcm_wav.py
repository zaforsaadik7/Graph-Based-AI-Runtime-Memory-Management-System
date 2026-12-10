"""Bounded mono 16-bit PCM WAV inspection and reproducible 16 kHz conversion."""

from __future__ import annotations

import struct
import wave
from dataclasses import dataclass
from io import BytesIO

PCM_RATE = 16_000
PCM_WAV_MEDIA_TYPES = frozenset({"audio/wav", "audio/x-wav", "audio/wave", "audio/vnd.wave"})
_INVALID_WAV = "wav_structure_invalid"
_ANCILLARY_CHUNKS = frozenset({b"JUNK", b"PAD ", b"bext", b"iXML", b"cue ", b"smpl"})


class WavRejection(ValueError):
    """The original WAV is outside the scoped evaluator."""


@dataclass(frozen=True, slots=True)
class SourceAudio:
    rate: int
    samples: int

    @property
    def model_samples(self) -> int:
        return (self.samples * PCM_RATE + self.rate - 1) // self.rate

def inspect_pcm_wav(
    data: bytes, declared_media_type: str, *, max_bytes: int, max_seconds: int,
) -> SourceAudio:
    """Check source bounds and unambiguous, classic RIFF PCM before decoding."""
    if len(data) > max_bytes:
        raise WavRejection("input_byte_limit")
    declared = declared_media_type.split(";", 1)[0].strip().lower()
    if declared not in PCM_WAV_MEDIA_TYPES:
        raise WavRejection("declared_media_type_unsupported")
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise WavRejection(_INVALID_WAV)
    if struct.unpack_from("<I", data, 4)[0] + 8 != len(data):
        raise WavRejection(_INVALID_WAV)

    fmt = None
    data_size = None
    offset = 12
    chunks = 0
    while offset < len(data):
        if offset + 8 > len(data):
            raise WavRejection(_INVALID_WAV)
        kind, size = struct.unpack_from("<4sI", data, offset)
        start = offset + 8
        offset = start + size + (size & 1)
        if offset > len(data):
            raise WavRejection(_INVALID_WAV)
        chunks += 1
        if chunks > 256:
            raise WavRejection("wav_chunk_limit")
        if kind == b"fmt ":
            if fmt is not None or size < 16:
                raise WavRejection(_INVALID_WAV)
            if size != 16:
                raise WavRejection("wav_format_unsupported")
            fmt = struct.unpack_from("<HHIIHH", data, start)
        elif kind == b"data":
            if fmt is None or data_size is not None:
                raise WavRejection(_INVALID_WAV)
            data_size = size
        elif kind == b"LIST":
            # INFO and adtl are metadata. A wavl list can carry additional audio or silence.
            if size < 4 or data[start:start + 4] not in {b"INFO", b"adtl"}:
                raise WavRejection("wav_format_unsupported")
        elif kind not in _ANCILLARY_CHUNKS:
            raise WavRejection("wav_format_unsupported")

    if fmt is None or data_size is None:
        raise WavRejection(_INVALID_WAV)
    encoding, channels, rate, byte_rate, block_align, bits = fmt
    if (encoding, channels, bits) != (1, 1, 16) or rate not in (16_000, 22_050):
        raise WavRejection("wav_format_unsupported")
    if block_align != 2 or byte_rate != rate * 2 or data_size % 2:
        raise WavRejection(_INVALID_WAV)
    samples = data_size // 2
    if not samples:
        raise WavRejection("empty_audio")
    if samples > max_seconds * rate:
        raise WavRejection("duration_limit")
    return SourceAudio(rate, samples)


def read_waveform(data: bytes, audio: SourceAudio):
    import numpy as np

    try:
        with wave.open(BytesIO(data), "rb") as source:
            if (source.getnchannels(), source.getsampwidth(), source.getframerate(),
                    source.getnframes(), source.getcomptype()) != (
                        1, 2, audio.rate, audio.samples, "NONE",
                    ):
                raise WavRejection(_INVALID_WAV)
            pcm = source.readframes(audio.samples)
    except (wave.Error, EOFError) as exc:
        raise WavRejection(_INVALID_WAV) from exc
    if len(pcm) != 2 * audio.samples:
        raise WavRejection(_INVALID_WAV)

    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32)
    samples /= np.float32(32768)
    if audio.rate == 22_050:
        from scipy.signal import resample_poly

        samples = resample_poly(samples, 320, 441, window=("kaiser", 5.0),
                                padtype="constant", cval=0)
    if samples.shape != (audio.model_samples,) or samples.dtype != np.float32:
        raise ValueError("PCM waveform does not match the pinned conversion")
    if not np.isfinite(samples).all():
        raise ValueError("PCM waveform contains non-finite samples")
    return samples
