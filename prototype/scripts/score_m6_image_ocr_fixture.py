"""Score independently authored OCR regions after validating the source frame."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
from math import isfinite
from typing import Literal
from unicodedata import normalize

from score_m6_pdf_fixture import Edits, PdfScoringLimit, character_edits, normalize_pdf_text
from validate_m6_reference_dataset import ValidationError

Rect = tuple[float, float, float, float]
Polygon = tuple[tuple[float, float], ...]
_OVERLAP = Fraction(1, 2)
_IOU_SCALE = 10**9
_LINE_LIMIT = 32
_TEXT_LIMIT = 8192


@dataclass(frozen=True)
class ReferenceRegion:
    region_id: str
    rectangle: Rect
    state: Literal["text", "blank", "unscorable"]
    text: str = ""
    critical_literals: tuple[str, ...] = ()


@dataclass(frozen=True)
class ImageOcrReference:
    width: int
    height: int
    orientation: int
    rendition: str
    regions: tuple[ReferenceRegion, ...]
    complete: bool = True

    def validate(self) -> None:
        if (
            any(type(value) is not int or value < 1 for value in (self.width, self.height))
            or type(self.orientation) is not int
            or not 1 <= self.orientation <= 8
        ):
            raise ValidationError("Invalid image OCR reference frame or scope")
        validate_regions(self.rendition, self.regions, self.complete)


def validate_regions(rendition: str, regions: tuple[ReferenceRegion, ...], complete: bool) -> None:
    if (
        not isinstance(rendition, str)
        or not rendition.strip()
        or type(complete) is not bool
        or not 1 <= len(regions) <= _LINE_LIMIT
    ):
        raise ValidationError("Invalid OCR reference region scope")
    ids = set()
    lengths = 0
    for region in regions:
        _rectangle(region.rectangle)
        if (
            not isinstance(region.region_id, str)
            or not region.region_id.strip()
            or region.region_id in ids
            or region.state not in ("text", "blank", "unscorable")
            or not isinstance(region.text, str)
            or "\x00" in region.text
            or len(region.text) > _TEXT_LIMIT
            or len(region.critical_literals) > 32
            or (region.state == "text" and not normalize_pdf_text(region.text))
            or (region.state != "text" and (region.text or region.critical_literals))
        ):
            raise ValidationError("Invalid image OCR reference region")
        ids.add(region.region_id)
        lengths += len(region.text)
        literals = tuple(_literal(phrase) for phrase in region.critical_literals)
        if len(set(literals)) != len(literals) or any(
            not _count_literal(region.text, phrase) for phrase in literals
        ):
            raise ValidationError("Critical literals must appear in their source region")
    if lengths > _TEXT_LIMIT:
        raise ValidationError("Image OCR reference exceeds its text limit")
    # The source annotation cannot mark a part of reviewed text as excluded.
    visible = tuple(region for region in regions if region.state == "text")
    other = tuple(region for region in regions if region.state != "text")
    if any(
        _intersection(_rectangle(a.rectangle), _rectangle(b.rectangle))
        for a in visible
        for b in other
    ):
        raise ValidationError("Verified text cannot overlap a blank or unscorable reference")


@dataclass(frozen=True)
class RecognizedLine:
    rectangle: Rect
    text: str
    confidence: float
    polygon: Polygon | None = None


@dataclass(frozen=True)
class RegionMatch:
    region_id: str
    line_index: int
    iou: float
    critical_matches: tuple[bool, ...] | None


@dataclass(frozen=True)
class ImageOcrScore:
    edits: Edits | None
    reference_characters: int
    unavailable_reason: str | None
    matches: tuple[RegionMatch, ...] = ()
    missing_region_ids: tuple[str, ...] = ()
    extra_line_indices: tuple[int, ...] = ()
    excluded_line_indices: tuple[int, ...] = ()
    uncertain_line_indices: tuple[int, ...] = ()
    ambiguous_region_ids: tuple[str, ...] = ()
    split_region_ids: tuple[str, ...] = ()
    merged_line_indices: tuple[int, ...] = ()
    false_text_on_blank: tuple[int, ...] = ()
    low_confidence_line_indices: tuple[int, ...] = ()
    region_counts: tuple[int, int, int] | None = None
    blank_overlap_line_indices: tuple[int, ...] = ()

    @property
    def character_error_rate(self) -> float | None:
        if self.edits is not None and self.reference_characters:
            return self.edits.total / self.reference_characters
        return None

    @property
    def region_precision(self) -> float | None:
        if self.region_counts is not None:
            matched, extra, _ = self.region_counts
            if matched + extra:
                return matched / (matched + extra)
        return None

    @property
    def region_recall(self) -> float | None:
        if self.region_counts is not None:
            matched, _, missing = self.region_counts
            if matched + missing:
                return matched / (matched + missing)
        return None


def _rectangle(box: Rect) -> tuple[Fraction, ...]:
    if len(box) != 4 or any(
        type(value) not in (int, float) or not isfinite(value) for value in box
    ):
        raise ValidationError("OCR rectangles require four finite coordinates")
    x0, y0, x1, y1 = box
    if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
        raise ValidationError("OCR rectangle is outside the normalized stored-image frame")
    return tuple(Fraction(str(value)) for value in box)


def _intersection(a, b) -> Fraction:
    width = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    height = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    return width * height


def _contains(outer, inner) -> bool:
    return (
        outer[0] <= inner[0] < inner[2] <= outer[2] and outer[1] <= inner[1] < inner[3] <= outer[3]
    )


def _rect_area(box) -> Fraction:
    return (box[2] - box[0]) * (box[3] - box[1])


def _polygon_area(points) -> Fraction:
    if len(points) < 3:
        return Fraction(0)
    return (
        abs(
            sum(
                a[0] * b[1] - a[1] * b[0]
                for a, b in zip(points, (*points[1:], points[0]), strict=True)
            )
        )
        / 2
    )


def _polygon(points: Polygon | None, box):
    if points is None:
        x0, y0, x1, y1 = box
        return ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
    if len(points) != 4 or any(len(point) != 2 for point in points):
        raise ValidationError("OCR polygon must have four coordinate pairs")
    if any(
        type(value) not in (int, float) or not isfinite(value)
        for point in points
        for value in point
    ):
        raise ValidationError("OCR polygon coordinates must be finite numbers")
    converted = tuple(tuple(Fraction(str(value)) for value in point) for point in points)
    xs, ys = zip(*converted, strict=True)
    if (min(xs), min(ys), max(xs), max(ys)) != box:
        raise ValidationError("OCR polygon and enclosing rectangle disagree")
    turns = []
    for a, b, c in zip(
        converted, (*converted[1:], converted[0]), (*converted[2:], *converted[:2]), strict=True
    ):
        turns.append((b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0]))
    if not (all(turn > 0 for turn in turns) or all(turn < 0 for turn in turns)):
        raise ValidationError("OCR polygon must be convex and have positive area")
    return converted


def _clip_area(points, box) -> Fraction:
    """Clip the detected polygon to each edge of the reviewed rectangle."""
    for axis, bound, sign in ((0, box[0], 1), (1, box[1], 1), (0, box[2], -1), (1, box[3], -1)):
        if not points:
            return Fraction(0)
        clipped = []
        previous = points[-1]
        previous_inside = sign * (previous[axis] - bound) >= 0
        for current in points:
            inside = sign * (current[axis] - bound) >= 0
            if inside != previous_inside:
                fraction = (bound - previous[axis]) / (current[axis] - previous[axis])
                clipped.append(
                    tuple(a + (b - a) * fraction for a, b in zip(previous, current, strict=True))
                )
            if inside:
                clipped.append(current)
            previous, previous_inside = current, inside
        points = clipped
    return _polygon_area(points)


def _literal(phrase: str) -> str:
    if not isinstance(phrase, str) or not phrase or phrase != phrase.strip() or len(phrase) > 256:
        raise ValidationError("OCR critical literals must be bounded exact strings")
    return normalize("NFC", phrase)


def _count_literal(text: str, phrase: str) -> int:
    text = normalize("NFC", text)
    symbols = "_-/.'+#@:%$"

    def joined(left: str, right: str) -> bool:
        return (left.isalnum() and right.isalnum()) or left in symbols or right in symbols

    count = 0
    start = text.find(phrase)
    while start != -1:
        end = start + len(phrase)
        left = start > 0 and not text[start - 1].isspace() and joined(text[start - 1], phrase[0])
        right = end < len(text) and (
            text[end].isalnum()
            or text[end] in "_-/#@%$+"
            or (text[end] in ".':" and end + 1 < len(text) and text[end + 1].isalnum())
        )
        if not (left or right):
            count += 1
        start = text.find(phrase, start + 1)
    return count


def _maximum_assignment(weights: list[list[int]], excluded: tuple[int, int] | None = None):
    """Hungarian assignment with zero-weight padding and stable row/column ordering."""
    size = len(weights)
    row_prices = [0] * (size + 1)
    column_prices = [0] * (size + 1)
    row_for_column = [0] * (size + 1)
    predecessor = [0] * (size + 1)
    for row in range(1, size + 1):
        row_for_column[0] = row
        used = [False] * (size + 1)
        slack = [float("inf")] * (size + 1)
        current = 0
        while True:
            used[current] = True
            active = row_for_column[current]
            change = float("inf")
            next_column = 0
            for col in range(1, size + 1):
                if used[col]:
                    continue
                edge = (active - 1, col - 1)
                weight = 0 if edge == excluded else weights[edge[0]][edge[1]]
                cost = -weight - row_prices[active] - column_prices[col]
                if cost < slack[col]:
                    slack[col], predecessor[col] = cost, current
                if slack[col] < change:
                    change, next_column = slack[col], col
            for col in range(size + 1):
                if used[col]:
                    row_prices[row_for_column[col]] += change
                    column_prices[col] -= change
                else:
                    slack[col] -= change
            current = next_column
            if not row_for_column[current]:
                break
        while current:
            previous = predecessor[current]
            row_for_column[current] = row_for_column[previous]
            current = previous
    matches = tuple(
        sorted(
            (row_for_column[col] - 1, col - 1)
            for col in range(1, size + 1)
            if (row_for_column[col] - 1, col - 1) != excluded
            and weights[row_for_column[col] - 1][col - 1]
        )
    )
    return sum(weights[row][col] for row, col in matches), matches


def score_image_ocr(
    reference: ImageOcrReference,
    lines: tuple[RecognizedLine, ...],
    *,
    evaluated: bool,
) -> ImageOcrScore:
    reference.validate()
    return _score_regions(
        reference.regions, lines, complete=reference.complete, evaluated=evaluated
    )


def score_ocr_regions(
    rendition: str,
    regions: tuple[ReferenceRegion, ...],
    lines: tuple[RecognizedLine, ...],
    *,
    complete: bool,
    evaluated: bool,
) -> ImageOcrScore:
    validate_regions(rendition, regions, complete)
    return _score_regions(regions, lines, complete=complete, evaluated=evaluated)


def _score_regions(
    reviewed: tuple[ReferenceRegion, ...],
    lines: tuple[RecognizedLine, ...],
    *,
    complete: bool,
    evaluated: bool,
) -> ImageOcrScore:
    regions = tuple(region for region in reviewed if region.state == "text")
    originals = tuple(normalize_pdf_text(region.text) for region in regions)
    total_chars = sum(map(len, originals))
    if len(lines) > _LINE_LIMIT:
        return ImageOcrScore(None, total_chars, "scoring_work_limit")
    boxes = tuple(_rectangle(line.rectangle) for line in lines)
    for line in lines:
        if (
            not isinstance(line.text, str)
            or not normalize_pdf_text(line.text)
            or "\x00" in line.text
            or type(line.confidence) not in (int, float)
            or not 0 <= line.confidence <= 1
        ):
            raise ValidationError("OCR lines require text and valid confidence")
    if sum(len(line.text) for line in lines) > _TEXT_LIMIT:
        return ImageOcrScore(None, total_chars, "scoring_work_limit")
    polygons = tuple(_polygon(line.polygon, box) for line, box in zip(lines, boxes, strict=True))
    areas = tuple(_polygon_area(points) for points in polygons)
    low_confidence = tuple(index for index, line in enumerate(lines) if line.confidence < 0.85)
    ignored = tuple(
        _rectangle(region.rectangle) for region in reviewed if region.state == "unscorable"
    )
    blanks = tuple(_rectangle(region.rectangle) for region in reviewed if region.state == "blank")
    excluded = tuple(
        index for index, box in enumerate(boxes) if any(_contains(mask, box) for mask in ignored)
    )
    uncertain = tuple(
        index
        for index, points in enumerate(polygons)
        if index not in excluded and any(_clip_area(points, mask) for mask in ignored)
    )
    blank_coverage = tuple(
        max((_clip_area(points, mask) for mask in blanks), default=Fraction(0)) / areas[index]
        for index, points in enumerate(polygons)
    )
    included = tuple(
        index for index in range(len(lines)) if index not in excluded and index not in uncertain
    )
    size = max(len(regions), len(included))
    weights = [[0] * size for _ in range(size)]
    overlap = {}
    split, merged = Counter(), Counter()
    for row, region in enumerate(regions):
        box = _rectangle(region.rectangle)
        for col, index in enumerate(included):
            intersection, ref_area, pred_area = (
                _clip_area(polygons[index], box),
                _rect_area(box),
                areas[index],
            )
            iou = intersection / (ref_area + pred_area - intersection)
            if iou >= _OVERLAP:
                overlap[row, col] = iou
                weights[row][col] = (size + 1) * _IOU_SCALE + round(iou * _IOU_SCALE)
            # The directional overlap signals split/merge even below the assignment threshold.
            if intersection / pred_area >= _OVERLAP:
                split[row] += 1
            if intersection / ref_area >= _OVERLAP:
                merged[index] += 1
    optimum, pairs = _maximum_assignment(weights)
    ambiguous = {
        row for row, col in pairs if _maximum_assignment(weights, excluded=(row, col))[0] == optimum
    }
    matched_rows, matched_cols = {row for row, _ in pairs}, {col for _, col in pairs}
    missing = tuple(row for row in range(len(regions)) if row not in matched_rows)
    extra = tuple(included[col] for col in range(len(included)) if col not in matched_cols)
    matches = tuple(
        RegionMatch(
            regions[row].region_id,
            included[col],
            float(overlap[row, col]),
            None
            if row in ambiguous
            else tuple(
                _count_literal(regions[row].text, literal)
                == _count_literal(lines[included[col]].text, literal)
                for literal in map(_literal, regions[row].critical_literals)
            ),
        )
        for row, col in pairs
    )
    # A line matched to real text can spill over a blank area, but this does not
    # establish a false transcript. For unmatched lines require at least half
    # the detected area to lie inside a verified blank region.
    blank_outputs = tuple(index for index in extra if blank_coverage[index] >= _OVERLAP)
    edits = None
    reason = None
    if not evaluated:
        reason = "incomplete_evaluation"
    elif not complete:
        reason = "incomplete_reference"
    elif uncertain:
        reason = "uncertain_prediction_scope"
    elif ambiguous:
        reason = "ambiguous_region_assignment"
    elif not total_chars:
        reason = "zero_denominator"
    else:
        try:
            results = [
                character_edits(originals[row], normalize_pdf_text(lines[included[col]].text))
                for row, col in pairs
            ]
            edits = Edits(
                sum(outcome.substitutions for outcome in results),
                sum(outcome.deletions for outcome in results)
                + sum(len(originals[row]) for row in missing),
                sum(outcome.insertions for outcome in results)
                + sum(len(normalize_pdf_text(lines[index].text)) for index in extra),
            )
        except PdfScoringLimit:
            reason = "scoring_work_limit"
    counts = (
        (len(pairs), len(extra), len(missing)) if evaluated and complete and not uncertain else None
    )
    return ImageOcrScore(
        edits,
        total_chars,
        reason,
        matches,
        tuple(regions[row].region_id for row in missing),
        extra,
        excluded,
        uncertain,
        tuple(regions[row].region_id for row in sorted(ambiguous)),
        tuple(regions[row].region_id for row, count in split.items() if count > 1),
        tuple(index for index, count in merged.items() if count > 1),
        blank_outputs,
        low_confidence,
        counts,
        tuple(index for index, coverage in enumerate(blank_coverage) if coverage),
    )
