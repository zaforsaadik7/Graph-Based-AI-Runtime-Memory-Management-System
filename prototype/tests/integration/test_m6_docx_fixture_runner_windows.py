"""Independent DOCX scoring controls and tests of the live Windows worker."""

from __future__ import annotations

import hashlib
import os
import zipfile
from io import BytesIO
from pathlib import Path

import pytest

from memory_service.core.contracts import ContentDigest, Locator
from memory_service.core.parsing import isolated
from memory_service.core.parsing.document_adapters import DocumentAdapter
from memory_service.core.parsing.isolated import ParserCapacityError
from memory_service.core.parsing.models import (
    AdapterOutput,
    CompletenessLedger,
    Detection,
    ParseBlock,
    ParserLimits,
)
from memory_service.core.parsing.windows_launcher import BASELINE_RUNTIME_ID

WINDOWS = pytest.mark.skipif(os.name != "nt", reason="requires the Windows AppContainer")
CAP = "adapter_output_byte_limit_reached"
TEXT = "  বাংলা\t007\nNext  "
BODY = (TEXT, (("007", ""), ("A\tB", "line one\nline two"), ("007", "")), "", TEXT, "End")


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2] / "scripts"))
    import run_m6_docx_fixture

    return run_m6_docx_fixture


def zip_rewrite(data, replacements=None):
    replacements = replacements or {}
    output = BytesIO()
    with zipfile.ZipFile(BytesIO(data)) as source, zipfile.ZipFile(output, "w") as target:
        for name in source.namelist():
            content = source.read(name)
            if name in replacements:
                content = replacements[name](content)
            target.writestr(name, content)
    return output.getvalue()


def docx_case(*body, omitted=(), change_document=None, replacements=None):
    from docx import Document
    from docx.shared import Inches
    from PIL import Image
    from score_m6_docx_fixture import DOCX_MEDIA_TYPE, DOCX_PROTOCOL
    from score_m6_json_fixture import ENGINEERING_AUTHOR

    document = Document()
    units = []
    expected = []
    paragraph_index = table_index = 0
    for body_index, item in enumerate(body):
        if isinstance(item, str):
            if item == "":
                document.add_paragraph()
            else:
                paragraph = document.add_paragraph()
                paragraph.add_run(item[:2]).bold = True
                paragraph.add_run(item[2:])
            expected.append(
                (
                    "docx_paragraph",
                    {"paragraph_index": paragraph_index, "body_order_index": body_index},
                    item,
                )
            )
            paragraph_index += 1
        else:
            table = document.add_table(rows=len(item), cols=len(item[0]))
            for row_index, row in enumerate(item):
                for column, text in enumerate(row):
                    cell = table.cell(row_index, column)
                    if text == "line one\nline two":
                        cell.paragraphs[0].add_run("line one")
                        cell.add_paragraph("line two")
                    else:
                        cell.text = text
                expected.append(
                    (
                        "docx_table_row",
                        {
                            "table_index": table_index,
                            "row_index": row_index,
                            "body_order_index": body_index,
                        },
                        list(row),
                    )
                )
            table_index += 1
    if "header" in omitted:
        document.sections[0].header.paragraphs[0].text = "Header is outside body score"
    if "footer" in omitted:
        document.sections[0].footer.paragraphs[0].text = "Footer is outside body score"
    if "image" in omitted:
        image = BytesIO()
        Image.new("RGB", (4, 4), "blue").save(image, format="PNG")
        image.seek(0)
        document.add_picture(image, width=Inches(0.25))
        expected.append(
            (
                "docx_paragraph",
                {"paragraph_index": paragraph_index, "body_order_index": len(body)},
                "",
            )
        )
    if change_document is not None:
        change_document(document)

    for index, (kind, coordinates, value) in enumerate(expected):
        segment = {
            "segment_id": f"block-{index}",
            "ordinal": 0,
            "segment_type": kind,
            "verification_status": "verified",
            "expected_route_status": "returned",
            "structure": coordinates,
        }
        segment["exact_text" if isinstance(value, str) else "expected_value"] = value
        units.append(
            {
                "unit_id": f"unit-{index}",
                "unit_type": "record",
                "ordinal": index,
                "segments": [segment],
            }
        )
    output = BytesIO()
    document.save(output)
    data = zip_rewrite(output.getvalue(), replacements)
    identity = {
        "source_id": "isolated-docx-fixture",
        "sha256": hashlib.sha256(data).hexdigest(),
        "byte_length": len(data),
        "media_type": DOCX_MEDIA_TYPE,
        "input_family": "document",
        "subtype": "docx_body_and_table",
        "lineage_group_id": "isolated-docx-fixture",
        "provenance": "synthetic",
        "rights_status": "approved",
    }
    source = {**identity, "split": "calibration", "inclusion_status": "included"}
    reference = {
        "schema_version": "m6-parser-reference.v1",
        "annotation_id": "isolated-docx-label",
        "case_id": source["source_id"],
        "source": identity,
        "annotation": {
            "kind": "independent",
            "status": "frozen",
            "protocol_version": DOCX_PROTOCOL,
            "reviewer_id": ENGINEERING_AUTHOR,
            "created_at": "2026-12-08T00:00:00Z",
        },
        "evaluation": {
            "split": "calibration",
            "expected_support_status": "partial_by_design" if omitted else "supported",
        },
        "units": units,
    }
    return data, source, reference


def make_blocks(case):
    blocks = []
    for unit in case[2]["units"]:
        (segment,) = unit["segments"]
        kind = segment["segment_type"]
        coordinates = segment["structure"]
        if kind == "docx_table_row":
            cells = segment["expected_value"]
            text = "\t".join(cells)
            value = {
                "cells": cells,
                **{key: coordinates[key] for key in ("table_index", "row_index")},
            }
        else:
            text, value = segment["exact_text"], None
        blocks.append(
            ParseBlock(
                block_id=unit["unit_id"],
                kind=kind,
                text=text,
                value=value,
                locator=Locator(kind=kind, coordinates=coordinates),
                source_digest=ContentDigest(algorithm="sha256", value=case[1]["sha256"]),
                run_id="isolated-docx-worker",
                selector_version="m6-locator.v1",
            )
        )
    return blocks


def make_reply(runner, blocks, *, body_children=6, capped=False):
    count = len(blocks)
    warnings = (CAP,) if capped else ()
    ledger = CompletenessLedger(
        unit_name="adapter_output_blocks" if capped else "docx_body_elements",
        expected=None if capped else body_children,
        attempted=count + 1 if capped else body_children,
        completed=count if capped else body_children,
        skipped=int(capped),
        failed=0,
        reasons=warnings,
        verifiable=not capped,
    )
    return runner.WorkerReply(
        Detection(family="document", subtype="docx", supported=True, confidence=0.99),
        AdapterOutput(
            blocks=tuple(blocks),
            completeness=(ledger,),
            warnings=warnings,
            status="partial" if capped else "complete",
        ),
        DocumentAdapter.name,
        DocumentAdapter.version,
    )


def run_control(runner, monkeypatch, case, reply):
    def worker(data, **kwargs):
        assert data is case[0]
        assert kwargs == {
            "filename": "fixture.docx",
            "media_type": case[1]["media_type"],
            "limits": ParserLimits(),
        }
        return reply, None

    monkeypatch.setattr(runner, "run_baseline_fixture_worker", worker)
    return runner.run_docx_fixture(*case)


@WINDOWS
def test_live_docx_preserves_rows_empty_cells_and_literal_paragraphs(runner):
    case = docx_case(*BODY)
    result = runner.run_docx_fixture(*case)
    assert result.failure is None and result.score.route_match and result.score.body_coverage_match
    assert result.score.unit_counts == {"exact": 7} and result.score.exact_unit_fraction == 1
    assert result.score.emission_order_match and all(
        unit.location_match for unit in result.score.units
    )
    assert result.score.evidence_grade == "engineering_fixture" and not result.score.publishable
    assert result.reply.detection.family == "document" and result.reply.detection.subtype == "docx"
    blocks = result.reply.output.blocks
    assert blocks[0].text == blocks[5].text == TEXT and blocks[4].text == ""
    assert [tuple(block.value["cells"]) for block in blocks[1:4]] == list(BODY[1])
    (ledger,) = result.reply.output.completeness
    assert ledger.unit_name == "docx_body_elements" and ledger.completed == 6 and len(blocks) == 7


@WINDOWS
@pytest.mark.parametrize(
    ("omitted", "warning"),
    [
        ("header", "docx_header_part_not_parsed"),
        ("footer", "docx_footer_part_not_parsed"),
        ("image", "embedded_images_not_ocr_parsed:1"),
    ],
)
def test_live_known_omissions_preserve_body_score(runner, omitted, warning):
    case = docx_case("Body remains", omitted=(omitted,))
    result = runner.run_docx_fixture(*case)
    assert result.failure is None and result.score.observed_status == "expected_partial"
    assert result.score.route_match and result.score.body_coverage_match
    assert result.score.unit_counts == {"exact": 2 if omitted == "image" else 1}
    assert result.score.source_omissions == result.reply.output.warnings == (warning,)
    if omitted == "image":
        assert result.reply.output.blocks[1].text == ""


@WINDOWS
@pytest.mark.parametrize("retained", [0, 1])
def test_live_caps_keep_only_the_evidenced_prefix_and_source_omissions(runner, retained):
    long = "Wa" * 8192
    body = ("small", long) if retained else (long, "small")
    case = docx_case(*body, omitted=("header",))
    capped = runner.run_docx_fixture(*case, limits=ParserLimits(max_output_bytes=4096))
    assert capped.failure is None and capped.score.observed_status == "capped"
    assert not capped.score.route_match and not capped.score.body_coverage_match
    assert capped.score.source_omissions == ("docx_header_part_not_parsed",)
    assert capped.reply.output.warnings == (CAP,) and len(capped.reply.output.blocks) == retained
    assert capped.score.exact_unit_fraction == retained / 2
    assert [unit.status for unit in capped.score.units] == ["exact"] * retained + ["missing"] * (
        2 - retained
    )
    full = runner.run_docx_fixture(*case)
    assert full.failure is None and full.source_sha256 == capped.source_sha256
    assert full.score.observed_status == "expected_partial" and full.score.body_coverage_match
    assert full.score.unit_counts == {"exact": 2}


@WINDOWS
def test_real_docx_timeout_reaps_worker_and_allows_retry(runner, monkeypatch):
    isolated._get_profile(isolated._resolve_worker_runtime(BASELINE_RUNTIME_ID))
    real_launch = isolated.create_worker_process
    exits = []

    class ObservedWorker:
        def __init__(self, worker):
            self.worker = worker

        def __getattr__(self, name):
            return getattr(self.worker, name)

        def close(self):
            try:
                exits.append(self.worker.exit_code() if self.worker.wait(0) else None)
            finally:
                self.worker.close()

    def launch_stall(**kwargs):
        kwargs["arguments"] = (*kwargs["arguments"][:-1], "import time; time.sleep(15)")
        return ObservedWorker(real_launch(**kwargs))

    case = docx_case(*BODY)
    with monkeypatch.context() as patch:
        patch.setattr(isolated, "create_worker_process", launch_stall)
        result = runner.run_docx_fixture(*case, limits=ParserLimits(max_parser_seconds=3))
    assert result.failure.category == result.score.observed_status == "timeout"
    assert result.failure.deadline_phase == "exchange" and result.reply is None
    assert len(exits) == 1 and exits[0] not in {None, 0}
    assert result.score.unit_counts is None and result.score.exact_unit_fraction is None
    with isolated.parser_capacity_slot(), isolated.parser_capacity_slot():
        with pytest.raises(ParserCapacityError), isolated.parser_capacity_slot():
            pytest.fail("a third slot was available")
    retry = runner.run_docx_fixture(*case)
    assert retry.failure is None and retry.source_sha256 == result.source_sha256
    assert retry.score.body_coverage_match and retry.score.unit_counts == {"exact": 7}


@pytest.mark.parametrize(
    "change", ["drop_empty_cell", "redistribute_tab", "reorder", "omit_row", "move_location"]
)
def test_hand_checked_content_order_location_and_coverage_are_independent(
    runner, monkeypatch, change
):
    case = docx_case(*BODY)
    blocks = make_blocks(case)
    if change in {"drop_empty_cell", "redistribute_tab"}:
        index = 1 if change == "drop_empty_cell" else 2
        cells = ["007"] if index == 1 else ["A", "B\tline one\nline two"]
        value = {**blocks[index].value, "cells": cells}
        blocks[index] = blocks[index].model_copy(update={"value": value, "text": "\t".join(cells)})
    elif change == "reorder":
        blocks[0], blocks[-1] = blocks[-1], blocks[0]
    elif change == "omit_row":
        blocks.pop(2)
    else:
        coords = {**blocks[0].locator.coordinates, "body_order_index": 3}
        blocks[0] = blocks[0].model_copy(
            update={"locator": Locator(kind="docx_paragraph", coordinates=coords)}
        )
    result = run_control(runner, monkeypatch, case, make_reply(runner, blocks))
    assert result.failure is None and result.score.route_match
    if change in {"drop_empty_cell", "redistribute_tab"}:
        assert result.score.unit_counts == {"exact": 6, "changed": 1}
    elif change == "omit_row":
        assert result.score.unit_counts == {"exact": 6, "missing": 1}
        assert result.score.exact_unit_fraction == pytest.approx(6 / 7)
    else:
        assert result.score.unit_counts == {"exact": 7}
    assert result.score.body_coverage_match is (change != "omit_row")
    assert result.score.emission_order_match is (change != "reorder")
    assert result.score.units[0].location_match is (change != "move_location")


@pytest.mark.parametrize(
    "fault",
    [
        "digest",
        "duplicate",
        "unknown",
        "section_position",
        "wrong_worker",
        "payload_coords",
        "bad_count",
        "false_cap",
        "wrong_prefix",
    ],
)
def test_invalid_docx_receipts_earn_no_content_score(runner, monkeypatch, fault):
    case = docx_case(*BODY)
    blocks = make_blocks(case)
    if fault == "digest":
        blocks[0] = blocks[0].model_copy(
            update={"source_digest": ContentDigest(algorithm="sha256", value="0" * 64)}
        )
    elif fault == "duplicate":
        blocks[1] = blocks[0]
    elif fault in {"unknown", "section_position"}:
        coords = dict(blocks[0].locator.coordinates)
        if fault == "unknown":
            coords["paragraph_index"] = 1000
        else:
            coords["body_order_index"] = 5
        blocks[0] = blocks[0].model_copy(
            update={"locator": Locator(kind="docx_paragraph", coordinates=coords)}
        )
    elif fault == "payload_coords":
        blocks[1] = blocks[1].model_copy(update={"value": {**blocks[1].value, "row_index": 2}})
    reply = make_reply(runner, blocks, body_children=7 if fault == "bad_count" else 6)
    if fault == "wrong_worker":
        reply = reply._replace(adapter_version="different")
    elif fault == "wrong_prefix":
        reply = make_reply(runner, [blocks[1]], capped=True)
    elif fault == "false_cap":
        reply = make_reply(runner, blocks[:1], capped=True)
        (ledger,) = reply.output.completeness
        reply = reply._replace(
            output=reply.output.model_copy(
                update={"completeness": (ledger.model_copy(update={"skipped": 0}),)}
            )
        )
    result = run_control(runner, monkeypatch, case, reply)
    assert result.failure.category == result.score.observed_status == "invalid_reply"
    assert result.reply is reply and result.score.unit_counts is None
    assert result.score.exact_unit_fraction is None and result.score.body_coverage_match is None


@pytest.mark.parametrize(
    "scenario",
    [
        "merged",
        "nested",
        "omitted_grid",
        "page_break",
        "field",
        "tracked_change",
        "note_anchor",
        "comment_anchor",
    ],
)
def test_unsupported_body_structures_stop_before_worker(runner, monkeypatch, scenario):
    from docx.oxml import OxmlElement
    from score_m6_docx_fixture import UnsupportedDocxProfile

    def edit(document):
        if scenario == "merged":
            document.tables[0].cell(0, 0).merge(document.tables[0].cell(0, 1))
        elif scenario == "nested":
            document.tables[0].cell(0, 1).add_table(rows=1, cols=1)
        elif scenario == "omitted_grid":
            row = document.tables[0].rows[0]._tr
            row.remove(row.tc_lst[-1])
        elif scenario == "page_break":
            document.add_page_break()
        elif scenario == "field":
            document.paragraphs[0]._p.append(OxmlElement("w:fldSimple"))
        elif scenario == "note_anchor":
            document.paragraphs[0].runs[0]._r.append(OxmlElement("w:footnoteReference"))
        elif scenario == "comment_anchor":
            document.paragraphs[0]._p.append(OxmlElement("w:commentRangeStart"))
        else:
            document.paragraphs[0]._p.append(OxmlElement("w:ins"))

    case = docx_case(*BODY, change_document=edit)
    monkeypatch.setattr(
        runner, "run_baseline_fixture_worker", lambda *args, **kwargs: pytest.fail("worker started")
    )
    with pytest.raises(UnsupportedDocxProfile):
        runner.run_docx_fixture(*case)


@pytest.mark.parametrize(
    "fault",
    [
        "wrong_relationship",
        "wrong_content_type",
        "wrong_hash",
        "wrong_text",
        "wrong_cell",
        "wrong_reference_location",
        "alternate_unit_location",
        "alternate_segment_location",
        "wrong_support",
        "draft",
        "doctype",
    ],
)
def test_unverified_package_or_reference_stops_before_worker(runner, monkeypatch, fault):
    replacements = {}
    if fault == "wrong_relationship":
        replacements["_rels/.rels"] = lambda data: data.replace(
            b'Target="word/document.xml"', b'Target="word/not-the-main.xml"'
        )
    elif fault == "wrong_content_type":
        replacements["[Content_Types].xml"] = lambda data: data.replace(
            b"wordprocessingml.document.main+xml", b"wordprocessingml.template.main+xml"
        )
    elif fault == "doctype":
        replacements["word/document.xml"] = lambda data: data.replace(
            b"?>", b"?><!DOCTYPE w:document>", 1
        )
    case = docx_case(*BODY, replacements=replacements)
    source, reference = case[1:]
    (paragraph,) = reference["units"][0]["segments"]
    (row,) = reference["units"][1]["segments"]
    if fault == "wrong_hash":
        source["sha256"] = reference["source"]["sha256"] = "0" * 64
    elif fault == "wrong_text":
        paragraph["exact_text"] = "different"
    elif fault == "wrong_cell":
        row["expected_value"].pop()
    elif fault == "wrong_reference_location":
        paragraph["structure"]["body_order_index"] = 2
    elif fault == "alternate_unit_location":
        reference["units"][0]["locator"] = {"scheme": "source_order", "start": 2}
    elif fault == "alternate_segment_location":
        paragraph["locator"] = {"scheme": "source_order", "start": 2}
    elif fault == "wrong_support":
        reference["evaluation"]["expected_support_status"] = "partial_by_design"
    elif fault == "draft":
        reference["annotation"]["status"] = "draft"
    monkeypatch.setattr(
        runner, "run_baseline_fixture_worker", lambda *args, **kwargs: pytest.fail("worker started")
    )
    with pytest.raises(runner.ValidationError):
        runner.run_docx_fixture(*case)


@pytest.mark.parametrize("target", [b"media/missing.png", b"../missing.png"])
def test_picture_relationship_must_resolve_to_an_internal_media_part(runner, monkeypatch, target):
    case = docx_case(
        "Body text",
        omitted=("image",),
        replacements={
            "word/_rels/document.xml.rels": lambda data: data.replace(b"media/image1.png", target)
        },
    )
    monkeypatch.setattr(
        runner, "run_baseline_fixture_worker", lambda *args, **kwargs: pytest.fail("worker started")
    )
    with pytest.raises(runner.ValidationError, match="does not name a package media part"):
        runner.run_docx_fixture(*case)


def test_oversize_fixture_stops_before_hash_or_package_work(runner, monkeypatch):
    import score_m6_docx_fixture as scorer

    monkeypatch.setattr(
        scorer,
        "_validate_fixture",
        lambda *args, **kwargs: pytest.fail("started hash verification"),
    )
    monkeypatch.setattr(scorer, "_MAX_PACKAGE_BYTES", 16)
    with pytest.raises(runner.ValidationError, match="package exceeds its size limit"):
        runner.run_docx_fixture(b"0" * 17, {}, {})


def test_direct_score_cannot_turn_timeout_into_zero(runner):
    fixture = runner.prepare_docx_fixture(*docx_case("Body text"))
    with pytest.raises(runner.ValidationError, match="completed or verified capped reply"):
        runner.score_docx_units(fixture, "timeout", ())
