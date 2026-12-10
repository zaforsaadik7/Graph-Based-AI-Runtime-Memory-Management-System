"""Compare complete engineering inventories with a frozen, independent track roster."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from validate_m6_reference_dataset import ValidationError

from memory_service.core.parsing.media_adapters import VIDEO_TRACK_LIMIT, VIDEO_TRACK_TYPES


@dataclass(frozen=True)
class TrackIdentity:
    stream_index: int
    media_type: str
    mp4_track_id: int | None = None

    def validate(self) -> None:
        if (
            type(self.stream_index) is not int
            or not 0 <= self.stream_index < 2**31
            or not isinstance(self.media_type, str)
            or self.media_type not in VIDEO_TRACK_TYPES
            or (
                self.mp4_track_id is not None
                and (type(self.mp4_track_id) is not int or not 0 < self.mp4_track_id < 2**32)
            )
        ):
            raise ValidationError("Invalid video track identity")


@dataclass(frozen=True)
class ReferenceTrack:
    identity: TrackIdentity
    codec: str | None = None


@dataclass(frozen=True)
class ObservedTrack:
    identity: TrackIdentity
    codec: str | None
    attached_picture: bool
    availability: str


@dataclass(frozen=True)
class TrackReference:
    sha256: str
    tracks: tuple[ReferenceTrack, ...]

    def validate(self) -> None:
        if (
            len(self.sha256) != 64
            or any(char not in "0123456789abcdef" for char in self.sha256)
            or len(self.tracks) > VIDEO_TRACK_LIMIT
        ):
            raise ValidationError("Invalid engineering track reference")
        indices, mp4_ids = set(), set()
        for track in self.tracks:
            track.identity.validate()
            index, mp4_id = track.identity.stream_index, track.identity.mp4_track_id
            if index in indices or (mp4_id is not None and mp4_id in mp4_ids):
                raise ValidationError("Duplicate stream index or native track ID in reference")
            indices.add(index)
            if mp4_id is not None:
                mp4_ids.add(mp4_id)


@dataclass(frozen=True)
class InventoryCounts:
    tp: int
    fp: int
    fn: int

    @property
    def f1(self) -> Fraction | None:
        denominator = 2 * self.tp + self.fp + self.fn
        return Fraction(2 * self.tp, denominator) if denominator else None


@dataclass(frozen=True)
class InventoryScore:
    counts: InventoryCounts | None
    unavailable_reason: str | None
    matched: tuple[TrackIdentity, ...]
    extras: tuple[TrackIdentity, ...]
    missing: tuple[TrackIdentity, ...]
    unobserved: tuple[TrackIdentity, ...]
    codec_mismatches: tuple[TrackIdentity, ...]
    codec_unavailable: tuple[TrackIdentity, ...]


def score_video_inventory(
    reference: TrackReference,
    observed: tuple[ObservedTrack, ...],
    *,
    complete: bool,
) -> InventoryScore:
    reference.validate()
    if len(observed) > VIDEO_TRACK_LIMIT:
        raise ValidationError("Observed track roster exceeds its limit")
    remaining = {track.identity: track for track in reference.tracks}
    matched, extras, mismatches, unknown = [], [], [], []
    for track in observed:
        track.identity.validate()
        expected = remaining.pop(track.identity, None)
        if expected is None:
            extras.append(track.identity)
            continue
        matched.append(track.identity)
        if expected.codec is not None:
            if track.codec is None:
                unknown.append(track.identity)
            elif track.codec != expected.codec:
                mismatches.append(track.identity)
    unmatched = tuple(remaining)
    identities_verified = all(track.identity.mp4_track_id is not None for track in reference.tracks)
    eligible = complete and identities_verified
    counts = InventoryCounts(len(matched), len(extras), len(unmatched)) if eligible else None
    reason = None
    if not complete:
        reason = "incomplete_inventory"
    elif not identities_verified:
        reason = "unverified_track_identity"
    elif counts.f1 is None:
        reason = "zero_denominator"
    return InventoryScore(
        counts,
        reason,
        tuple(matched),
        tuple(extras) if identities_verified else (),
        unmatched if eligible else (),
        () if eligible else unmatched,
        tuple(mismatches),
        tuple(unknown),
    )
