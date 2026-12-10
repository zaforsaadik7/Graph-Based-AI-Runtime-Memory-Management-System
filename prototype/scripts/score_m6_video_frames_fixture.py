"""Engineering coverage for independently checked MP4 frame timelines."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from itertools import pairwise

from run_m6_fallback_fixture import FixtureDispatch
from run_m6_video_tracks_fixture import FrameEvidence, VideoFixture, score_video_fixture
from score_m6_video_tracks_fixture import TrackIdentity
from validate_m6_reference_dataset import ValidationError

from memory_service.core.contracts import IntakeReceipt
from memory_service.core.parsing.media_adapters import (
    VIDEO_FRAME_BYTE_LIMIT,
    VIDEO_FRAME_DECODE_FAILED,
    VIDEO_FRAME_IMAGE_FAILED,
    VIDEO_FRAME_TIMING_UNCERTAIN,
)
from memory_service.core.parsing.models import ParserLimits


@dataclass(frozen=True)
class VisualEvent:
    event_id: str
    start: Fraction
    end: Fraction


@dataclass(frozen=True)
class FrameReference:
    sha256: str
    stream: TrackIdentity
    origin: Fraction | None
    duration: Fraction
    time_base: Fraction
    presentation_times: tuple[Fraction, ...]
    events: tuple[VisualEvent, ...]

    def validate(self) -> None:
        self.stream.validate()
        if (
            len(self.sha256) != 64
            or any(char not in "0123456789abcdef" for char in self.sha256)
            or self.stream.media_type != "video"
            or self.stream.mp4_track_id is None
            or not isinstance(self.duration, Fraction)
            or not 0 < self.duration <= 180
            or not isinstance(self.time_base, Fraction)
            or self.time_base <= 0
            or self.origin is not None
            and not isinstance(self.origin, Fraction)
            or not 1 <= len(self.presentation_times) <= 12_000
            or len(self.events) > 256
        ):
            raise ValidationError("Invalid video frame reference scope")
        if any(
            not isinstance(time, Fraction) or (time / self.time_base).denominator != 1
            for time in self.presentation_times
        ) or any(before >= after for before, after in pairwise(self.presentation_times)):
            raise ValidationError("Reference requires unique ordered source presentation times")
        if self.origin is not None and not (
            self.origin
            <= self.presentation_times[0]
            <= self.presentation_times[-1]
            < self.origin + self.duration
        ):
            raise ValidationError("Reference frame times escape the verified source interval")
        event_ids = set()
        for event in self.events:
            if (
                not isinstance(event.event_id, str)
                or not event.event_id.isprintable()
                or len(event.event_id) > 128
                or event.event_id in event_ids
                or not isinstance(event.start, Fraction)
                or not isinstance(event.end, Fraction)
                or not 0 <= event.start < event.end <= self.duration
            ):
                raise ValidationError("Invalid predeclared visual event")
            event_ids.add(event.event_id)


@dataclass(frozen=True)
class FrameCoverage:
    targets: int
    covered_targets: tuple[int, ...]
    missed_targets: tuple[int, ...]
    unobserved_targets: tuple[int, ...]
    events: int
    covered_events: tuple[str, ...]
    missed_events: tuple[str, ...]
    unobserved_events: tuple[str, ...]
    target_lags: tuple[Fraction, ...]
    reason: str | None = None

    @property
    def target_rate(self) -> Fraction | None:
        if not self.reason and self.targets:
            return Fraction(len(self.covered_targets), self.targets)
        return None

    @property
    def event_rate(self) -> Fraction | None:
        if not self.reason and self.events:
            return Fraction(len(self.covered_events), self.events)
        return None


@dataclass(frozen=True)
class FrameObservation:
    outcome: str
    evidence: FrameEvidence | None = None
    coverage: FrameCoverage | None = None
    reason: str | None = None
    publishable: bool = False


def _score(
    reference: FrameReference, evidence: FrameEvidence, limits: ParserLimits
) -> FrameCoverage:
    interval = limits.media_sample_interval_seconds
    # Derive the schedule from the independent timeline, without calling the sampler.
    steps = reference.duration / interval
    targets = min(limits.max_frames, -(-steps.numerator // steps.denominator))
    expected = {}
    for timestamp in reference.presentation_times:
        slot = timestamp // interval
        if 0 <= slot < targets:
            expected.setdefault(slot, timestamp)
    covered = {}
    original_ticks = {int(time / reference.time_base) for time in reference.presentation_times}
    uncertain = VIDEO_FRAME_TIMING_UNCERTAIN in evidence.reasons
    seen = set()
    for row in evidence.samples:
        if (
            row.target in seen
            or row.time_base != reference.time_base
            or row.pts not in original_ticks
        ):
            raise ValidationError("Sample does not match verified source PTS and time base")
        seen.add(row.target)
        if expected.get(row.target) != row.timestamp:
            if uncertain:
                # Keep the raw evidence without crediting a displaced frame.
                continue
            raise ValidationError("Sample does not match the first verified frame in its interval")
        covered[row.target] = row.timestamp
    remaining = tuple(slot for slot in range(targets) if slot not in covered)
    hits, misses = [], []
    for event in reference.events:
        (
            hits if any(event.start <= time < event.end for time in covered.values()) else misses
        ).append(event.event_id)
    reason = None
    if VIDEO_FRAME_DECODE_FAILED in evidence.reasons:
        reason = "decode_failed"
    elif VIDEO_FRAME_IMAGE_FAILED in evidence.reasons:
        reason = "frame_image_failed"
    elif VIDEO_FRAME_BYTE_LIMIT in evidence.reasons:
        reason = "output_limit"
    elif VIDEO_FRAME_TIMING_UNCERTAIN in evidence.reasons:
        reason = "timing_uncertain"
    return FrameCoverage(
        targets,
        tuple(covered),
        () if reason else remaining,
        remaining if reason else (),
        len(reference.events),
        tuple(hits),
        () if reason else tuple(misses),
        tuple(misses) if reason else (),
        tuple(time - slot * interval for slot, time in covered.items()),
        reason,
    )


def score_video_frames_fixture(
    fixture: VideoFixture,
    reference: FrameReference,
    receipt: IntakeReceipt,
    call: FixtureDispatch,
    limits: ParserLimits,
    preserved: bool,
    attempt: int = 1,
) -> FrameObservation:
    reference.validate()
    if reference.sha256 != fixture.sha256:
        raise ValidationError("Frame reference is for different original bytes")
    shared = score_video_fixture(fixture, receipt, call, limits, preserved, attempt)
    evidence = shared.frames
    if evidence is None:
        if call.result and shared.outcome in ("complete", "partial"):
            preferred = next(
                (
                    ledger
                    for ledger in call.result.completeness
                    if ledger.unit_name == "sampled_video_frames"
                ),
                None,
            )
            reason = (
                preferred.reasons[0]
                if preferred is not None and preferred.reasons
                else shared.detail
            )
            return FrameObservation("unavailable", reason=reason)
        return FrameObservation(shared.outcome, reason=shared.detail)
    if evidence.stream != reference.stream or evidence.duration != reference.duration:
        return FrameObservation("invalid_evidence", reason="source_timeline_mismatch")
    if reference.origin != 0 or evidence.origin != 0:
        return FrameObservation("unavailable", evidence, reason="unverified_zero_origin")
    try:
        covered = _score(reference, evidence, limits)
    except ValidationError:
        return FrameObservation("invalid_evidence", reason="source_timestamp_mismatch")
    return FrameObservation(
        "partial" if covered.reason else "complete", evidence, covered, covered.reason
    )
