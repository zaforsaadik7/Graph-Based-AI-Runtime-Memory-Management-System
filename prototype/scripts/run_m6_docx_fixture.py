"""Run a hand-checked DOCX fixture in the approved isolated Windows worker."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from run_m6_json_fixture import WorkerFailure, WorkerReply, run_baseline_fixture_worker
from score_m6_docx_fixture import (
    DOCX_MEDIA_TYPE,
    DocxFixtureScore,
    DocxUnit,
    PreparedDocxFixture,
    Status,
    prepare_docx_fixture,
    score_docx_units,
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

_CAP = "adapter_output_byte_limit_reached"
_DOCX_ROUTE = (InputFamily.DOCUMENT, "docx")


@dataclass(frozen=True)
class DocxFixtureRun:
    source_sha256: str
    limits: ParserLimits
    score: DocxFixtureScore
    reply: WorkerReply | None = None
    failure: WorkerFailure | None = None


def _read_block(block: ParseBlock, fixture: PreparedDocxFixture) -> DocxUnit:
    if (
        block.source_digest.algorithm != "sha256"
        or block.source_digest.value != fixture.source_sha256
        or block.kind != block.locator.kind
        or block.text is None
    ):
        raise ValidationError("DOCX block lacks a matching source digest, locator, or text")
    coords = block.locator.coordinates
    body = coords.get("body_order_index")
    if (
        type(body) is not int
        or not 0 <= body < len(fixture.body_kinds)
        or any(type(value) is not int or value < 0 for value in coords.values())
    ):
        raise ValidationError("DOCX block locator contains an invalid body position or coordinate")
    body_kind = fixture.body_kinds[body].rsplit("}", 1)[-1]
    if (
        block.kind == "docx_paragraph"
        and body_kind == "p"
        and coords.keys() == {"body_order_index", "paragraph_index"}
        and block.value is None
    ):
        return DocxUnit(("docx_paragraph", (coords["paragraph_index"],)), body, block.text)
    if (
        block.kind != "docx_table_row"
        or body_kind != "tbl"
        or coords.keys() != {"body_order_index", "table_index", "row_index"}
    ):
        raise ValidationError("DOCX block locator contradicts its body element type")
    value = _thaw_json(block.value)
    if (
        type(value) is not dict
        or value.keys() != {"table_index", "row_index", "cells"}
        or any(
            type(value[key]) is not int or value[key] != coords[key]
            for key in ("table_index", "row_index")
        )
        or type(value["cells"]) is not list
        or any(type(cell) is not str for cell in value["cells"])
        or block.text != "\t".join(value["cells"])
    ):
        raise ValidationError("DOCX row payload contradicts its cell or locator evidence")
    return DocxUnit(
        ("docx_table_row", (coords["table_index"], coords["row_index"])),
        body,
        tuple(value["cells"]),
    )


def _observe_reply(reply: WorkerReply, fixture: PreparedDocxFixture) -> DocxFixtureScore:
    detection, output, name, version = reply
    if not detection.supported or (name, version) != (
        DocumentAdapter.name,
        DocumentAdapter.version,
    ):
        raise ValidationError("Unexpected DOCX baseline adapter identity or route support")
    observed = tuple(_read_block(block, fixture) for block in output.blocks)
    positions = {unit.key for unit in observed}
    if len(positions) != len(observed) or not positions <= {unit.key for unit in fixture.units}:
        raise ValidationError("DOCX reply contains a duplicate or unknown structural location")
    if output.warnings == (_CAP,):
        count = len(observed)
        ledger = CompletenessLedger(
            unit_name="adapter_output_blocks",
            expected=None,
            attempted=count + 1,
            completed=count,
            skipped=1,
            failed=0,
            reasons=(_CAP,),
            verifiable=False,
        )
        if (
            output.status != ProcessingState.PARTIAL
            or output.completeness != (ledger,)
            or count >= len(fixture.units)
            or any(
                (got.key, got.body_index) != (want.key, want.body_index)
                for got, want in zip(observed, fixture.units[:count], strict=True)
            )
        ):
            raise ValidationError("DOCX output cap lacks a verified structural prefix")
        return score_docx_units(fixture, "capped", observed)

    children = len(fixture.body_kinds)
    ledger = CompletenessLedger(
        unit_name="docx_body_elements",
        expected=children,
        attempted=children,
        completed=children,
        skipped=0,
        failed=0,
        reasons=fixture.omissions,
        verifiable=True,
    )
    expected_status = ProcessingState.PARTIAL if fixture.omissions else ProcessingState.COMPLETE
    if (
        output.status != expected_status
        or output.warnings != fixture.omissions
        or output.completeness != (ledger,)
    ):
        raise ValidationError(
            "DOCX worker ledger or omission warnings disagree with the source inventory"
        )
    status = "expected_partial" if fixture.omissions else "complete"
    return score_docx_units(fixture, status, observed)


def run_docx_fixture(
    source_bytes: bytes,
    source: dict[str, Any],
    reference: dict[str, Any],
    *,
    limits: ParserLimits | None = None,
) -> DocxFixtureRun:
    fixture = prepare_docx_fixture(source_bytes, source, reference)
    limits = limits if limits is not None else ParserLimits()
    reply, failure = run_baseline_fixture_worker(
        source_bytes,
        filename="fixture.docx",
        media_type=DOCX_MEDIA_TYPE,
        limits=limits,
    )
    if failure is None:
        assert reply is not None
        if (reply.detection.family, reply.detection.subtype) != _DOCX_ROUTE:
            score = DocxFixtureScore("other_route", fixture.omissions)
            return DocxFixtureRun(fixture.source_sha256, limits, score, reply)
        try:
            score = _observe_reply(reply, fixture)
        except ValidationError as error:
            failure = WorkerFailure("invalid_reply", str(error))
        else:
            return DocxFixtureRun(fixture.source_sha256, limits, score, reply)
    status: Status = "failed"
    if failure.category in {"invalid_reply", "timeout"}:
        status = failure.category
    return DocxFixtureRun(
        fixture.source_sha256,
        limits,
        DocxFixtureScore(status, fixture.omissions),
        reply,
        failure,
    )
