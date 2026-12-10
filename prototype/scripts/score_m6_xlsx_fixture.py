"""Score frozen XLSX engineering fixtures at worksheet and cell addresses."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Literal

from score_m6_json_fixture import _validate_fixture
from validate_m6_reference_dataset import ValidationError

from memory_service.core.parsing.xlsx_layout import MAX_COLUMNS, MAX_ROWS, cell_coordinates

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
XLSX_ENGINEERING_PROTOCOL = "m6-r3.2-xlsx-engineering.v1"
SHEET_STATES = {"visible", "hidden", "veryHidden"}
Status = Literal["complete", "partial", "cell_cap", "output_cap", "failed", "timeout"]
FieldKind = Literal["blank", "literal", "formula", "cache"]
FieldStatus = Literal["exact", "changed", "missing", "extra"]
Scalar = str | int | float | bool | None


def cell_position(address: str) -> tuple[int, int]:
    try:
        return cell_coordinates(address)
    except ValueError as error:
        raise ValidationError("Invalid workbook A1 address") from error


def check_scalar(value: Any) -> None:
    if value is None or type(value) in {str, bool, int}:
        return
    if type(value) is float and math.isfinite(value):
        return
    raise ValidationError("XLSX engineering cells require a finite scalar value")


@dataclass(frozen=True)
class SheetSpec:
    name: str
    state: str
    height: int
    width: int


@dataclass(frozen=True)
class WorkbookCell:
    sheet: str
    address: str
    value: Scalar
    is_formula: bool
    cache: Scalar = None


@dataclass(frozen=True)
class PreparedXlsxFixture:
    source_sha256: str
    sheets: tuple[SheetSpec, ...]
    cells: tuple[WorkbookCell, ...]


@dataclass(frozen=True)
class WorkbookObservation:
    status: Status
    cells: tuple[WorkbookCell, ...] = ()
    sheets: tuple[tuple[str, str], ...] = ()
    missing_sheets: tuple[str, ...] = ()
    source_coverage: bool = False


@dataclass(frozen=True)
class CellField:
    sheet: str
    address: str
    kind: FieldKind
    value: Scalar


@dataclass(frozen=True)
class FieldOutcome:
    field: CellField
    status: FieldStatus


@dataclass(frozen=True)
class CacheAvailability:
    sheet: str
    address: str
    saved: bool
    returned: bool | None


@dataclass(frozen=True)
class XlsxFixtureScore:
    observed_status: Status
    route_match: bool
    fields: tuple[FieldOutcome, ...] | None
    cache_availability: tuple[CacheAvailability, ...]
    missing_sheets: tuple[str, ...]
    sheet_order_match: bool | None
    sheet_visibility: tuple[tuple[str, bool], ...]
    display_values: None = field(default=None, init=False)
    evidence_grade: Literal["engineering_fixture"] = field(
        default="engineering_fixture", init=False
    )
    publishable: Literal[False] = field(default=False, init=False)

    @property
    def field_counts(self) -> dict[FieldStatus, int] | None:
        return None if self.fields is None else dict(Counter(item.status for item in self.fields))

    @property
    def exact_field_fraction(self) -> float | None:
        """Legacy aggregate for existing engineering controls."""
        counts = self.field_counts
        return counts.get("exact", 0) / sum(counts.values()) if counts else None

    @property
    def content_field_counts(self) -> dict[FieldStatus, int] | None:
        if self.fields is None:
            return None
        return dict(Counter(item.status for item in self.fields if item.field.kind != "blank"))

    @property
    def blank_field_counts(self) -> dict[FieldStatus, int] | None:
        if self.fields is None:
            return None
        return dict(Counter(item.status for item in self.fields if item.field.kind == "blank"))


def _sheet_spec(segment: dict[str, Any]) -> SheetSpec:
    value = segment.get("expected_value")
    if (
        segment["segment_type"] != "xlsx_sheet"
        or type(value) is not dict
        or value.keys()
        != {
            "name",
            "state",
            "height",
            "width",
        }
    ):
        raise ValidationError("Each sheet must begin with a verified XLSX sheet segment")
    name, state, height, width = (value[key] for key in ("name", "state", "height", "width"))
    if (
        not isinstance(name, str)
        or not name
        or type(state) is not str
        or state not in SHEET_STATES
        or type(height) is not int
        or not 1 <= height <= MAX_ROWS
        or type(width) is not int
        or not 1 <= width <= MAX_COLUMNS
    ):
        raise ValidationError("Invalid XLSX sheet reference")
    return SheetSpec(name, state, height, width)


def _reference_cell(segment: dict[str, Any], spec: SheetSpec) -> WorkbookCell:
    locator = segment.get("locator", {})
    value = segment.get("expected_value")
    if (
        segment["segment_type"] != "xlsx_cell"
        or locator.keys() != {"scheme", "sheet_name", "cell_ref"}
        or locator["scheme"] != "sheet_cell"
        or locator["sheet_name"] != spec.name
        or type(value) is not dict
        or "value" not in value
        or "is_formula" not in value
        or value.keys() - {"value", "is_formula", "cache"}
        or type(value["is_formula"]) is not bool
    ):
        raise ValidationError("Invalid XLSX cell reference")
    address = locator["cell_ref"]
    row, column = cell_position(address)
    stored, is_formula, cache = value["value"], value["is_formula"], value.get("cache")
    if row > spec.height or column > spec.width:
        raise ValidationError("Referenced workbook cell is outside its declared sheet dimensions")
    if is_formula:
        if not isinstance(stored, str) or not stored.startswith("=") or len(stored) < 2:
            raise ValidationError("Expected an ordinary XLSX formula string")
        if "cache" in value and cache is None:
            raise ValidationError("Represent an absent saved cache by omitting its value")
    elif "cache" in value:
        raise ValidationError("Only formula cells can have a scored cache")
    check_scalar(stored)
    check_scalar(cache)
    return WorkbookCell(spec.name, address, stored, is_formula, cache)


def prepare_xlsx_fixture(
    source_bytes: bytes, source: dict[str, Any], reference: dict[str, Any]
) -> PreparedXlsxFixture:
    if not isinstance(source_bytes, bytes) or not source_bytes.startswith(b"PK\x03\x04"):
        raise ValidationError("XLSX fixture requires immutable ZIP package bytes")
    _validate_fixture(
        source_bytes,
        source,
        reference,
        input_family="table",
        subtype="xlsx",
        media_types=(XLSX_MEDIA_TYPE,),
        protocol=XLSX_ENGINEERING_PROTOCOL,
    )
    units = reference["units"]
    if (
        not units
        or reference["evaluation"]["expected_support_status"] != "supported"
        or any(
            item["resolution"] != "adjudicated_from_source"
            for item in reference.get("ambiguities", ())
        )
    ):
        raise ValidationError("XLSX engineering references require a verified supported workbook")
    sheets = []
    cells = []
    for i, unit in enumerate(units):
        segments = unit["segments"]
        if (
            unit["unit_type"] != "sheet"
            or type(unit["ordinal"]) is not int
            or unit["ordinal"] != i
            or not segments
            or not unit.get("verifiable", True)
            or any(
                type(segment["ordinal"]) is not int
                or segment["ordinal"] != j
                or segment["verification_status"] != "verified"
                or segment["expected_route_status"] != "returned"
                for j, segment in enumerate(segments)
            )
        ):
            raise ValidationError(
                "XLSX reference needs ordered, verified worksheet and cell segments"
            )
        spec = _sheet_spec(segments[0])
        sheets.append(spec)
        cells.extend(_reference_cell(segment, spec) for segment in segments[1:])
    identifiers = [segment["segment_id"] for unit in units for segment in unit["segments"]]
    if (
        len({sheet.name.casefold() for sheet in sheets}) != len(sheets)
        or len({unit["unit_id"] for unit in units}) != len(units)
        or len(set(identifiers)) != len(identifiers)
        or len({(cell.sheet, cell.address) for cell in cells}) != len(cells)
    ):
        raise ValidationError("XLSX reference has duplicate worksheet or cell identities")
    return PreparedXlsxFixture(source["sha256"].lower(), tuple(sheets), tuple(cells))


def _field_index(cells: tuple[WorkbookCell, ...]) -> dict[tuple[str, str, FieldKind], CellField]:
    fields = {}
    for cell in cells:
        if cell.is_formula:
            kind = "formula"
        else:
            kind = "blank" if cell.value is None else "literal"
        fields[cell.sheet, cell.address, kind] = CellField(
            cell.sheet, cell.address, kind, cell.value
        )
        if cell.is_formula and cell.cache is not None:
            fields[cell.sheet, cell.address, "cache"] = CellField(
                cell.sheet, cell.address, "cache", cell.cache
            )
    return fields


def _equal_scalar(left: Scalar, right: Scalar) -> bool:
    # Excel stores integers and decimals as numbers, with booleans as a distinct type.
    same_kind = type(left) is type(right) or (
        type(left) in {int, float} and type(right) in {int, float}
    )
    return same_kind and left == right


def score_prepared_xlsx_fixture(
    fixture: PreparedXlsxFixture, observation: WorkbookObservation
) -> XlsxFixtureScore:
    actual_sheets = dict(observation.sheets)
    expected_order = [sheet.name for sheet in fixture.sheets if sheet.name in actual_sheets]
    actual_order = [name for name in actual_sheets if name in expected_order]
    outcomes = None
    availability = ()
    if observation.status not in {"failed", "timeout"}:
        expected, observed = _field_index(fixture.cells), _field_index(observation.cells)
        occupied = {(cell.sheet, cell.address) for cell in observation.cells}
        fields = []
        for key, wanted in expected.items():
            found = observed.get(key)
            if found is not None:
                status = "exact" if _equal_scalar(wanted.value, found.value) else "changed"
            elif wanted.kind == "blank" and (wanted.sheet, wanted.address) in occupied:
                status = "changed"
            else:
                status = "missing"
            fields.append(FieldOutcome(wanted, status))
        fields.extend(
            FieldOutcome(found, "extra") for key, found in observed.items() if key not in expected
        )
        outcomes = tuple(fields)
        by_address = {
            (cell.sheet, cell.address): cell for cell in observation.cells if cell.is_formula
        }
        availability = tuple(
            CacheAvailability(
                cell.sheet,
                cell.address,
                cell.cache is not None,
                by_address[cell.sheet, cell.address].cache is not None
                if (cell.sheet, cell.address) in by_address
                else None,
            )
            for cell in fixture.cells
            if cell.is_formula
        )
    return XlsxFixtureScore(
        observation.status,
        observation.status in {"complete", "partial"} and observation.source_coverage,
        outcomes,
        availability,
        observation.missing_sheets,
        expected_order == actual_order if len(expected_order) >= 2 else None,
        tuple(
            (sheet.name, sheet.state == actual_sheets[sheet.name])
            for sheet in fixture.sheets
            if sheet.name in actual_sheets
        ),
    )
