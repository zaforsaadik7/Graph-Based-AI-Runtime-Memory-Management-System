"""Score verified Bangla engineering speech on the original WAV sample clock."""

from __future__ import annotations

import re
from dataclasses import dataclass
from math import ceil
from typing import Literal
from unicodedata import category, name, normalize

from score_m6_english_fixture import Segment, word_edits
from validate_m6_reference_dataset import ValidationError

_MAX_TEXT_BYTES = 8192
_MAX_EDIT_CELLS = 4_000_000
_WORD_CATEGORIES = frozenset("LMN")
_JOINERS = "\u200c\u200d"
_NUMERIC_SEPARATORS = ".,/:-"


@dataclass(frozen=True)
class BanglaRegion:
    start: int
    end: int
    kind: Literal["speech", "non_speech", "uncertain"]
    text: str = ""
    critical_phrases: tuple[str, ...] = ()


@dataclass(frozen=True)
class BanglaReference:
    regions: tuple[BanglaRegion, ...]
    timestamp_resolution_ms: int | None = None
    dialect: str | None = None


@dataclass(frozen=True)
class EditCounts:
    reference_units: int
    substitutions: int
    deletions: int
    insertions: int

    @property
    def rate(self) -> float | None:
        if self.reference_units:
            return (self.substitutions + self.deletions + self.insertions) / self.reference_units
        return None


@dataclass(frozen=True)
class RegionScore:
    region_index: int
    segment_indices: tuple[int, ...]
    characters: EditCounts | None = None
    words: EditCounts | None = None
    critical_phrase_matches: tuple[bool, ...] | None = None
    unavailable_reason: str | None = None


@dataclass(frozen=True)
class BoundaryCheck:
    region_index: int
    segment_index: int
    onset_error_samples: int
    offset_error_samples: int
    within_resolution: bool


@dataclass(frozen=True)
class BanglaScore:
    characters: EditCounts | None
    words: EditCounts | None
    unavailable_reason: str | None
    regions: tuple[RegionScore, ...]
    segment_scripts: tuple[str, ...]
    false_transcript_segments: tuple[int, ...]
    false_transcript_characters: int
    unresolved_segments: tuple[int, ...]
    untimed_segments: tuple[int, ...]
    timed_samples: int
    boundaries: tuple[BoundaryCheck, ...]


def _characters(text: str) -> tuple[str, ...]:
    return tuple(char for char in normalize("NFC", text) if not char.isspace())


def _literal_text(text: str) -> str:
    return " ".join(normalize("NFC", text).split())


def _is_word_part(char: str) -> bool:
    return category(char)[0] in _WORD_CATEGORIES or char in _JOINERS or char == "_"


def _literal_count(text: str, phrase: str) -> int:
    # Python's \w excludes combining marks, so explicitly guard Bengali syllable boundaries.
    count = 0
    for match in re.finditer(re.escape(phrase), text):
        start, end = match.span()
        if start > 0 and _is_word_part(text[start - 1]):
            continue
        if end < len(text) and _is_word_part(text[end]):
            continue
        # A punctuation boundary may be part of a longer number, e.g. ৯ in ৯.৫.
        if (
            start > 1
            and text[start - 1] in _NUMERIC_SEPARATORS
            and text[start - 2].isdecimal()
            and text[start].isdecimal()
        ) or (
            end + 1 < len(text)
            and text[end] in _NUMERIC_SEPARATORS
            and text[end - 1].isdecimal()
            and text[end + 1].isdecimal()
        ):
            continue
        count += 1
    return count


def validate_bangla_reference(reference: BanglaReference, samples: int) -> None:
    resolution = reference.timestamp_resolution_ms
    if resolution is not None and (type(resolution) is not int or not 1 <= resolution <= 1000):
        raise ValidationError("Bangla timing resolution must be between 1 and 1000 ms")
    dialect = reference.dialect
    if dialect is not None and (
        not isinstance(dialect, str) or not dialect.isprintable() or not 1 <= len(dialect) <= 128
    ):
        raise ValidationError("Bangla dialect notes require a bounded printable label")
    cursor = text_bytes = phrase_count = 0
    if len(reference.regions) > 1024:
        raise ValidationError("Bangla reference exceeds its region limit")
    for region in reference.regions:
        if (
            type(region.start) is not int
            or type(region.end) is not int
            or not cursor == region.start < region.end <= samples
            or region.kind not in ("speech", "non_speech", "uncertain")
            or not isinstance(region.text, str)
            or "\x00" in region.text
            or len(region.text) > _MAX_TEXT_BYTES
            or (region.kind == "speech" and not region.text.strip())
            or (region.kind != "speech" and (region.text or region.critical_phrases))
        ):
            raise ValidationError("Bangla reference requires an ordered original-sample partition")
        try:
            text_bytes += len(region.text.encode("utf-8"))
        except UnicodeError as exc:
            raise ValidationError("Bangla reference text must encode as UTF-8") from exc
        if text_bytes > _MAX_TEXT_BYTES:
            raise ValidationError("Bangla reference exceeds its text limit")
        phrase_count += len(region.critical_phrases)
        if phrase_count > 64:
            raise ValidationError("Bangla reference exceeds its critical phrase limit")
        phrases = set()
        reference_text = _literal_text(region.text)
        for literal in region.critical_phrases:
            if not isinstance(literal, str) or not literal.strip() or len(literal) > 256:
                raise ValidationError("A Bangla critical phrase requires bounded reference text")
            phrase = _literal_text(literal)
            if phrase in phrases or not _literal_count(reference_text, phrase):
                raise ValidationError(
                    "A critical phrase must occur exactly as written in its region"
                )
            phrases.add(phrase)
        cursor = region.end
    if not cursor or cursor != samples:
        raise ValidationError("Bangla reference must annotate the whole original sample clock")


def _segment_script(text: str) -> str:
    scripts = set()
    for char in text:
        if category(char).startswith("L"):
            if "\u0980" <= char <= "\u09ff":
                scripts.add("bengali")
            elif name(char, "").startswith("LATIN "):
                scripts.add("latin")
            else:
                scripts.add("other")
    if len(scripts) > 1:
        return "mixed_script"
    return {"bengali": "bengali", "latin": "latin_only", "other": "other_script"}.get(
        next(iter(scripts), ""), "no_letters"
    )


def _edits(expected: tuple[str, ...], observed: tuple[str, ...]) -> EditCounts:
    edits = word_edits(expected, observed)
    return EditCounts(edits.reference_words, edits.substitutions, edits.deletions, edits.insertions)


def _total(results: list[EditCounts]) -> EditCounts:
    return EditCounts(
        sum(item.reference_units for item in results),
        sum(item.substitutions for item in results),
        sum(item.deletions for item in results),
        sum(item.insertions for item in results),
    )


def score_bangla_transcript(
    reference: BanglaReference,
    segments: tuple[Segment, ...],
    *,
    samples: int,
    rate: int,
    transcript_complete: bool,
) -> BanglaScore:
    validate_bangla_reference(reference, samples)
    if rate not in (16000, 22050):
        raise ValidationError("Bangla timing requires an admitted original sample rate")

    speech = {
        index: [] for index, region in enumerate(reference.regions) if region.kind == "speech"
    }
    only_non_speech = all(region.kind == "non_speech" for region in reference.regions)
    scripts, untimed, unresolved, false, boundaries = [], [], [], [], []
    ambiguous = set()
    previous_end = timed = 0
    for index, segment in enumerate(segments):
        if not isinstance(segment.text, str) or not segment.text.strip() or "\x00" in segment.text:
            raise ValidationError("Bangla segments must contain valid worker text")
        scripts.append(_segment_script(segment.text))
        if segment.interval is None:
            untimed.append(index)
            if only_non_speech:
                false.append(index)
            else:
                unresolved.append(index)
                ambiguous.update(speech)
            continue
        start, end = segment.interval
        if (
            type(start) is not int
            or type(end) is not int
            or not previous_end <= start < end <= samples
        ):
            raise ValidationError("Bangla timing needs ordered original sample intervals")
        previous_end = end
        timed += end - start
        hits = [
            i
            for i, region in enumerate(reference.regions)
            if start < region.end and region.start < end
        ]
        if all(reference.regions[i].kind == "non_speech" for i in hits):
            false.append(index)
        elif len(hits) == 1 and hits[0] in speech:
            speech[hits[0]].append(index)
        else:
            unresolved.append(index)
            ambiguous.update(i for i in hits if i in speech)

    region_scores = []
    work_left = _MAX_EDIT_CELLS
    for region_index, matches in speech.items():
        region = reference.regions[region_index]
        resolution = reference.timestamp_resolution_ms
        if resolution is not None and len(matches) == 1 and region_index not in ambiguous:
            (segment_index,) = matches
            start, end = segments[segment_index].interval
            onset, offset = abs(start - region.start), abs(end - region.end)
            boundaries.append(
                BoundaryCheck(
                    region_index,
                    segment_index,
                    onset,
                    offset,
                    max(onset, offset) <= ceil(resolution * rate / 1000),
                )
            )
        reason = None
        if not transcript_complete:
            reason = "incomplete_transcript"
        elif rate != 16000:
            reason = "locator_control"
        elif region_index in ambiguous:
            reason = "unresolved_segment_attribution"
        if reason:
            region_scores.append(
                RegionScore(region_index, tuple(matches), unavailable_reason=reason)
            )
            continue
        result = " ".join(segments[i].text for i in matches)
        expected_text, observed_text = _literal_text(region.text), _literal_text(result)
        ref_chars, observed_chars = _characters(expected_text), _characters(observed_text)
        ref_words, observed_words = tuple(expected_text.split()), tuple(observed_text.split())
        work = len(ref_chars) * len(observed_chars) + len(ref_words) * len(observed_words)
        if work > work_left:
            region_scores.append(
                RegionScore(region_index, tuple(matches), unavailable_reason="scoring_work_limit")
            )
            continue
        work_left -= work
        critical = tuple(
            _literal_count(expected_text, phrase) == _literal_count(observed_text, phrase)
            for phrase in map(_literal_text, region.critical_phrases)
        )
        region_scores.append(
            RegionScore(
                region_index,
                tuple(matches),
                _edits(ref_chars, observed_chars),
                _edits(ref_words, observed_words),
                critical,
            )
        )

    reason = None
    if not transcript_complete:
        reason = "incomplete_transcript"
    elif rate != 16000 and speech:
        reason = "locator_control"
    elif any(region.kind == "uncertain" for region in reference.regions):
        reason = "uncertain_reference_scope"
    elif not speech:
        reason = "zero_denominator"
    else:
        reason = next(
            (item.unavailable_reason for item in region_scores if item.unavailable_reason), None
        )
    return BanglaScore(
        None if reason else _total([item.characters for item in region_scores]),
        None if reason else _total([item.words for item in region_scores]),
        reason,
        tuple(region_scores),
        tuple(scripts),
        tuple(false),
        sum(len(_characters(segments[i].text)) for i in false),
        tuple(unresolved),
        tuple(untimed),
        timed,
        tuple(boundaries),
    )
