"""Verify engineering labels against authored PresentationML slide content."""

from __future__ import annotations

import posixpath
import zipfile
import zlib
from collections import Counter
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

PPTX_PROTOCOL = "m6-r3.2-pptx-slide-engineering.v1"
PPTX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.presentationml."
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE_R = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_TYPES = "{http://schemas.openxmlformats.org/package/2006/content-types}"
_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_TABLE_URI = "http://schemas.openxmlformats.org/drawingml/2006/table"
_CHART = "http://schemas.openxmlformats.org/drawingml/2006/chart"
_MAIN = "ppt/presentation.xml"
_PACKAGE_LIMIT = 4 * 1024 * 1024
_XML_LIMIT = 512 * 1024
_SLIDE_LIMIT = 64
_SHAPE_LIMIT = 512
_TABLE_CELLS_LIMIT = 4096
_ZIP_LIMITS = ParserLimits(max_archive_members=256, max_expanded_bytes=16 * 1024 * 1024)

ShapeKey = tuple[int, int]
Geometry = tuple[int, int, int, int]
Content = str | tuple[tuple[str, ...], ...]
ScoredStatus = Literal["complete", "expected_partial", "slide_cap", "output_cap"]
Status = Literal[
    "complete",
    "expected_partial",
    "slide_cap",
    "output_cap",
    "other_route",
    "invalid_reply",
    "timeout",
    "failed",
]
UnitStatus = Literal["exact", "changed", "missing"]


class UnsupportedPptxProfile(ValidationError):
    """The source falls outside this authored slide profile."""


@dataclass(frozen=True)
class PptxUnit:
    key: ShapeKey
    shape_index: int
    geometry: Geometry
    content: Content

    @property
    def kind(self) -> Literal["pptx_text", "pptx_table"]:
        return "pptx_text" if isinstance(self.content, str) else "pptx_table"

    def coordinates(self) -> dict[str, int | str]:
        slide_index, shape_id = self.key
        x, y, width, height = self.geometry
        return {
            "slide_index": slide_index,
            "slide_number_one_based": slide_index + 1,
            "shape_index": self.shape_index,
            "shape_id": shape_id,
            "x_emu": x,
            "y_emu": y,
            "width_emu": width,
            "height_emu": height,
            "coordinate_unit": "EMU",
        }


@dataclass(frozen=True)
class PptxOmission:
    slide_index: int
    kind: Literal["picture", "group", "chart", "speaker_notes"]
    shape_id: int | None = None
    worker_warning: str | None = None


@dataclass(frozen=True)
class PptxSlide:
    shape_count: int
    units: tuple[PptxUnit, ...]
    omissions: tuple[PptxOmission, ...]


@dataclass(frozen=True)
class PreparedPptxFixture:
    source_sha256: str
    slides: tuple[PptxSlide, ...]

    @property
    def units(self) -> tuple[PptxUnit, ...]:
        return tuple(unit for slide in self.slides for unit in slide.units)

    @property
    def omissions(self) -> tuple[PptxOmission, ...]:
        return tuple(item for slide in self.slides for item in slide.omissions)


@dataclass(frozen=True)
class UnitOutcome:
    key: ShapeKey
    status: UnitStatus
    shape_index_match: bool | None = None
    geometry_match: bool | None = None


@dataclass(frozen=True)
class PptxFixtureScore:
    observed_status: Status
    source_omissions: tuple[PptxOmission, ...]
    route_match: bool = False
    coverage_match: bool | None = None
    slide_order_match: bool | None = None
    shape_order_match: bool | None = None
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
        return (
            sum(unit.status == "exact" for unit in self.units) / len(self.units)
            if self.units
            else None
        )


class _PresentationPackage:
    """Read only the small XML parts needed to verify an engineering fixture."""

    def __init__(self, archive: zipfile.ZipFile):
        self.archive = archive
        self.parts = frozenset(info.filename for info in archive.infolist() if not info.is_dir())
        content = self.xml("[Content_Types].xml", f"{_TYPES}Types")
        overrides = [
            (item.get("PartName"), item.get("ContentType"))
            for item in content.findall(f"{_TYPES}Override")
        ]
        names = [
            name.casefold() for name, mime in overrides if name and name.startswith("/") and mime
        ]
        if len(set(names)) != len(overrides):
            raise ValidationError("Missing or duplicate PPTX package content-type override")
        self.types = dict(overrides)

    def xml(self, path: str, tag: str) -> Element:
        with self.archive.open(path) as part:
            data = part.read(_XML_LIMIT + 1)
        if len(data) > _XML_LIMIT:
            raise ValidationError("PPTX engineering XML part exceeds its size limit")
        root = ElementTree.fromstring(data, forbid_dtd=True)
        if root.tag != tag:
            raise ValidationError(f"Unexpected XML root in PPTX part {path}")
        return root

    def relationships(self, part: str = "") -> dict[str, Element]:
        directory, basename = posixpath.split(part)
        path = posixpath.join(directory, "_rels", basename + ".rels")
        if path not in self.parts:
            return {}
        root = self.xml(path, f"{_PACKAGE_R}Relationships")
        relations: dict[str, Element] = {}
        for relation in root.findall(f"{_PACKAGE_R}Relationship"):
            key = relation.get("Id")
            if not key or key in relations:
                raise ValidationError("Missing or duplicate PPTX relationship ID")
            relations[key] = relation
        return relations

    def target(
        self,
        owner: str,
        relation: Element | None,
        kind: str,
        directory: str,
        content_type: str | None = None,
    ) -> str:
        if (
            relation is None
            or relation.get("Type") != f"{_R}/{kind}"
            or relation.get("TargetMode", "Internal") != "Internal"
        ):
            raise ValidationError(f"PPTX {kind} requires a matching internal relationship")
        target = relation.get("Target", "")
        path = posixpath.normpath(
            target[1:]
            if target.startswith("/")
            else posixpath.join(posixpath.dirname(owner), target)
        )
        if (
            not target
            or any(char in target for char in "\\:%?#")
            or not path.startswith(directory + "/")
            or path not in self.parts
            or (content_type is not None and self.types.get(f"/{path}") != content_type)
        ):
            raise ValidationError(f"PPTX {kind} relationship has an invalid package target")
        return path


def _text(body: Element | None) -> str:
    if body is None:
        return ""
    paragraphs = []
    for paragraph in body.findall(f"{_A}p"):
        parts = []
        for child in paragraph:
            if child.tag == f"{_A}r":
                text_nodes = child.findall(f"{_A}t")
                if len(text_nodes) != 1 or len(text_nodes[0]):
                    raise ValidationError("PPTX text run requires one leaf text element")
                parts.append(text_nodes[0].text or "")
            elif child.tag == f"{_A}br":
                parts.append("\v")
            elif child.tag not in {f"{_A}pPr", f"{_A}endParaRPr"}:
                raise UnsupportedPptxProfile(
                    "PPTX fields or advanced text are outside this profile"
                )
        paragraphs.append("".join(parts))
    if any(child.tag not in {f"{_A}bodyPr", f"{_A}lstStyle", f"{_A}p"} for child in body):
        raise UnsupportedPptxProfile("Unsupported PPTX text-body structure")
    return "\n".join(paragraphs)


def _table(table: Element) -> tuple[tuple[str, ...], ...]:
    grids = table.findall(f"{_A}tblGrid")
    columns = grids[0].findall(f"{_A}gridCol") if len(grids) == 1 else []
    rows = table.findall(f"{_A}tr")
    if not columns or not rows or len(columns) * len(rows) > _TABLE_CELLS_LIMIT:
        raise UnsupportedPptxProfile("PPTX table needs a bounded rectangular cell grid")
    result = []
    for row in rows:
        cells = row.findall(f"{_A}tc")
        if len(cells) != len(columns) or any(
            cell.attrib.keys() & {"gridSpan", "rowSpan", "hMerge", "vMerge"} for cell in cells
        ):
            raise UnsupportedPptxProfile("Merged or irregular PPTX cells are outside this profile")
        result.append(tuple(_text(cell.find(f"{_A}txBody")) for cell in cells))
    return tuple(result)


def _geometry(transform: Element | None) -> Geometry:
    if transform is not None:
        offset, size = transform.find(f"{_A}off"), transform.find(f"{_A}ext")
        if offset is not None and size is not None:
            box = (
                int(offset.attrib["x"]),
                int(offset.attrib["y"]),
                int(size.attrib["cx"]),
                int(size.attrib["cy"]),
            )
            if box[2] >= 0 and box[3] >= 0:
                return box
    raise UnsupportedPptxProfile("Scored PPTX shapes need explicit source geometry")


def _slide_tree(root: Element) -> Element:
    content = root.findall(f"{_P}cSld")
    trees = content[0].findall(f"{_P}spTree") if len(content) == 1 else []
    if len(trees) != 1:
        raise ValidationError("PPTX slide or notes part requires one shape tree")
    return trees[0]


def _notes_present(package: _PresentationPackage, slide: str, rels: dict[str, Element]) -> bool:
    notes = [rel for rel in rels.values() if rel.get("Type") == f"{_R}/notesSlide"]
    if not notes:
        return False
    if len(notes) != 1:
        raise ValidationError("Expected a single notes part per PPTX slide")
    path = package.target(
        slide, notes[0], "notesSlide", "ppt/notesSlides", _CONTENT_TYPE + "notesSlide+xml"
    )
    owners = [
        rel for rel in package.relationships(path).values() if rel.get("Type") == f"{_R}/slide"
    ]
    if (
        len(owners) != 1
        or package.target(path, owners[0], "slide", "ppt/slides", _CONTENT_TYPE + "slide+xml")
        != slide
    ):
        raise ValidationError("PPTX notes part does not link back to its owning slide")
    tree = _slide_tree(package.xml(path, f"{_P}notes"))
    for shape in tree.findall(f"{_P}sp"):
        placeholder = shape.find(f"{_P}nvSpPr/{_P}nvPr/{_P}ph")
        if (
            placeholder is not None
            and placeholder.get("type") == "body"
            and _text(shape.find(f"{_P}txBody")).strip()
        ):
            return True
    return False


def _slide(
    package: _PresentationPackage, path: str, slide_index: int, remaining_shapes: int
) -> PptxSlide:
    root = package.xml(path, f"{_P}sld")
    tree = _slide_tree(root)
    rels = package.relationships(path)
    shapes = [shape for shape in tree if shape.tag not in {f"{_P}nvGrpSpPr", f"{_P}grpSpPr"}]
    if len(shapes) > remaining_shapes:
        raise ValidationError("PPTX fixture exceeds the shape inventory limit")
    units = []
    omissions = []
    seen_ids: set[int] = set()
    for shape_index, shape in enumerate(shapes):
        kind = shape.tag.removeprefix(_P)
        container = {
            "sp": "nvSpPr",
            "pic": "nvPicPr",
            "grpSp": "nvGrpSpPr",
            "graphicFrame": "nvGraphicFramePr",
        }.get(kind)
        if container is None:
            raise UnsupportedPptxProfile("Unsupported top-level PPTX shape")
        nonvisual = shape.find(f"{_P}{container}/{_P}nvPr")
        if nonvisual is not None and nonvisual.find(f"{_P}ph") is not None:
            raise UnsupportedPptxProfile("Slide placeholders are outside this PPTX shape profile")
        props = shape.find(f"{_P}{container}/{_P}cNvPr")
        shape_id = int(props.get("id", "0")) if props is not None else 0
        if shape_id <= 0 or shape_id in seen_ids:
            raise ValidationError("Missing or duplicate PPTX shape ID on one slide")
        seen_ids.add(shape_id)
        key = (slide_index, shape_id)
        label = f"slide_{slide_index + 1}"
        if kind == "sp":
            content = _text(shape.find(f"{_P}txBody"))
            if content.strip():
                units.append(
                    PptxUnit(key, shape_index, _geometry(shape.find(f"{_P}spPr/{_A}xfrm")), content)
                )
        elif kind == "pic":
            if nonvisual is not None and len(nonvisual):
                raise UnsupportedPptxProfile(
                    "PPTX video, media, or extended picture metadata is outside this profile"
                )
            blip = shape.find(f"{_P}blipFill/{_A}blip")
            if blip is None or blip.get(f"{{{_R}}}link") is not None:
                raise UnsupportedPptxProfile("Only embedded PPTX pictures are inventoried")
            package.target(path, rels.get(blip.get(f"{{{_R}}}embed", "")), "image", "ppt/media")
            omissions.append(
                PptxOmission(slide_index, "picture", shape_id, f"{label}_picture_not_ocr_parsed")
            )
        elif kind == "grpSp":
            omissions.append(
                PptxOmission(
                    slide_index, "group", shape_id, f"{label}_nontext_graphic_not_parsed:GROUP (6)"
                )
            )
        else:
            graphic = shape.find(f"{_A}graphic/{_A}graphicData")
            table = (
                graphic.find(f"{_A}tbl")
                if graphic is not None and graphic.get("uri") == _TABLE_URI
                else None
            )
            if table is not None:
                units.append(
                    PptxUnit(key, shape_index, _geometry(shape.find(f"{_P}xfrm")), _table(table))
                )
            elif graphic is not None and graphic.get("uri") == _CHART:
                chart = graphic.find(f"{{{_CHART}}}chart")
                if chart is None:
                    raise ValidationError("Missing PPTX chart reference")
                package.target(
                    path,
                    rels.get(chart.get(f"{{{_R}}}id", "")),
                    "chart",
                    "ppt/charts",
                    "application/vnd.openxmlformats-officedocument.drawingml.chart+xml",
                )
                omissions.append(
                    PptxOmission(
                        slide_index,
                        "chart",
                        shape_id,
                        f"{label}_nontext_graphic_not_parsed:CHART (3)",
                    )
                )
            else:
                raise UnsupportedPptxProfile("Unsupported PPTX graphic frame")
    if _notes_present(package, path, rels):
        omissions.append(PptxOmission(slide_index, "speaker_notes"))
    return PptxSlide(len(shapes), tuple(units), tuple(omissions))


def _read_deck(data: bytes, digest: str) -> PreparedPptxFixture:
    try:
        _validate_office_container(data, _ZIP_LIMITS)
        with zipfile.ZipFile(BytesIO(data)) as archive:
            package = _PresentationPackage(archive)
            main = [
                rel
                for rel in package.relationships().values()
                if rel.get("Type") == f"{_R}/officeDocument"
            ]
            if (
                len(main) != 1
                or package.target(
                    "", main[0], "officeDocument", "ppt", _CONTENT_TYPE + "presentation.main+xml"
                )
                != _MAIN
            ):
                raise ValidationError("PPTX fixture requires the canonical presentation part")
            root = package.xml(_MAIN, f"{_P}presentation")
            slide_lists = root.findall(f"{_P}sldIdLst")
            if len(slide_lists) != 1:
                raise ValidationError("PPTX fixture needs exactly one slide list")
            ids = slide_lists[0].findall(f"{_P}sldId")
            if not 0 < len(ids) <= _SLIDE_LIMIT:
                raise UnsupportedPptxProfile("PPTX fixture needs a bounded nonempty slide list")
            rels = package.relationships(_MAIN)
            paths = [
                package.target(
                    _MAIN,
                    rels.get(item.get(f"{{{_R}}}id", "")),
                    "slide",
                    "ppt/slides",
                    _CONTENT_TYPE + "slide+xml",
                )
                for item in ids
            ]
            slide_ids = [int(item.get("id", "0")) for item in ids]
            if (
                any(value <= 0 for value in slide_ids)
                or len(set(slide_ids)) != len(ids)
                or len(set(paths)) != len(ids)
            ):
                raise ValidationError("PPTX presentation has missing or duplicate slide identities")
            slides = []
            remaining_shapes = _SHAPE_LIMIT
            for index, path in enumerate(paths):
                slide = _slide(package, path, index, remaining_shapes)
                slides.append(slide)
                remaining_shapes -= slide.shape_count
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
        raise ValidationError("Invalid or unsupported PPTX fixture package") from error
    return PreparedPptxFixture(digest, tuple(slides))


def prepare_pptx_fixture(
    data: bytes, source: dict[str, Any], reference: dict[str, Any]
) -> PreparedPptxFixture:
    if not isinstance(data, bytes) or len(data) > _PACKAGE_LIMIT:
        raise ValidationError("PPTX fixture needs immutable bytes within the package limit")
    _validate_fixture(
        data,
        source,
        reference,
        input_family="document",
        subtype="pptx_slides_table_notes",
        media_types=(PPTX_MEDIA_TYPE,),
        protocol=PPTX_PROTOCOL,
    )
    fixture = _read_deck(data, source["sha256"].lower())
    units = reference["units"]
    expected_units = fixture.units
    support = "partial_by_design" if fixture.omissions else "supported"
    if (
        reference["evaluation"]["expected_support_status"] != support
        or reference.get("ambiguities")
        or len(units) != len(expected_units)
        or len({unit["unit_id"] for unit in units}) != len(units)
    ):
        raise ValidationError("PPTX reference inventory or support status disagrees with source")
    segments = set()
    for index, (unit, expected) in enumerate(zip(units, expected_units, strict=True)):
        if (
            unit["unit_type"] != "record"
            or unit["ordinal"] != index
            or not unit.get("verifiable", True)
            or "locator" in unit
            or len(unit["segments"]) != 1
        ):
            raise ValidationError("Expected one verified PPTX segment per eligible shape")
        (segment,) = unit["segments"]
        structure = segment.get("structure", {})
        coords = expected.coordinates()
        if expected.kind == "pptx_text":
            content_agrees = segment.get("exact_text") == expected.content
        else:
            content_agrees = segment.get("expected_value") == [
                list(row) for row in expected.content
            ]
        if (
            segment["segment_id"] in segments
            or segment["ordinal"] != 0
            or segment["segment_type"] != expected.kind
            or segment["verification_status"] != "verified"
            or segment["expected_route_status"] != "returned"
            or "locator" in segment
            or segment.get("normalized_text") is not None
            or not content_agrees
            or structure != coords
            or any(type(structure[key]) is not type(value) for key, value in coords.items())
        ):
            raise ValidationError("PPTX reference content or shape location disagrees with source")
        segments.add(segment["segment_id"])
    return fixture


def score_pptx_units(
    fixture: PreparedPptxFixture, status: ScoredStatus, observed: tuple[PptxUnit, ...]
) -> PptxFixtureScore:
    if status not in {"complete", "expected_partial", "slide_cap", "output_cap"}:
        raise ValidationError("PPTX scoring requires a verified worker result")
    expected = fixture.units
    by_key = {unit.key: unit for unit in observed}
    positions = {unit.key: unit.shape_index for unit in expected}
    slides = [unit.key[0] for unit in observed]
    shape_orders: dict[int, list[int]] = {}
    for unit in observed:
        shape_orders.setdefault(unit.key[0], []).append(positions[unit.key])
    comparisons = [order == sorted(order) for order in shape_orders.values() if len(order) > 1]
    outcomes = []
    for unit in expected:
        actual = by_key.get(unit.key)
        if actual is None:
            outcomes.append(UnitOutcome(unit.key, "missing"))
        else:
            outcomes.append(
                UnitOutcome(
                    unit.key,
                    "exact" if actual.content == unit.content else "changed",
                    actual.shape_index == unit.shape_index,
                    actual.geometry == unit.geometry,
                )
            )
    return PptxFixtureScore(
        status,
        fixture.omissions,
        route_match=status in {"complete", "expected_partial"},
        coverage_match=by_key.keys() == positions.keys(),
        slide_order_match=slides == sorted(slides) if len(set(slides)) > 1 else None,
        shape_order_match=all(comparisons) if comparisons else None,
        units=tuple(outcomes),
    )
