"""Score frozen CSV and TSV fixtures by logical source row and column."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Literal

from score_m6_json_fixture import _validate_fixture
from validate_m6_reference_dataset import ValidationError

DELIMITED_ENGINEERING_PROTOCOL = "m6-r3.2-delimited-engineering.v1"
DELIMITED_DIAGNOSTIC = "m6-r3.2-delimited-diagnostic.v1"
DELIMITED_PROFILES = {"csv": ("text/csv", ","), "tsv": ("text/tab-separated-values", "\t")}
Status = Literal["complete", "ragged", "capped", "failed", "timeout"]
CellStatus = Literal["exact", "changed", "missing", "extra"]


@dataclass(frozen=True)
class TableRow:
    number: int
    line_range: tuple[int, int]
    cells: tuple[str, ...]
    header: bool
    delimiter: str


@dataclass(frozen=True)
class PreparedDelimitedFixture:
    source_sha256: str
    subtype: str
    delimiter: str
    line_count: int
    expected_rows: tuple[TableRow, ...] | None


@dataclass(frozen=True)
class TableObservation:
    status: Status
    rows: tuple[TableRow, ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class CellOutcome:
    row: int
    column: int
    status: CellStatus


@dataclass(frozen=True)
class RowOutcome:
    row: int
    status: Literal["returned", "missing", "extra"]
    line_range_match: bool | None = None


@dataclass(frozen=True)
class DelimitedFixtureScore:
    observed_status: Status
    route_match: bool
    cells: tuple[CellOutcome, ...] | None
    rows: tuple[RowOutcome, ...]
    row_order_match: bool | None
    header_hint_match: bool | None
    delimiter_match: bool | None
    unavailable_reason: str | None
    raw_record_text: None = field(default=None, init=False)
    cell_byte_locations: None = field(default=None, init=False)
    evidence_grade: Literal["engineering_fixture"] = field(
        default="engineering_fixture", init=False
    )
    publishable: Literal[False] = field(default=False, init=False)

    @property
    def cell_counts(self) -> dict[CellStatus, int] | None:
        return None if self.cells is None else dict(Counter(cell.status for cell in self.cells))

    @property
    def exact_cell_fraction(self) -> float | None:
        counts = self.cell_counts
        return counts.get("exact", 0) / sum(counts.values()) if counts else None


def _reference_row(unit: dict[str, Any], number: int, delimiter: str) -> TableRow:
    if (
        unit["unit_type"] != "record"
        or type(unit["ordinal"]) is not int
        or unit["ordinal"] != number - 1
        or not unit.get("verifiable", True)
        or len(unit["segments"]) != 1
    ):
        raise ValidationError("Expected one verified segment per sequential table row")
    segment = unit["segments"][0]
    locator = segment.get("locator", {})
    structure = segment.get("structure", {})
    cells, header = segment.get("expected_value"), structure.get("header")
    start, end = locator.get("line_start"), locator.get("line_end")
    if (
        type(segment["ordinal"]) is not int
        or segment["ordinal"] != 0
        or segment["segment_type"] != "delimited_row"
        or segment["verification_status"] != "verified"
        or segment["expected_route_status"] != "returned"
        or not isinstance(cells, list)
        or any(type(cell) is not str for cell in cells)
        or type(header) is not bool
        or (number != 1 and header)
        or (header and not cells)
        or structure.get("delimiter") != delimiter
        or locator.get("scheme") != "code_line"
        or locator.get("unit_id") not in {None, unit["unit_id"]}
        or locator.keys() - {"scheme", "unit_id", "line_start", "line_end"}
        or type(start) is not int
        or type(end) is not int
    ):
        raise ValidationError("Invalid table reference cells, header, delimiter, or physical lines")
    return TableRow(number, (start, end), tuple(cells), header, delimiter)


def _check_line_ranges(
    rows: tuple[TableRow, ...], line_count: int, *, require_prefix: bool = False
) -> bool:
    """Reject contradictory locators and report whether the rows cover the whole source."""
    last_line = 0
    last_number = 0
    contiguous = True
    for number, row in enumerate(sorted(rows, key=lambda row: row.number), 1):
        start, end = row.line_range
        if not last_number < row.number <= line_count or not last_line < start <= end <= line_count:
            raise ValidationError("Table reply has duplicate row numbers or invalid line ranges")
        contiguous = contiguous and row.number == number and start == last_line + 1
        last_number = row.number
        last_line = end
    if require_prefix and not contiguous:
        raise ValidationError("Table rows do not form a source prefix")
    return contiguous and last_line == line_count


def row_width_warnings(rows: tuple[TableRow, ...]) -> tuple[str, ...]:
    """Reproduce the ledger's width condition using the declared or returned cells."""
    if not rows:
        return ()
    ordered = sorted(rows, key=lambda row: row.number)
    width = len(ordered[0].cells)
    return tuple(
        f"row_{row.number}_column_count_mismatch"
        for row in ordered
        if row.cells and len(row.cells) != width
    )


def prepare_delimited_fixture(
    source_bytes: bytes, source: dict[str, Any], reference: dict[str, Any]
) -> PreparedDelimitedFixture:
    if not isinstance(source_bytes, bytes) or not source_bytes:
        raise ValidationError("Table fixtures require nonempty immutable source bytes")
    subtype = source.get("subtype")
    if not isinstance(subtype, str) or subtype not in DELIMITED_PROFILES:
        raise ValidationError("Expected a CSV or TSV engineering profile")
    media_type, delimiter = DELIMITED_PROFILES[subtype]
    _validate_fixture(
        source_bytes,
        source,
        reference,
        input_family="table",
        subtype=subtype,
        media_types=(media_type,),
        protocol=DELIMITED_ENGINEERING_PROTOCOL,
    )
    try:
        text = source_bytes.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValidationError("Table fixtures require BOM-free UTF-8") from error
    if text.startswith("\ufeff"):
        raise ValidationError("Table fixtures require BOM-free UTF-8")
    # Only count line endings. Quoting, record boundaries and cells come from the reference.
    lines = text.replace("\r\n", "\n").replace("\r", "\n")
    line_count = lines.count("\n") + (not lines.endswith("\n"))
    support = reference["evaluation"]["expected_support_status"]
    contract = reference["evaluation"].get("route_contract_id")
    units = reference["units"]
    identity = (source["sha256"].lower(), subtype, delimiter, line_count)
    if support == "unsupported":
        if units or contract != DELIMITED_DIAGNOSTIC:
            raise ValidationError("Table diagnostics cannot provide scorable cells")
        return PreparedDelimitedFixture(*identity, None)
    if not units or contract == DELIMITED_DIAGNOSTIC:
        raise ValidationError("A scorable table fixture requires verified rows")
    if any(
        item["resolution"] != "adjudicated_from_source" for item in reference.get("ambiguities", ())
    ):
        raise ValidationError("A scorable table fixture requires resolved reference dimensions")
    rows = tuple(_reference_row(unit, number, delimiter) for number, unit in enumerate(units, 1))
    for ids in (
        {unit["unit_id"] for unit in units},
        {unit["segments"][0]["segment_id"] for unit in units},
    ):
        if len(ids) != len(units):
            raise ValidationError("Table fixture IDs must be unique")
    if not _check_line_ranges(rows, line_count, require_prefix=True):
        raise ValidationError("Table reference rows do not cover the source")
    expected_support = "partial_by_design" if row_width_warnings(rows) else "supported"
    if support != expected_support:
        raise ValidationError("Reference support status disagrees with verified row widths")
    return PreparedDelimitedFixture(*identity, rows)


def _compare_cells(
    row: int, wanted: tuple[str, ...], found: tuple[str, ...]
) -> tuple[CellOutcome, ...]:
    outcomes = []
    for i in range(max(len(wanted), len(found))):
        if i >= len(wanted):
            status = "extra"
        elif i >= len(found):
            status = "missing"
        else:
            status = "exact" if wanted[i] == found[i] else "changed"
        outcomes.append(CellOutcome(row, i + 1, status))
    return tuple(outcomes)


def score_prepared_delimited_fixture(
    fixture: PreparedDelimitedFixture, observation: TableObservation
) -> DelimitedFixtureScore:
    expected, returned = fixture.expected_rows, observation.rows
    status = observation.status
    if status not in {"complete", "ragged", "capped", "failed", "timeout"}:
        raise ValidationError("Unknown table observation status")
    delimiters = {row.delimiter for row in returned}
    if len(delimiters) > 1:
        raise ValidationError("Worker reports inconsistent delimiters across table rows")
    delimiter_match = delimiters == {fixture.delimiter} if returned else None
    full_coverage = False
    if status in {"failed", "timeout"}:
        if returned or observation.warnings:
            raise ValidationError("Failed table observation contains contradictory output")
    else:
        full_coverage = _check_line_ranges(
            returned, fixture.line_count, require_prefix=status == "capped"
        )
        if status == "capped" and full_coverage:
            raise ValidationError("Capped table reply claims to cover the entire source")
    if expected is None:
        return DelimitedFixtureScore(
            status, False, None, (), None, None, delimiter_match, "diagnostic_fixture"
        )
    expected_by_id = {row.number: row for row in expected}
    returned_by_id = {row.number: row for row in returned}
    rows = []
    cells = []
    assess_cells = delimiter_match is True or (delimiter_match is None and status == "capped")
    for number in sorted(expected_by_id.keys() | returned_by_id.keys()):
        wanted, found = expected_by_id.get(number), returned_by_id.get(number)
        if wanted is None:
            rows.append(RowOutcome(number, "extra"))
        elif found is None:
            rows.append(RowOutcome(number, "missing"))
        else:
            rows.append(RowOutcome(number, "returned", wanted.line_range == found.line_range))
        if assess_cells:
            cells.extend(
                _compare_cells(number, wanted.cells if wanted else (), found.cells if found else ())
            )
    common_order = [row.number for row in returned if row.number in expected_by_id]
    header_match = (
        expected[0].header == returned_by_id[1].header
        if 1 in returned_by_id and assess_cells
        else None
    )
    warnings = row_width_warnings(expected)
    expected_status = "ragged" if warnings else "complete"
    route_match = (
        status == expected_status
        and delimiter_match is True
        and full_coverage
        and expected_by_id.keys() == returned_by_id.keys()
        and observation.warnings == warnings
    )
    unavailable = None
    if status in {"failed", "timeout"}:
        unavailable = status
    elif delimiter_match is False:
        unavailable = "delimiter_mismatch"
    elif delimiter_match is None and status != "capped":
        unavailable = "delimiter_unverified"
    elif not cells:
        unavailable = "zero_denominator"
    return DelimitedFixtureScore(
        status,
        route_match,
        tuple(cells) if assess_cells else None,
        tuple(rows),
        common_order == sorted(common_order) if len(common_order) >= 2 else None,
        header_match,
        delimiter_match,
        unavailable,
    )
