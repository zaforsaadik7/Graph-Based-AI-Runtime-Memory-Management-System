"""Run the trusted Bangla Whisper profile for engineering diagnostics."""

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
from score_m6_bangla_fixture import (
    BanglaReference,
    BanglaScore,
    score_bangla_transcript,
    validate_bangla_reference,
)
from score_m6_english_fixture import Segment
from validate_m6_reference_dataset import ValidationError

from memory_service.core.contracts import CallerContext, IntakeReceipt, Provenance
from memory_service.core.parsing.models import ParserLimits
from memory_service.core.parsing.pcm_wav import SourceAudio
from memory_service.core.parsing.service import ParserService

_PROFILE = WhisperFixtureProfile(
    "bn", Provenance(kind="synthetic_bangla_transcript_fixture"), "bangla-asr-fixture"
)


@dataclass(frozen=True)
class BanglaFixture:
    filename: str
    data: bytes
    sha256: str
    reference: BanglaReference | None

    def validate(self) -> SourceAudio | None:
        audio = inspect_fixture_wav(self)
        if audio is None and self.reference is None:
            return None
        if audio is None:
            raise ValidationError("A Bangla reference requires an admitted WAV")
        if self.reference is None:
            raise ValidationError("An admitted Bangla engineering fixture requires a reference")
        validate_bangla_reference(self.reference, audio.samples)
        return audio

    def score_segments(
        self, segments: tuple[Segment, ...], audio: SourceAudio, complete: bool
    ) -> BanglaScore:
        assert self.reference is not None
        return score_bangla_transcript(
            self.reference,
            segments,
            samples=audio.samples,
            rate=audio.rate,
            transcript_complete=complete,
        )


BanglaObservation = WhisperObservation[BanglaScore]
BanglaRun = WhisperRun[BanglaFixture, BanglaScore]


def run_bangla_fixture(
    fixture: BanglaFixture,
    parser: ParserService,
    *,
    writer: CallerContext,
    reader: CallerContext,
    scope_id: str,
    previous: BanglaRun | None = None,
) -> BanglaRun:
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


def score_bangla_fixture(
    fixture: BanglaFixture,
    receipt: IntakeReceipt,
    call: FixtureDispatch,
    limits: ParserLimits,
    preserved: bool,
) -> BanglaObservation:
    return score_whisper_evidence(
        fixture,
        receipt,
        call,
        limits,
        preserved,
        profile=_PROFILE,
        score_segments=fixture.score_segments,
    )
