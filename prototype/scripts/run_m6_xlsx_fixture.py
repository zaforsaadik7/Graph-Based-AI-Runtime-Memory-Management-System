"""Run frozen XLSX fixtures through the isolated Windows baseline adapter."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any

from run_m6_json_fixture import WorkerFailure, WorkerReply, run_baseline_fixture_worker
from score_m6_xlsx_fixture import (
    SHEET_STATES,
    PreparedXlsxFixture,
    WorkbookCell,
    WorkbookObservation,
    XlsxFixtureScore,
    cell_position,
    check_scalar,
    prepare_xlsx_fixture,
    score_prepared_xlsx_fixture,
)
from validate_m6_reference_dataset import ValidationError

from memory_service.core.contracts import ProcessingState, _thaw_json
from memory_service.core.parsing.document_adapters import DocumentAdapter
from memory_service.core.parsing.models import (
    CompletenessLedger,
    InputFamily,
    ParseBlock,
    ParserLimits,
)
from memory_service.core.parsing.xlsx_layout import MAX_ROWS

_WIRE_CAP = "adapter_output_byte_limit_reached"
_CELL_CAP = "workbook_cell_limit_reached"
_NO_CACHE = "formula_cached_value_missing_or_not_calculated"


@dataclass(frozen=True)
class XlsxFixtureRun:
    source_sha256: str
    limits: ParserLimits
    score: XlsxFixtureScore
    reply: WorkerReply | None = None
    failure: WorkerFailure | None = None


@dataclass(frozen=True)
class _Row:
    sheet: str
    state: str
    sheet_index: int
    row_index: int
    width: int
    cells: tuple[WorkbookCell, ...]


def _observe_cell(entry: dict[str, Any], name: str, row: int, column: int) -> WorkbookCell | None:
    if type(entry) is not dict or entry.keys() != {
        "column_index",
        "cell_coordinate",
        "cell_present",
        "formula_or_value",
        "is_formula",
        "cached_value",
    }:
        raise ValidationError("Invalid XLSX worker cell shape")
    address, index = entry["cell_coordinate"], entry["column_index"]
    present, formula = entry["cell_present"], entry["is_formula"]
    value, cache = entry["formula_or_value"], entry["cached_value"]
    if (
        type(index) is not int
        or index != column
        or cell_position(address) != (row + 1, column + 1)
        or type(present) is not bool
        or type(formula) is not bool
        or (not present and (value is not None or cache is not None or formula))
        or (not formula and cache is not None)
        or (formula and (not isinstance(value, str) or not value.startswith("=") or len(value) < 2))
    ):
        raise ValidationError("XLSX cell contradicts its address or presence metadata")
    check_scalar(value)
    check_scalar(cache)
    return (
        WorkbookCell(name, address, value, formula, cache if formula else None) if present else None
    )


def _observe_row(block: ParseBlock, source_sha256: str) -> _Row:
    value = _thaw_json(block.value)
    if (
        block.source_digest.algorithm != "sha256"
        or block.source_digest.value != source_sha256
        or block.kind != "xlsx_row"
        or block.locator.kind != "xlsx_row"
        or type(value) is not dict
        or value.keys()
        != {
            "sheet_name",
            "sheet_index",
            "row_index",
            "sheet_state",
            "cells",
        }
    ):
        raise ValidationError("Invalid XLSX source, row, or locator evidence")
    name, state, sheet, row, entries = (
        value[key] for key in ("sheet_name", "sheet_state", "sheet_index", "row_index", "cells")
    )
    if (
        not isinstance(name, str)
        or not name
        or type(state) is not str
        or state not in SHEET_STATES
        or type(sheet) is not int
        or sheet < 0
        or type(row) is not int
        or not 0 <= row < MAX_ROWS
        or type(entries) is not list
        or not entries
    ):
        raise ValidationError("Invalid XLSX worksheet or row identity")
    coords = block.locator.coordinates
    if (
        coords.keys() != {"sheet_name", "sheet_index", "row_index", "row_number_one_based"}
        or type(coords["sheet_index"]) is not int
        or type(coords["row_index"]) is not int
        or type(coords["row_number_one_based"]) is not int
        or (
            coords["sheet_name"],
            coords["sheet_index"],
            coords["row_index"],
            coords["row_number_one_based"],
        )
        != (name, sheet, row, row + 1)
    ):
        raise ValidationError("XLSX row value and locator disagree")
    cells = tuple(
        cell
        for column, entry in enumerate(entries)
        if (cell := _observe_cell(entry, name, row, column)) is not None
    )
    return _Row(name, state, sheet, row, len(entries), cells)


def _worksheet_order(rows: tuple[_Row, ...]) -> tuple[tuple[str, str], ...]:
    metadata: dict[int, tuple[str, str, int]] = {}
    identities = set()
    for row in rows:
        identity = (row.sheet_index, row.row_index)
        spec = (row.sheet, row.state, row.width)
        if identity in identities or metadata.setdefault(row.sheet_index, spec) != spec:
            raise ValidationError("XLSX reply has duplicate rows or inconsistent sheet metadata")
        identities.add(identity)
    ordered = tuple((name, state) for _, (name, state, _) in sorted(metadata.items()))
    if len({name.casefold() for name, _ in ordered}) != len(ordered):
        raise ValidationError("XLSX reply has duplicate worksheet names")
    return ordered


def _matches_grid(
    rows: tuple[_Row, ...], fixture: PreparedXlsxFixture, included: int, *, prefix: bool
) -> bool:
    sheets = fixture.sheets[:included]
    grid = (
        (index, spec.name, row, spec.width)
        for index, spec in enumerate(sheets)
        for row in range(spec.height)
    )
    if not prefix and len(rows) != sum(spec.height for spec in sheets):
        return False
    if prefix and len(rows) >= sum(spec.height for spec in sheets):
        return False
    observed = tuple((row.sheet_index, row.sheet, row.row_index, row.width) for row in rows)
    return all(first == second for first, second in zip(observed, grid, strict=False))


def _observe_reply(
    reply: WorkerReply, fixture: PreparedXlsxFixture, limits: ParserLimits
) -> WorkbookObservation:
    detection, output, name, version = reply
    if (
        (detection.family, detection.subtype) != (InputFamily.TABLE, "xlsx")
        or not detection.supported
        or (name, version) != (DocumentAdapter.name, DocumentAdapter.version)
        or output.status not in {ProcessingState.COMPLETE, ProcessingState.PARTIAL}
    ):
        raise ValidationError("Unexpected XLSX worker route, identity, or status")
    rows = tuple(_observe_row(block, fixture.source_sha256) for block in output.blocks)
    specs = {sheet.name: sheet for sheet in fixture.sheets}
    for row in rows:
        spec = specs.get(row.sheet)
        if spec is None or row.row_index >= spec.height or row.width != spec.width:
            raise ValidationError("XLSX row contradicts its verified worksheet grid")
    sheets = _worksheet_order(rows)
    missing = tuple(spec.name for spec in fixture.sheets if spec.name not in dict(sheets))
    cells = tuple(cell for row in rows for cell in row.cells)
    count = len(rows)
    total, included = 0, 0
    for sheet in fixture.sheets:
        total += sheet.height * sheet.width
        included += total <= limits.max_workbook_cells
    if output.warnings == (_WIRE_CAP,):
        ledger = CompletenessLedger(
            unit_name="adapter_output_blocks",
            expected=None,
            attempted=count + 1,
            completed=count,
            skipped=1,
            failed=0,
            reasons=(_WIRE_CAP,),
            verifiable=False,
        )
        if (
            output.status != ProcessingState.PARTIAL
            or output.completeness != (ledger,)
            or not _matches_grid(rows, fixture, included, prefix=True)
        ):
            raise ValidationError("XLSX output-cap evidence contradicts the worksheet prefix")
        return WorkbookObservation("output_cap", cells, sheets, missing)
    parsed = sum(row.width for row in rows)
    skipped = sum(sheet.height * sheet.width for sheet in fixture.sheets[included:])
    observed_warnings: Counter[str] = Counter(
        _NO_CACHE for cell in cells if cell.is_formula and cell.cache is None
    )
    observed_warnings.update(
        f"nonvisible_sheet_preserved:{name}" for name, state in sheets if state != "visible"
    )
    if skipped:
        observed_warnings[_CELL_CAP] = len(fixture.sheets) - included
    ledger = CompletenessLedger(
        unit_name="xlsx_cells",
        expected=total,
        attempted=parsed,
        completed=parsed,
        skipped=skipped,
        failed=0,
        reasons=output.warnings,
        verifiable=True,
    )
    raw_status = ProcessingState.PARTIAL if observed_warnings else ProcessingState.COMPLETE
    if (
        output.status != raw_status
        or Counter(output.warnings) != observed_warnings
        or total != parsed + skipped
        or output.completeness != (ledger,)
        or (skipped and not _matches_grid(rows, fixture, included, prefix=False))
    ):
        raise ValidationError("XLSX workbook ledger or warnings contradict the returned rows")
    status = "cell_cap" if skipped else ("partial" if observed_warnings else "complete")
    coverage = not skipped and _matches_grid(rows, fixture, included, prefix=False)
    return WorkbookObservation(status, cells, sheets, missing, coverage)


def run_xlsx_fixture(
    source_bytes: bytes,
    source: dict[str, Any],
    reference: dict[str, Any],
    *,
    limits: ParserLimits | None = None,
) -> XlsxFixtureRun:
    fixture = prepare_xlsx_fixture(source_bytes, source, reference)
    limits = limits if limits is not None else ParserLimits()
    reply, failure = run_baseline_fixture_worker(
        source_bytes,
        filename="fixture.xlsx",
        media_type=source["media_type"],
        limits=limits,
    )
    if failure is None:
        assert reply is not None
        try:
            observation = _observe_reply(reply, fixture, limits)
        except ValidationError as error:
            failure = WorkerFailure("invalid_reply", str(error))
        else:
            return XlsxFixtureRun(
                fixture.source_sha256,
                limits,
                score_prepared_xlsx_fixture(fixture, observation),
                reply,
            )
    observation = WorkbookObservation(
        "timeout" if failure.category == "timeout" else "failed",
        missing_sheets=tuple(sheet.name for sheet in fixture.sheets),
    )
    return XlsxFixtureRun(
        fixture.source_sha256,
        limits,
        score_prepared_xlsx_fixture(fixture, observation),
        reply,
        failure,
    )
