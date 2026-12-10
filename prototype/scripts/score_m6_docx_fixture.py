"""Verify and score authored Word body paragraphs and native table rows."""

from __future__ import annotations

import zipfile
import zlib
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from io import BytesIO
from typing import Any, Literal
from xml.etree.ElementTree import Element, ParseError

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException
from score_m6_json_fixture import _validate_fixture
from validate_m6_reference_dataset import ValidationError

from memory_service.core.parsing.document_adapters import _validate_office_container
from memory_service.core.parsing.models import ParserLimits

DOCX_PROTOCOL = "m6-r3.2-docx-body-engineering.v1"
DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_MAIN_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
_MAIN_PART = "word/document.xml"
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE_R = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_TYPES = "{http://schemas.openxmlformats.org/package/2006/content-types}"
_INLINE = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}inline"
_PICTURE = "{http://schemas.openxmlformats.org/drawingml/2006/picture}pic"
_BLIP = "{http://schemas.openxmlformats.org/drawingml/2006/main}blip"
_IGNORED_PARTS = {
    "header": "header",
    "footer": "footer",
    "footnotes": "footnote",
    "endnotes": "endnote",
    "comments": "comment",
}
_UNSUPPORTED_ELEMENTS = {
    f"{_W}{tag}"
    for tag in (
        "gridSpan",
        "vMerge",
        "hMerge",
        "gridBefore",
        "gridAfter",
        "ins",
        "del",
        "moveFrom",
        "moveTo",
        "rPrChange",
        "pPrChange",
        "tblPrChange",
        "tblGridChange",
        "trPrChange",
        "tcPrChange",
        "sectPrChange",
        "cellIns",
        "cellDel",
        "cellMerge",
        "fldSimple",
        "fldChar",
        "instrText",
        "sdt",
        "altChunk",
        "txbxContent",
        "vanish",
        "webHidden",
        "numPr",
    )
}
_NOTE_ANCHORS = {
    f"{_W}{tag}"
    for tag in (
        "footnoteReference",
        "endnoteReference",
        "commentRangeStart",
        "commentRangeEnd",
        "commentReference",
    )
}
_MAX_PACKAGE_BYTES = 4 * 1024 * 1024
_MAX_XML_BYTES = 512 * 1024
_MAX_BODY_UNITS = 512
_PACKAGE_LIMITS = ParserLimits(max_archive_members=128, max_expanded_bytes=16 * 1024 * 1024)

UnitKind = Literal["docx_paragraph", "docx_table_row"]
UnitKey = tuple[UnitKind, tuple[int, ...]]
Content = str | tuple[str, ...]
Status = Literal[
    "complete", "expected_partial", "capped", "invalid_reply", "other_route", "timeout", "failed"
]
ScoredStatus = Literal["complete", "expected_partial", "capped"]
UnitStatus = Literal["exact", "changed", "missing"]


class UnsupportedDocxProfile(ValidationError):
    """The original document falls outside the authored body-fixture profile."""


@dataclass(frozen=True)
class DocxUnit:
    key: UnitKey
    body_index: int
    content: Content

    def coordinates(self) -> dict[str, int]:
        kind, indices = self.key
        coords = {"body_order_index": self.body_index}
        if kind == "docx_paragraph":
            coords["paragraph_index"] = indices[0]
        else:
            coords["table_index"], coords["row_index"] = indices
        return coords


@dataclass(frozen=True)
class PreparedDocxFixture:
    source_sha256: str
    units: tuple[DocxUnit, ...]
    body_kinds: tuple[str, ...]
    omissions: tuple[str, ...]


@dataclass(frozen=True)
class UnitOutcome:
    key: UnitKey
    status: UnitStatus
    location_match: bool | None


@dataclass(frozen=True)
class DocxFixtureScore:
    observed_status: Status
    source_omissions: tuple[str, ...]
    route_match: bool = False
    body_coverage_match: bool | None = None
    emission_order_match: bool | None = None
    units: tuple[UnitOutcome, ...] | None = None
    evidence_grade: Literal["engineering_fixture"] = field(
        default="engineering_fixture", init=False
    )
    publishable: Literal[False] = field(default=False, init=False)

    @property
    def unit_counts(self) -> dict[UnitStatus, int] | None:
        if self.units is None:
            return None
        return dict(Counter(unit.status for unit in self.units))

    @property
    def exact_unit_fraction(self) -> float | None:
        if not self.units:
            return None
        return sum(unit.status == "exact" for unit in self.units) / len(self.units)


def _xml_part(archive: zipfile.ZipFile, path: str) -> Element:
    with archive.open(path) as part:
        data = part.read(_MAX_XML_BYTES + 1)
    if len(data) > _MAX_XML_BYTES:
        raise ValidationError("DOCX fixture XML part exceeds its size limit")
    return ElementTree.fromstring(data, forbid_dtd=True)


def _check_main_part(archive: zipfile.ZipFile) -> None:
    rels = _xml_part(archive, "_rels/.rels")
    types = _xml_part(archive, "[Content_Types].xml")
    main_rels = [
        rel
        for rel in rels.findall(f"{_PACKAGE_R}Relationship")
        if rel.get("Type") == f"{_R}/officeDocument"
    ]
    main_types = [
        part.get("ContentType")
        for part in types.findall(f"{_TYPES}Override")
        if part.get("PartName") == f"/{_MAIN_PART}"
    ]
    if (
        rels.tag != f"{_PACKAGE_R}Relationships"
        or types.tag != f"{_TYPES}Types"
        or len(main_rels) != 1
        or main_rels[0].get("Target") != _MAIN_PART
        or main_rels[0].get("TargetMode", "Internal") != "Internal"
        or main_types != [_MAIN_TYPE]
    ):
        raise ValidationError("DOCX fixture needs one canonical internal Word main part")


def _check_embedded_images(archive: zipfile.ZipFile, body: Element) -> None:
    embeds = {node.get(f"{{{_R}}}embed") for node in body.iter(_BLIP)}
    if not embeds:
        return
    rels = _xml_part(archive, "word/_rels/document.xml.rels")
    if rels.tag != f"{_PACKAGE_R}Relationships":
        raise ValidationError("DOCX image relationships have an invalid root")
    by_id = {}
    for relation in rels.findall(f"{_PACKAGE_R}Relationship"):
        key = relation.get("Id")
        if key in by_id:
            raise ValidationError("DOCX main part has duplicate relationship IDs")
        by_id[key] = relation
    for name in embeds:
        relationship = by_id.get(name)
        if (
            relationship is None
            or relationship.get("Type") != f"{_R}/image"
            or relationship.get("TargetMode", "Internal") != "Internal"
        ):
            raise ValidationError(
                "DOCX embedded image requires a matching internal image relationship"
            )
        target = relationship.get("Target", "")
        prefix, _, part_name = target.partition("/")
        if (
            prefix != "media"
            or part_name in {"", ".", ".."}
            or any(char in part_name for char in "/\\:%?#")
            or f"word/{target}" not in archive.namelist()
        ):
            raise ValidationError(
                "DOCX embedded image relationship does not name a package media part"
            )


def _children(node: Element, names: set[str]) -> None:
    if any(child.tag not in names for child in node):
        raise UnsupportedDocxProfile(f"Unsupported DOCX structure in {node.tag.rsplit('}', 1)[-1]}")


def _paragraph(node: Element) -> str:
    _children(node, {f"{_W}pPr", f"{_W}r"})
    pieces = []
    for run in node.findall(f"{_W}r"):
        _children(run, {f"{_W}{tag}" for tag in ("rPr", "t", "tab", "br", "cr", "drawing")})
        for item in run:
            if item.tag == f"{_W}t":
                _children(item, set())
                pieces.append(item.text or "")
            elif item.tag == f"{_W}tab":
                pieces.append("\t")
            elif item.tag in {f"{_W}br", f"{_W}cr"}:
                if item.get(f"{_W}type", "textWrapping") != "textWrapping":
                    raise UnsupportedDocxProfile(
                        "DOCX page and column breaks are outside this profile"
                    )
                pieces.append("\n")
            elif item.tag == f"{_W}drawing":
                inline = item.findall(_INLINE)
                pictures = list(item.iter(_PICTURE))
                blips = list(item.iter(_BLIP))
                if (
                    len(inline) != 1
                    or len(item) != 1
                    or len(pictures) != 1
                    or len(blips) != 1
                    or not blips[0].get(f"{{{_R}}}embed")
                    or blips[0].get(f"{{{_R}}}link") is not None
                ):
                    raise UnsupportedDocxProfile(
                        "Only embedded inline pictures are inventoried in this profile"
                    )
    return "".join(pieces)


def _table_rows(table: Element) -> Iterator[tuple[str, ...]]:
    _children(table, {f"{_W}{tag}" for tag in ("tblPr", "tblGrid", "tr")})
    grids = table.findall(f"{_W}tblGrid")
    width = len(grids[0].findall(f"{_W}gridCol")) if len(grids) == 1 else 0
    rows = table.findall(f"{_W}tr")
    if not 0 < width <= _MAX_BODY_UNITS or not rows:
        raise UnsupportedDocxProfile("DOCX table needs a bounded nonempty cell grid")
    for row in rows:
        _children(row, {f"{_W}trPr", f"{_W}tc"})
        cells = row.findall(f"{_W}tc")
        if len(cells) != width:
            raise UnsupportedDocxProfile("DOCX table row has omitted or uneven grid positions")
        contents = []
        for cell in cells:
            _children(cell, {f"{_W}tcPr", f"{_W}p"})
            paragraphs = cell.findall(f"{_W}p")
            if not paragraphs:
                raise UnsupportedDocxProfile("A supported DOCX cell needs at least one paragraph")
            contents.append("\n".join(_paragraph(paragraph) for paragraph in paragraphs))
        yield tuple(contents)


def _inventory_body(body: Element) -> tuple[tuple[DocxUnit, ...], tuple[str, ...]]:
    if len(body) > _MAX_BODY_UNITS:
        raise ValidationError("DOCX fixture exceeds the body element limit")
    if any(item.tag in _UNSUPPORTED_ELEMENTS for item in body.iter()):
        raise UnsupportedDocxProfile(
            "DOCX table spans, fields, revisions, or advanced body markup are outside this profile"
        )
    if any(item.tag in _NOTE_ANCHORS for item in body.iter()):
        raise UnsupportedDocxProfile(
            "Native DOCX note and comment anchors need their own coverage profile"
        )
    units = []
    paragraph_index = table_index = 0
    for index, child in enumerate(body):
        if child.tag == f"{_W}p":
            units.append(DocxUnit(("docx_paragraph", (paragraph_index,)), index, _paragraph(child)))
            paragraph_index += 1
        elif child.tag == f"{_W}tbl":
            for row_index, cells in enumerate(_table_rows(child)):
                units.append(DocxUnit(("docx_table_row", (table_index, row_index)), index, cells))
                if len(units) > _MAX_BODY_UNITS:
                    raise ValidationError("DOCX fixture exceeds the scored unit limit")
            table_index += 1
        elif child.tag != f"{_W}sectPr" or index != len(body) - 1:
            raise UnsupportedDocxProfile("Unsupported direct DOCX body element")
        if len(units) > _MAX_BODY_UNITS:
            raise ValidationError("DOCX fixture exceeds the scored unit limit")
    if not units:
        raise UnsupportedDocxProfile("DOCX fixture needs at least one eligible body unit")
    return tuple(units), tuple(child.tag for child in body)


def _read_package(source_bytes: bytes, digest: str) -> PreparedDocxFixture:
    try:
        _validate_office_container(source_bytes, _PACKAGE_LIMITS)
        with zipfile.ZipFile(BytesIO(source_bytes)) as archive:
            _check_main_part(archive)
            root = _xml_part(archive, _MAIN_PART)
            bodies = root.findall(f"{_W}body")
            if root.tag != f"{_W}document" or len(bodies) != 1:
                raise ValidationError("DOCX fixture requires one main document body")
            (body,) = bodies
            units, body_kinds = _inventory_body(body)
            _check_embedded_images(archive, body)
            members = archive.namelist()
    except (
        ValueError,
        LookupError,
        OSError,
        RuntimeError,
        zipfile.BadZipFile,
        zlib.error,
        ParseError,
        DefusedXmlException,
    ) as error:
        raise ValidationError("Invalid or unsupported DOCX fixture package") from error
    image_count = max(
        sum(1 for _ in body.iter(_INLINE)), sum(name.startswith("word/media/") for name in members)
    )
    omissions = [f"embedded_images_not_ocr_parsed:{image_count}"] if image_count else []
    omissions.extend(
        f"docx_{label}_part_not_parsed"
        for part, label in _IGNORED_PARTS.items()
        if any(name.startswith(f"word/{part}") for name in members)
    )
    return PreparedDocxFixture(digest, units, body_kinds, tuple(omissions))


def prepare_docx_fixture(
    source_bytes: bytes, source: dict[str, Any], reference: dict[str, Any]
) -> PreparedDocxFixture:
    if not isinstance(source_bytes, bytes):
        raise ValidationError("DOCX fixtures require immutable source bytes")
    if len(source_bytes) > _MAX_PACKAGE_BYTES:
        raise ValidationError("DOCX engineering package exceeds its size limit")
    _validate_fixture(
        source_bytes,
        source,
        reference,
        input_family="document",
        subtype="docx_body_and_table",
        media_types=(DOCX_MEDIA_TYPE,),
        protocol=DOCX_PROTOCOL,
    )
    fixture = _read_package(source_bytes, source["sha256"].lower())
    units = reference["units"]
    expected_support = "partial_by_design" if fixture.omissions else "supported"
    if (
        reference["evaluation"]["expected_support_status"] != expected_support
        or reference.get("ambiguities")
        or len(units) != len(fixture.units)
        or len({unit["unit_id"] for unit in units}) != len(units)
    ):
        raise ValidationError("DOCX reference inventory or expected support disagrees with source")
    segment_ids = set()
    for index, (unit, expected) in enumerate(zip(units, fixture.units, strict=True)):
        if (
            unit["unit_type"] != "record"
            or unit["ordinal"] != index
            or not unit.get("verifiable", True)
            or "locator" in unit
            or len(unit["segments"]) != 1
        ):
            raise ValidationError("Expected one verified DOCX segment per ordered body unit")
        (segment,) = unit["segments"]
        coords = segment.get("structure", {})
        label = (
            segment.get("exact_text")
            if isinstance(expected.content, str)
            else segment.get("expected_value")
        )
        expected_value = (
            expected.content if isinstance(expected.content, str) else list(expected.content)
        )
        if (
            segment["segment_id"] in segment_ids
            or segment["ordinal"] != 0
            or "locator" in segment
            or segment.get("normalized_text") is not None
            or segment["segment_type"] != expected.key[0]
            or segment["verification_status"] != "verified"
            or segment["expected_route_status"] != "returned"
            or label != expected_value
            or any(type(value) is not int for value in coords.values())
            or coords != expected.coordinates()
        ):
            raise ValidationError("DOCX reference content or location disagrees with source")
        segment_ids.add(segment["segment_id"])
    return fixture


def score_docx_units(
    fixture: PreparedDocxFixture, status: ScoredStatus, observed: tuple[DocxUnit, ...]
) -> DocxFixtureScore:
    if status not in {"complete", "expected_partial", "capped"}:
        raise ValidationError("DOCX scoring requires a completed or verified capped reply")
    by_key = {unit.key: unit for unit in observed}
    order = {unit.key: index for index, unit in enumerate(fixture.units)}
    emitted = [order[unit.key] for unit in observed]
    outcomes = []
    for expected in fixture.units:
        actual = by_key.get(expected.key)
        if actual is None:
            outcomes.append(UnitOutcome(expected.key, "missing", None))
        else:
            outcomes.append(
                UnitOutcome(
                    expected.key,
                    "exact" if actual.content == expected.content else "changed",
                    actual.body_index == expected.body_index,
                )
            )
    return DocxFixtureScore(
        observed_status=status,
        source_omissions=fixture.omissions,
        route_match=status in {"complete", "expected_partial"},
        body_coverage_match=by_key.keys() == order.keys(),
        emission_order_match=emitted == sorted(emitted) if len(emitted) > 1 else None,
        units=tuple(outcomes),
    )
