"""Run the authorized English Whisper profile and grade frozen engineering fixtures."""

from __future__ import annotations

from dataclasses import dataclass

from run_m6_fallback_fixture import FixtureDispatch
from run_m6_whisper_fixture import (
    WhisperFixtureProfile,
    WhisperObservation,
    WhisperRun,
    inspect_fixture_wav,
    run_whisper_fixture,
    score_whisper_evidence,
)
from score_m6_english_fixture import (
    TranscriptReference,
    TranscriptScore,
    reference_words,
    score_transcript,
)
from validate_m6_reference_dataset import ValidationError

from memory_service.core.contracts import CallerContext, IntakeReceipt, Provenance
from memory_service.core.parsing.models import ParserLimits
from memory_service.core.parsing.pcm_wav import SourceAudio
from memory_service.core.parsing.service import ParserService

_PROFILE = WhisperFixtureProfile(
    "en", Provenance(kind="synthetic_english_transcript_fixture"), "english-asr-fixture"
)


@dataclass(frozen=True)
class EnglishFixture:
    filename: str
    data: bytes
    sha256: str
    reference: TranscriptReference | None

    def validate(self) -> SourceAudio | None:
        audio = inspect_fixture_wav(self)
        if audio is None and self.reference is None:
            return None
        if audio is None:
            raise ValidationError("An English reference requires an admitted WAV")
        if self.reference is None:
            raise ValidationError("An admitted English engineering fixture requires a reference")
        reference_words(self.reference, audio.samples)
        return audio

    def score_segments(self, segments, audio: SourceAudio, complete: bool) -> TranscriptScore:
        assert self.reference is not None
        return score_transcript(
            self.reference,
            segments,
            samples=audio.samples,
            rate=audio.rate,
            transcript_complete=complete,
        )


EnglishObservation = WhisperObservation[TranscriptScore]
EnglishRun = WhisperRun[EnglishFixture, TranscriptScore]


def run_english_fixture(
    fixture: EnglishFixture,
    parser: ParserService,
    *,
    writer: CallerContext,
    reader: CallerContext,
    scope_id: str,
    previous: EnglishRun | None = None,
) -> EnglishRun:
    return run_whisper_fixture(
        fixture,
        parser,
        writer=writer,
        reader=reader,
        scope_id=scope_id,
        previous=previous,
        profile=_PROFILE,
        score_segments=fixture.score_segments,
    )


def score_english_fixture(
    fixture: EnglishFixture,
    receipt: IntakeReceipt,
    call: FixtureDispatch,
    limits: ParserLimits,
    preserved: bool,
) -> EnglishObservation:
    return score_whisper_evidence(
        fixture,
        receipt,
        call,
        limits,
        preserved,
        profile=_PROFILE,
        score_segments=fixture.score_segments,
    )
