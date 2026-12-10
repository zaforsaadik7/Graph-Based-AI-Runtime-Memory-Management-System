"""Bounded English word scoring on independently annotated audio fixtures."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from math import ceil
from typing import Literal
from unicodedata import normalize

from validate_m6_reference_dataset import ValidationError

# Preserve internal punctuation in contractions, decimal values, dates, and identifiers.
_WORD = re.compile(r"(?<!\w)[+-]?[^\W_]+(?:[.'/_:#@-][^\W_]+)*", re.UNICODE)
_TYPOGRAPHY = str.maketrans({"\u2018": "'", "\u2019": "'", "\u02bc": "'", "\u2212": "-"})
_MAX_REFERENCE_BYTES = 8192
_MAX_EDIT_CELLS = 4_000_000


@dataclass(frozen=True)
class ReferenceRegion:
    start: int
    end: int
    kind: Literal["speech", "non_speech", "uncertain"]
    text: str = ""


@dataclass(frozen=True)
class TranscriptReference:
    regions: tuple[ReferenceRegion, ...]
    critical_phrases: tuple[str, ...] = ()
    timestamp_resolution_ms: int | None = None


@dataclass(frozen=True)
class Segment:
    text: str
    interval: tuple[int, int] | None = None


@dataclass(frozen=True)
class WordEdits:
    reference_words: int
    substitutions: int = 0
    deletions: int = 0
    insertions: int = 0

    @property
    def rate(self) -> float | None:
        if self.reference_words:
            return (self.substitutions + self.deletions + self.insertions) / self.reference_words
        return None


@dataclass(frozen=True)
class BoundaryCheck:
    reference_index: int
    segment_index: int
    onset_error_samples: int
    offset_error_samples: int
    within_resolution: bool


@dataclass(frozen=True)
class TranscriptScore:
    edits: WordEdits | None
    unavailable_reason: str | None
    critical_phrase_matches: tuple[bool, ...] | None
    false_transcript_segments: tuple[int, ...]
    false_transcript_words: int
    timed_samples: int
    timed_speech_samples: int
    untimed_segments: int
    boundaries: tuple[BoundaryCheck, ...]


def tokenize(text: str) -> tuple[str, ...]:
    normalized = normalize("NFC", text).translate(_TYPOGRAPHY)
    return tuple(_WORD.findall(normalized.casefold()))


def reference_words(reference: TranscriptReference, samples: int) -> str:
    """Validate the complete original-sample partition and exact critical phrases."""
    cursor = 0
    chunks = []
    if len(reference.regions) > 1024 or len(reference.critical_phrases) > 64:
        raise ValidationError("English reference exceeds its annotation limits")
    resolution = reference.timestamp_resolution_ms
    if resolution is not None and (type(resolution) is not int or not 1 <= resolution <= 1000):
        raise ValidationError("English timestamp resolution must be between 1 and 1000 ms")
    for region in reference.regions:
        if (
            type(region.start) is not int
            or type(region.end) is not int
            or not cursor == region.start < region.end <= samples
            or region.kind not in ("speech", "non_speech", "uncertain")
            or not isinstance(region.text, str)
            or "\x00" in region.text
            or len(region.text) > _MAX_REFERENCE_BYTES
            or (region.kind == "speech" and not tokenize(region.text))
            or (region.kind != "speech" and region.text)
        ):
            raise ValidationError("English reference requires an ordered sample partition")
        if region.text:
            chunks.append(region.text)
        cursor = region.end
    if not cursor or cursor != samples:
        raise ValidationError("English reference must annotate the whole source clock")
    text = " ".join(chunks)
    try:
        if len(text.encode("utf-8")) > _MAX_REFERENCE_BYTES:
            raise ValidationError("English reference exceeds its text limit")
    except UnicodeError as exc:
        raise ValidationError("English reference text must encode as UTF-8") from exc
    literals = tuple(_critical_literal(phrase) for phrase in reference.critical_phrases)
    if len(set(literals)) != len(literals) or any(
        not any(_literal_count(chunk, literal) for chunk in chunks) for literal in literals
    ):
        raise ValidationError("Critical phrases must be unique and appear in the source reference")
    return text


def _literal_text(text: str) -> str:
    return " ".join(normalize("NFC", text).translate(_TYPOGRAPHY).split())


def _critical_literal(phrase: str) -> str:
    if not isinstance(phrase, str) or len(phrase) > 256 or not tokenize(phrase):
        raise ValidationError("A critical phrase requires bounded reference words")
    return _literal_text(phrase)


def _literal_count(text: str, literal: str) -> int:
    # Preserve symbols and prevent matches inside a longer identifier or number.
    pattern = rf"(?<![\w+#@%$-])(?<!\w[./':]){re.escape(literal)}(?![\w+#@%$-])(?![./':]\w)"
    return len(re.findall(pattern, _literal_text(text)))


def word_edits(expected: tuple[str, ...], observed: tuple[str, ...]) -> WordEdits:
    """Minimize edits, preserve exact matches on ties, then prefer diagonal/deletion/insertion."""
    if not expected or not observed:
        return WordEdits(len(expected), deletions=len(expected), insertions=len(observed))
    if len(expected) * len(observed) > _MAX_EDIT_CELLS:
        raise ValidationError("English word alignment exceeds its work limit")
    previous = [(index, 0, 0, index) for index in range(len(observed) + 1)]
    for row, reference in enumerate(expected, 1):
        current = [(row, 0, row, 0)]
        for column, hypothesis in enumerate(observed, 1):
            cost, substitutions, deletions, insertions = previous[column - 1]
            changed = int(reference != hypothesis)
            diagonal = (cost + changed, substitutions + changed, deletions, insertions)
            cost, substitutions, deletions, insertions = previous[column]
            deletion = (cost + 1, substitutions, deletions + 1, insertions)
            cost, substitutions, deletions, insertions = current[-1]
            insertion = (cost + 1, substitutions, deletions, insertions + 1)
            current.append(min(diagonal, deletion, insertion, key=lambda counts: counts[:2]))
        previous = current
    _, substitutions, deletions, insertions = previous[-1]
    return WordEdits(len(expected), substitutions, deletions, insertions)


def score_transcript(
    reference: TranscriptReference,
    segments: tuple[Segment, ...],
    *,
    samples: int,
    rate: int,
    transcript_complete: bool,
) -> TranscriptScore:
    expected = reference_words(reference, samples)
    if rate not in (16000, 22050):
        raise ValidationError("English timing requires an admitted original sample rate")
    clean = all(region.kind != "uncertain" for region in reference.regions)
    silence = all(region.kind == "non_speech" for region in reference.regions)
    matched = Counter()
    candidates = []
    false = []
    previous_end = timed = speech_coverage = untimed = 0
    for index, segment in enumerate(segments):
        if not isinstance(segment.text, str) or not segment.text.strip() or "\x00" in segment.text:
            raise ValidationError("English segments must contain valid worker text")
        if silence:
            false.append(index)
        if segment.interval is None:
            untimed += 1
            continue
        start, end = segment.interval
        if (
            type(start) is not int
            or type(end) is not int
            or not previous_end <= start < end <= samples
        ):
            raise ValidationError("English timing needs ordered original sample intervals")
        previous_end = end
        timed += end - start
        hits = []
        ambiguous = False
        for ref_index, region in enumerate(reference.regions):
            overlap = min(end, region.end) - max(start, region.start)
            if overlap <= 0:
                continue
            if region.kind == "speech":
                hits.append(ref_index)
                matched[ref_index] += 1
                speech_coverage += overlap
            elif region.kind == "uncertain":
                ambiguous = True
            elif (
                region.kind == "non_speech"
                and not silence
                and start >= region.start
                and end <= region.end
            ):
                false.append(index)
        if len(hits) == 1 and not ambiguous:
            candidates.append((index, hits[0], start, end))
    boundaries = []
    if (resolution := reference.timestamp_resolution_ms) is not None:
        tolerance = ceil(resolution * rate / 1000)
        for index, ref_index, start, end in candidates:
            if matched[ref_index] != 1:
                continue
            region = reference.regions[ref_index]
            onset, offset = abs(start - region.start), abs(end - region.end)
            boundaries.append(
                BoundaryCheck(ref_index, index, onset, offset, max(onset, offset) <= tolerance)
            )
    edits = critical = None
    reason = None
    if not transcript_complete:
        reason = "incomplete_transcript"
    elif rate != 16000:
        reason = "locator_control"
    elif not clean:
        reason = "uncertain_reference_scope"
    elif silence:
        reason = "zero_denominator"
    else:
        hypothesis = " ".join(segment.text for segment in segments)
        try:
            edits = word_edits(tokenize(expected), tokenize(hypothesis))
        except ValidationError:
            reason = "scoring_work_limit"
        critical = tuple(
            sum(_literal_count(region.text, phrase) for region in reference.regions)
            == _literal_count(hypothesis, phrase)
            for phrase in map(_critical_literal, reference.critical_phrases)
        )
    false_words = sum(len(tokenize(segments[index].text)) for index in false)
    return TranscriptScore(
        edits,
        reason,
        critical,
        tuple(false),
        false_words,
        timed,
        speech_coverage,
        untimed,
        tuple(boundaries),
    )
