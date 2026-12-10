"""Score independently labeled, selectable text on small authored PDF pages."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Literal

from score_m6_json_fixture import _validate_fixture
from validate_m6_reference_dataset import ValidationError

PDF_ENGINEERING_PROTOCOL = "m6-r3.2-embedded-pdf-engineering.v1"
PDF_MEDIA_TYPE = "application/pdf"
PAGE_WIDTH, PAGE_HEIGHT = 612, 720
MAX_PAGES = 8
_MAX_PDF_BYTES = 128 * 1024
_MAX_LINES, _MAX_LINE_LENGTH = 40, 45
_MAX_OBSERVED_CHARACTERS = 4096
_MAX_EDIT_CELLS = _MAX_LINES * (_MAX_LINE_LENGTH + 1) * _MAX_OBSERVED_CHARACTERS
PageStatus = Literal["text", "no_text", "complete", "partial", "blank", "skipped"]
ScoreStatus = Literal[
    "complete",
    "partial",
    "page_cap",
    "output_cap",
    "failed",
    "timeout",
    "invalid_reply",
    "other_route",
    "deployment_ineligible",
    "evaluator_limit",
]


class PdfScoringLimit(ValidationError):
    """An observation exceeds the engineering evaluator's bounds."""


@dataclass(frozen=True)
class PageReference:
    exact_text: str
    text: str
    critical_literals: tuple[tuple[str, int], ...]
    order_markers: tuple[str, ...]


@dataclass(frozen=True)
class PreparedPdfFixture:
    source_sha256: str
    pages: tuple[PageReference, ...]

    @property
    def eligible_pages(self) -> int:
        return sum(bool(page.text) for page in self.pages)

    @property
    def reference_characters(self) -> int:
        return sum(len(page.text) for page in self.pages)


@dataclass(frozen=True)
class Fragment:
    text: str
    locator: Literal["word_box", "element_box", "page_only"]


@dataclass(frozen=True)
class PageObservation:
    fragments: tuple[Fragment, ...] = ()
    status: PageStatus | None = None
    warning: str | None = None


@dataclass(frozen=True)
class Edits:
    substitutions: int = 0
    deletions: int = 0
    insertions: int = 0

    @property
    def total(self) -> int:
        return self.substitutions + self.deletions + self.insertions


@dataclass(frozen=True)
class CriticalLiteralOutcome:
    text: str
    expected: int
    observed: int


@dataclass(frozen=True)
class PageOutcome:
    page_number: int
    reference_characters: int
    observed_characters: int
    status: PageStatus | None
    edits: Edits | None
    unexpected_blank_characters: int
    critical_literals: tuple[CriticalLiteralOutcome, ...]
    order: Literal["exact", "changed", "ambiguous", "missing"] | None
    fragment_locators: tuple[Literal["word_box", "element_box", "page_only"], ...]
    warning: str | None = None


@dataclass(frozen=True)
class PdfFixtureScore:
    observed_status: ScoreStatus
    eligible_pages: int
    reference_characters: int
    pages: tuple[PageOutcome, ...] | None = None
    evaluator_issue: str | None = None
    evidence_grade: Literal["engineering_fixture"] = field(
        default="engineering_fixture", init=False
    )
    publishable: Literal[False] = field(default=False, init=False)

    @property
    def character_error_rate(self) -> float | None:
        denominator = self.reference_characters
        if not denominator or self.pages is None:
            return None
        return sum(page.edits.total for page in self.pages if page.edits is not None) / denominator


def authored_pdf(page_texts: tuple[str, ...]) -> bytes:
    """Render the engineering fixture recipe, with no resources beyond a standard font."""
    if not 0 < len(page_texts) <= MAX_PAGES:
        raise ValidationError("PDF engineering fixtures need one to eight authored pages")
    font = len(page_texts) * 2 + 3
    kids = " ".join(f"{3 + 2 * index} 0 R" for index in range(len(page_texts)))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {len(page_texts)} >>".encode(),
    ]
    for index, text in enumerate(page_texts):
        lines = text.split("\n") if text else []
        if len(lines) > _MAX_LINES or any(
            not line.strip()
            or len(line) > _MAX_LINE_LENGTH
            or not all(char.isprintable() for char in line)
            for line in lines
        ):
            raise ValidationError(
                "PDF fixture text must use short visible lines or a genuinely blank page"
            )
        try:
            encoded = [
                line.encode("cp1252")
                .replace(b"\\", b"\\\\")
                .replace(b"(", b"\\(")
                .replace(b")", b"\\)")
                for line in lines
            ]
        except UnicodeEncodeError as error:
            raise ValidationError("The authored PDF recipe supports WinAnsi text") from error
        content = b"\n".join(
            b"BT /F1 12 Tf 36 " + str(680 - 15 * row).encode() + b" Td (" + line + b") Tj ET"
            for row, line in enumerate(encoded)
        )
        objects.append(
            (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE_WIDTH} {PAGE_HEIGHT}] "
                f"/Resources << /Font << /F1 {font} 0 R >> >> /Contents {4 + index * 2} 0 R >>"
            ).encode()
        )
        objects.append(
            f"<< /Length {len(content)} >>\nstream\n".encode() + content + b"\nendstream"
        )
    objects.append(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    )
    data = bytearray(b"%PDF-1.7\n")
    offsets = []
    for index, value in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f"{index} 0 obj\n".encode() + value + b"\nendobj\n")
    xref = len(data)
    data.extend(f"xref\n0 {len(offsets) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        data.extend(f"{offset:010} 00000 n \n".encode())
    data.extend(
        f"trailer\n<< /Root 1 0 R /Size {len(offsets) + 1} >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(data)


def normalize_pdf_text(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split())


def _matches(text: str, literal: str) -> tuple[int, ...]:
    return tuple(
        match.start()
        for match in re.finditer(r"(?<![\w-])" + re.escape(literal) + r"(?![\w-])", text)
    )


def _overlapping_markers(spans: list[tuple[int, int]]) -> bool:
    ordered = sorted(spans)
    return any(first[1] > second[0] for first, second in zip(ordered, ordered[1:], strict=False))


def _page_reference(unit: dict[str, Any], number: int) -> PageReference:
    if (
        unit["unit_type"] != "page"
        or unit["ordinal"] != number - 1
        or not unit.get("verifiable", True)
        or "locator" in unit
        or len(unit["segments"]) != 1
    ):
        raise ValidationError("PDF references need one verified unit per physical page")
    (segment,) = unit["segments"]
    exact_text = segment.get("exact_text")
    locator = segment.get("locator", {})
    if (
        not isinstance(exact_text, str)
        or segment["segment_type"] != "pdf_page_text"
        or segment["ordinal"] != 0
        or segment["verification_status"] != "verified"
        or segment["expected_route_status"] != ("returned" if exact_text else "omitted_by_contract")
        or locator != {"scheme": "page", "page_number": number}
        or segment.get("normalized_text") is not None
    ):
        raise ValidationError(
            "PDF reference text or location is inconsistent with its original page"
        )
    structure = segment.get("structure", {})
    text = normalize_pdf_text(exact_text)
    literals, order = structure.get("critical_literals", {}), structure.get("order_markers", [])
    if (
        structure.keys()
        - {"width_points", "height_points", "blank", "critical_literals", "order_markers"}
        or structure.get("width_points") != PAGE_WIDTH
        or structure.get("height_points") != PAGE_HEIGHT
        or structure.get("blank") is not (not exact_text)
        or not isinstance(literals, dict)
        or not isinstance(order, list)
        or any(
            not literal
            or normalize_pdf_text(literal) != literal
            or type(count) is not int
            or count < 1
            or len(_matches(text, literal)) != count
            for literal, count in literals.items()
        )
        or any(
            not isinstance(marker, str) or not marker or normalize_pdf_text(marker) != marker
            for marker in order
        )
    ):
        raise ValidationError(
            "PDF reference geometry, blank status, or literal labels disagree with source"
        )
    order_positions = [_matches(text, marker) for marker in order]
    if len(set(order)) != len(order) or any(len(places) != 1 for places in order_positions):
        raise ValidationError("PDF order markers must occur uniquely in original order")
    spans = [
        (places[0], places[0] + len(marker))
        for places, marker in zip(order_positions, order, strict=True)
    ]
    if spans != sorted(spans) or _overlapping_markers(spans):
        raise ValidationError(
            "PDF order markers must have distinct nonoverlapping source positions"
        )
    return PageReference(exact_text, text, tuple(literals.items()), tuple(order))


def prepare_pdf_fixture(
    data: bytes, source: dict[str, Any], reference: dict[str, Any]
) -> PreparedPdfFixture:
    if not isinstance(data, bytes) or len(data) > _MAX_PDF_BYTES:
        raise ValidationError("PDF engineering fixtures need bounded immutable bytes")
    _validate_fixture(
        data,
        source,
        reference,
        input_family="pdf",
        subtype="born_digital_pdf",
        media_types=(PDF_MEDIA_TYPE,),
        protocol=PDF_ENGINEERING_PROTOCOL,
    )
    units = reference["units"]
    if (
        reference["evaluation"]["expected_support_status"] != "supported"
        or reference.get("ambiguities")
        or not 0 < len(units) <= MAX_PAGES
        or len({unit["unit_id"] for unit in units}) != len(units)
    ):
        raise ValidationError("Expected a complete PDF engineering reference inventory")
    pages = tuple(_page_reference(unit, number) for number, unit in enumerate(units, 1))
    if len({unit["segments"][0]["segment_id"] for unit in units}) != len(
        units
    ) or data != authored_pdf(tuple(page.exact_text for page in pages)):
        raise ValidationError(
            "PDF source bytes disagree with the independently authored page recipe"
        )
    return PreparedPdfFixture(source["sha256"].lower(), pages)


def character_edits(expected: str, observed: str) -> Edits:
    """Minimum edits; ties prefer diagonal, then deletion, then insertion at each cell."""
    prefix = 0
    while prefix < min(len(expected), len(observed)) and expected[prefix] == observed[prefix]:
        prefix += 1
    expected, observed = expected[prefix:], observed[prefix:]
    suffix = 0
    while (
        suffix < min(len(expected), len(observed))
        and expected[-suffix - 1] == observed[-suffix - 1]
    ):
        suffix += 1
    if suffix:
        expected, observed = expected[:-suffix], observed[:-suffix]
    if not expected or not observed:
        return Edits(deletions=len(expected), insertions=len(observed))
    if len(expected) * len(observed) > _MAX_EDIT_CELLS:
        raise PdfScoringLimit("PDF engineering character alignment exceeds its work limit")
    previous = [(column, 0, 0, column) for column in range(len(observed) + 1)]
    for row, original in enumerate(expected, 1):
        current = [(row, 0, row, 0)]
        for column, actual in enumerate(observed, 1):
            d, s, r, i = previous[column - 1]
            mismatch = int(original != actual)
            diagonal = (d + mismatch, s + mismatch, r, i)
            d, s, r, i = previous[column]
            deletion = (d + 1, s, r + 1, i)
            d, s, r, i = current[-1]
            insertion = (d + 1, s, r, i + 1)
            current.append(min(diagonal, deletion, insertion, key=lambda entry: entry[0]))
        previous = current
    _, substitutions, deletions, insertions = previous[-1]
    return Edits(substitutions, deletions, insertions)


def _order(
    text: str, markers: tuple[str, ...]
) -> Literal["exact", "changed", "ambiguous", "missing"] | None:
    if len(markers) < 2:
        return None
    occurrences = [_matches(text, marker) for marker in markers]
    if any(not matches for matches in occurrences):
        return "missing"
    if any(len(matches) > 1 for matches in occurrences):
        return "ambiguous"
    spans = [
        (places[0], places[0] + len(marker))
        for places, marker in zip(occurrences, markers, strict=True)
    ]
    if _overlapping_markers(spans):
        return "ambiguous"
    return "exact" if spans == sorted(spans) else "changed"


def score_pdf_pages(
    fixture: PreparedPdfFixture, status: ScoreStatus, observed: tuple[PageObservation, ...]
) -> PdfFixtureScore:
    if status not in {"complete", "partial", "page_cap", "output_cap"} or len(observed) != len(
        fixture.pages
    ):
        raise ValidationError(
            "PDF scoring requires evidenced observations for the frozen page inventory"
        )
    results = []
    for number, (expected, actual) in enumerate(zip(fixture.pages, observed, strict=True), 1):
        text = normalize_pdf_text(" ".join(fragment.text for fragment in actual.fragments))
        if len(text) > _MAX_OBSERVED_CHARACTERS:
            raise PdfScoringLimit("PDF page output exceeds the engineering text limit")
        results.append(
            PageOutcome(
                number,
                len(expected.text),
                len(text),
                actual.status,
                character_edits(expected.text, text) if expected.text else None,
                0 if expected.text else len(text),
                tuple(
                    CriticalLiteralOutcome(literal, count, len(_matches(text, literal)))
                    for literal, count in expected.critical_literals
                ),
                _order(text, expected.order_markers),
                tuple(fragment.locator for fragment in actual.fragments),
                actual.warning,
            )
        )
    return PdfFixtureScore(
        status, fixture.eligible_pages, fixture.reference_characters, tuple(results)
    )
