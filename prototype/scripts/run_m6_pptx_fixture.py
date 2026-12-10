"""Score PPTX fixtures from the approved isolated Windows baseline worker."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from run_m6_json_fixture import WorkerFailure, WorkerReply, run_baseline_fixture_worker
from score_m6_pptx_fixture import (
    PPTX_MEDIA_TYPE,
    PptxFixtureScore,
    PptxUnit,
    PreparedPptxFixture,
    Status,
    prepare_pptx_fixture,
    score_pptx_units,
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

_ROUTE = (InputFamily.DOCUMENT, "pptx")
_WIRE_CAP = "adapter_output_byte_limit_reached"
_SLIDE_CAP = "slide_limit_reached"
_COORDINATE_FIELDS = {
    "slide_index",
    "slide_number_one_based",
    "shape_index",
    "shape_id",
    "x_emu",
    "y_emu",
    "width_emu",
    "height_emu",
}


@dataclass(frozen=True)
class PptxFixtureRun:
    source_sha256: str
    limits: ParserLimits
    score: PptxFixtureScore
    reply: WorkerReply | None = None
    failure: WorkerFailure | None = None


def _read_block(block: ParseBlock, fixture: PreparedPptxFixture, max_slides: int) -> PptxUnit:
    coords = block.locator.coordinates
    if (
        block.source_digest.algorithm != "sha256"
        or block.source_digest.value != fixture.source_sha256
        or block.locator.kind != "pptx_shape"
        or coords.keys() != _COORDINATE_FIELDS | {"coordinate_unit"}
        or coords["coordinate_unit"] != "EMU"
        or any(type(coords[key]) is not int for key in _COORDINATE_FIELDS)
    ):
        raise ValidationError("PPTX block lacks matching source and shape locator evidence")
    slide, shape_index, shape_id = coords["slide_index"], coords["shape_index"], coords["shape_id"]
    size = (coords["width_emu"], coords["height_emu"])
    if (
        not 0 <= slide < max_slides
        or coords["slide_number_one_based"] != slide + 1
        or not 0 <= shape_index < fixture.slides[slide].shape_count
        or shape_id <= 0
        or min(size) < 0
    ):
        raise ValidationError("PPTX block claims an invalid slide or shape position")
    geometry = (coords["x_emu"], coords["y_emu"], *size)
    if block.kind == "pptx_text" and block.text is not None and block.value is None:
        return PptxUnit((slide, shape_id), shape_index, geometry, block.text)
    value = _thaw_json(block.value)
    if (
        block.kind != "pptx_table"
        or block.text is not None
        or type(value) is not dict
        or value.keys() != {"rows"}
    ):
        raise ValidationError("PPTX block has an inconsistent text or table payload")
    rows = value["rows"]
    if type(rows) is not list or any(
        type(row) is not list or any(type(cell) is not str for cell in row) for row in rows
    ):
        raise ValidationError("PPTX table payload must contain an ordered matrix of cell strings")
    return PptxUnit((slide, shape_id), shape_index, geometry, tuple(tuple(row) for row in rows))


def _observe_reply(
    reply: WorkerReply, fixture: PreparedPptxFixture, limits: ParserLimits
) -> PptxFixtureScore:
    detection, output, name, version = reply
    if not detection.supported or (name, version) != (
        DocumentAdapter.name,
        DocumentAdapter.version,
    ):
        raise ValidationError("Unexpected PPTX baseline adapter identity or route support")
    admitted = fixture.slides[: limits.max_pages]
    eligible = tuple(unit for slide in admitted for unit in slide.units)
    expected = {unit.key: unit.kind for unit in eligible}
    observed = tuple(_read_block(block, fixture, len(admitted)) for block in output.blocks)
    if len({unit.key for unit in observed}) != len(observed) or any(
        expected.get(unit.key) != unit.kind for unit in observed
    ):
        raise ValidationError(
            "PPTX reply contains duplicate, ineligible or unknown shape identities"
        )
    if output.warnings == (_WIRE_CAP,):
        count = len(observed)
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
            or count >= len(eligible)
            or any(
                (actual.key, actual.shape_index) != (original.key, original.shape_index)
                for actual, original in zip(observed, eligible[:count], strict=True)
            )
        ):
            raise ValidationError("PPTX output cap lacks a verified prefix inside the slide limit")
        return score_pptx_units(fixture, "output_cap", observed)

    skipped_slides = len(fixture.slides) - len(admitted)
    warnings = tuple(
        item.worker_warning
        for slide in admitted
        for item in slide.omissions
        if item.worker_warning is not None
    )
    skipped_shapes = len(warnings)
    if skipped_slides:
        warnings += (_SLIDE_CAP,)
    shapes = sum(slide.shape_count for slide in admitted)
    slide_ledger = CompletenessLedger(
        unit_name="pptx_slides",
        expected=len(fixture.slides),
        attempted=len(admitted),
        completed=len(admitted),
        skipped=skipped_slides,
        failed=0,
        reasons=warnings,
        verifiable=True,
    )
    shape_ledger = CompletenessLedger(
        unit_name="pptx_shapes",
        expected=shapes,
        attempted=shapes,
        completed=shapes - skipped_shapes,
        skipped=skipped_shapes,
        failed=0,
        reasons=warnings,
        verifiable=True,
    )
    expected_status = ProcessingState.PARTIAL if warnings else ProcessingState.COMPLETE
    if (
        output.status != expected_status
        or output.warnings != warnings
        or output.completeness != (slide_ledger, shape_ledger)
    ):
        raise ValidationError(
            "PPTX worker ledgers or warnings disagree with the admitted slide inventory"
        )
    status = "slide_cap" if skipped_slides else "expected_partial" if warnings else "complete"
    return score_pptx_units(fixture, status, observed)


def run_pptx_fixture(
    source_bytes: bytes,
    source: dict[str, Any],
    reference: dict[str, Any],
    *,
    limits: ParserLimits | None = None,
) -> PptxFixtureRun:
    fixture = prepare_pptx_fixture(source_bytes, source, reference)
    limits = limits if limits is not None else ParserLimits()
    reply, failure = run_baseline_fixture_worker(
        source_bytes,
        filename="fixture.pptx",
        media_type=PPTX_MEDIA_TYPE,
        limits=limits,
    )
    if failure is None:
        assert reply is not None
        if (reply.detection.family, reply.detection.subtype) != _ROUTE:
            return PptxFixtureRun(
                fixture.source_sha256,
                limits,
                PptxFixtureScore("other_route", fixture.omissions),
                reply,
            )
        try:
            score = _observe_reply(reply, fixture, limits)
        except ValidationError as error:
            failure = WorkerFailure("invalid_reply", str(error))
        else:
            return PptxFixtureRun(fixture.source_sha256, limits, score, reply)
    status: Status = "failed"
    if failure.category in {"invalid_reply", "timeout"}:
        status = failure.category
    return PptxFixtureRun(
        fixture.source_sha256,
        limits,
        PptxFixtureScore(status, fixture.omissions),
        reply,
        failure,
    )
