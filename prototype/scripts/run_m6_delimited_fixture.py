"""Run CSV and TSV engineering fixtures in the isolated Windows baseline worker."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from run_m6_json_fixture import WorkerFailure, WorkerReply, run_baseline_fixture_worker
from score_m6_delimited_fixture import (
    DelimitedFixtureScore,
    PreparedDelimitedFixture,
    TableObservation,
    TableRow,
    prepare_delimited_fixture,
    row_width_warnings,
    score_prepared_delimited_fixture,
)
from validate_m6_reference_dataset import ValidationError

from memory_service.core.contracts import ProcessingState, _thaw_json
from memory_service.core.parsing.deterministic import DeterministicAdapter
from memory_service.core.parsing.models import (
    CompletenessLedger,
    InputFamily,
    ParseBlock,
    ParserLimits,
)

OUTPUT_CAP = "adapter_output_byte_limit_reached"


@dataclass(frozen=True)
class DelimitedFixtureRun:
    source_sha256: str
    limits: ParserLimits
    score: DelimitedFixtureScore
    reply: WorkerReply | None = None
    failure: WorkerFailure | None = None


def _observe_row(block: ParseBlock, source_sha256: str) -> TableRow:
    coordinates = block.locator.coordinates
    value = _thaw_json(block.value)
    if (
        block.source_digest.algorithm != "sha256"
        or block.source_digest.value != source_sha256
        or block.kind != "table_row"
        or block.locator.kind != "delimited_row"
        or set(coordinates)
        != {"row_index", "physical_line_start", "physical_line_end", "delimiter"}
        or type(value) is not dict
        or set(value) != {"row_index", "values", "candidate_header"}
    ):
        raise ValidationError("Table reply has invalid source, row, or locator evidence")
    index = coordinates["row_index"]
    start, end = coordinates["physical_line_start"], coordinates["physical_line_end"]
    delimiter = coordinates["delimiter"]
    cells, header = value["values"], value["candidate_header"]
    if (
        type(index) is not int
        or type(value["row_index"]) is not int
        or value["row_index"] != index
        or type(start) is not int
        or type(end) is not int
        or type(delimiter) is not str
        or delimiter not in {",", "\t", ";", "|"}
        or type(cells) is not list
        or any(type(cell) is not str for cell in cells)
        or type(header) is not bool
        or header != (index == 0)
    ):
        raise ValidationError("Table reply has invalid row coordinates, cell types, or header hint")
    return TableRow(index + 1, (start, end), tuple(cells), header, delimiter)


def _observe_reply(reply: WorkerReply, fixture: PreparedDelimitedFixture) -> TableObservation:
    detection, output, name, version = reply
    if (
        (detection.family, detection.subtype) != (InputFamily.TABLE, fixture.subtype)
        or not detection.supported
        or (name, version) != (DeterministicAdapter.name, DeterministicAdapter.version)
        or output.status not in {ProcessingState.COMPLETE, ProcessingState.PARTIAL}
    ):
        raise ValidationError("Unexpected baseline table identity, route, or status")
    rows = tuple(_observe_row(block, fixture.source_sha256) for block in output.blocks)
    count = len(rows)
    if output.warnings == (OUTPUT_CAP,):
        ledger = CompletenessLedger(
            unit_name="adapter_output_blocks",
            expected=None,
            attempted=count + 1,
            completed=count,
            skipped=1,
            failed=0,
            reasons=(OUTPUT_CAP,),
            verifiable=False,
        )
        if (
            output.status != ProcessingState.PARTIAL
            or output.completeness != (ledger,)
            or any(row.number != i for i, row in enumerate(rows, 1))
        ):
            raise ValidationError(
                "Table output-cap reply needs a verified row prefix and cap evidence"
            )
        return TableObservation("capped", rows, output.warnings)
    widths = row_width_warnings(rows)
    ledger = CompletenessLedger(
        unit_name="table_rows",
        expected=count,
        attempted=count,
        completed=count,
        skipped=0,
        failed=len(widths),
        reasons=widths,
        verifiable=True,
    )
    expected_status = ProcessingState.PARTIAL if widths else ProcessingState.COMPLETE
    if (
        output.status != expected_status
        or output.warnings != widths
        or output.completeness != (ledger,)
    ):
        raise ValidationError("Table reply contradicts returned rows and completeness evidence")
    return TableObservation("ragged" if widths else "complete", rows, output.warnings)


def run_delimited_fixture(
    source_bytes: bytes,
    source: dict[str, Any],
    reference: dict[str, Any],
    *,
    limits: ParserLimits | None = None,
) -> DelimitedFixtureRun:
    fixture = prepare_delimited_fixture(source_bytes, source, reference)
    limits = limits if limits is not None else ParserLimits()
    reply, failure = run_baseline_fixture_worker(
        source_bytes,
        filename=f"fixture.{fixture.subtype}",
        media_type=source["media_type"],
        limits=limits,
    )
    if failure is not None:
        observation = TableObservation("timeout" if failure.category == "timeout" else "failed")
    else:
        assert reply is not None
        try:
            observation = _observe_reply(reply, fixture)
            score = score_prepared_delimited_fixture(fixture, observation)
        except ValidationError as error:
            failure = WorkerFailure("invalid_reply", str(error))
            observation = TableObservation("failed")
        else:
            return DelimitedFixtureRun(fixture.source_sha256, limits, score, reply)
    score = score_prepared_delimited_fixture(fixture, observation)
    return DelimitedFixtureRun(fixture.source_sha256, limits, score, reply, failure)
