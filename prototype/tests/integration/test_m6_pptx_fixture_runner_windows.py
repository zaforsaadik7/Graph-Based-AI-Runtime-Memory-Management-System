"""Hand-checked PPTX scoring and live isolated Windows worker controls."""

from __future__ import annotations

import hashlib
import os
import zipfile
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree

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
TABLE = (("007", ""), ("বাংলা\vআরও", "one\ntwo"))
TEXT = " বাংলা\t007\vSoft\nParagraph  "
PICTURE, GROUP, CHART = object(), object(), object()
CAP = "adapter_output_byte_limit_reached"
P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2] / "scripts"))
    import run_m6_pptx_fixture

    return run_m6_pptx_fixture


def _put_shape(slide, item, x, y, width, height):
    from PIL import Image
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE

    if item is PICTURE:
        picture = BytesIO()
        Image.new("RGB", (4, 4), "blue").save(picture, format="PNG")
        picture.seek(0)
        return slide.shapes.add_picture(picture, x, y, width, height), None
    if item is GROUP:
        group = slide.shapes.add_group_shape()
        group.shapes.add_textbox(x, y, width, height).text = "Text inside unsupported group"
        return group, None
    if item is CHART:
        data = CategoryChartData()
        data.categories = ["A", "B"]
        data.add_series("Count", (1, 2))
        shape = slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, x, y, width, height, data)
        return shape, None
    if isinstance(item, str):
        shape = slide.shapes.add_textbox(x, y, width, height)
        shape.text = item
        return shape, item if item.strip() else None
    shape = slide.shapes.add_table(len(item), len(item[0]), x, y, width, height)
    for row_index, row in enumerate(item):
        for column, text in enumerate(row):
            shape.table.cell(row_index, column).text = text
    return shape, [list(row) for row in item]


def _rewrite(data, transforms):
    output = BytesIO()
    with zipfile.ZipFile(BytesIO(data)) as source, zipfile.ZipFile(output, "w") as target:
        for name in source.namelist():
            content = source.read(name)
            target.writestr(name, transforms[name](content) if name in transforms else content)
    return output.getvalue()


def deck_case(*slides, notes=None, order=None, root_targets=False, edit=None, transforms=None):
    from pptx import Presentation
    from score_m6_json_fixture import ENGINEERING_AUTHOR
    from score_m6_pptx_fixture import PPTX_MEDIA_TYPE, PPTX_PROTOCOL

    notes = notes or {}
    transforms = dict(transforms or {})
    presentation = Presentation()
    shape_labels = []
    for slide_index, items in enumerate(slides):
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        labels = []
        for index, item in enumerate(items):
            x, y, width, height = -1200 + index * 2000, 10000 - index * 1000, 2400000, 500000
            shape, content = _put_shape(slide, item, x, y, width, height)
            if content is not None:
                labels.append((index, shape.shape_id, (x, y, width, height), content))
        shape_labels.append(labels)
        if slide_index in notes:
            slide.notes_slide.notes_text_frame.text = notes[slide_index]
    if edit is not None:
        edit(presentation)
    if order is None:
        order = list(range(len(slides)))
    else:

        def reorder(data):
            root = ElementTree.fromstring(data)
            ids = root.find(f"{P}sldIdLst")
            original = list(ids)
            for item in original:
                ids.remove(item)
            for index in order:
                ids.append(original[index])
            return ElementTree.tostring(root, encoding="utf-8", xml_declaration=True)

        transforms["ppt/presentation.xml"] = reorder
    if root_targets:
        transforms["ppt/_rels/presentation.xml.rels"] = lambda model: model.replace(
            b'Target="slides/', b'Target="/ppt/slides/'
        )
        for number in range(1, len(slides) + 1):
            transforms[f"ppt/slides/_rels/slide{number}.xml.rels"] = lambda model: model.replace(
                b'Target="../notesSlides/', b'Target="/ppt/notesSlides/'
            )
    output = BytesIO()
    presentation.save(output)
    data = _rewrite(output.getvalue(), transforms)
    units = []
    for slide_index, original_slide in enumerate(order):
        for shape_index, shape_id, (x, y, width, height), content in shape_labels[original_slide]:
            ordinal = len(units)
            segment = {
                "segment_id": f"shape-{ordinal}",
                "ordinal": 0,
                "segment_type": "pptx_text" if isinstance(content, str) else "pptx_table",
                "verification_status": "verified",
                "expected_route_status": "returned",
                "structure": {
                    "slide_index": slide_index,
                    "slide_number_one_based": slide_index + 1,
                    "shape_index": shape_index,
                    "shape_id": shape_id,
                    "x_emu": x,
                    "y_emu": y,
                    "width_emu": width,
                    "height_emu": height,
                    "coordinate_unit": "EMU",
                },
            }
            segment["exact_text" if isinstance(content, str) else "expected_value"] = content
            units.append(
                {
                    "unit_id": f"unit-{ordinal}",
                    "unit_type": "record",
                    "ordinal": ordinal,
                    "segments": [segment],
                }
            )
    identity = {
        "source_id": "isolated-pptx-fixture",
        "sha256": hashlib.sha256(data).hexdigest(),
        "byte_length": len(data),
        "media_type": PPTX_MEDIA_TYPE,
        "input_family": "document",
        "subtype": "pptx_slides_table_notes",
        "lineage_group_id": "isolated-pptx-fixture",
        "provenance": "synthetic",
        "rights_status": "approved",
    }
    partial = any(item in (PICTURE, GROUP, CHART) for slide in slides for item in slide) or any(
        text.strip() for text in notes.values()
    )
    source = {**identity, "split": "calibration", "inclusion_status": "included"}
    reference = {
        "schema_version": "m6-parser-reference.v1",
        "annotation_id": "isolated-pptx-label",
        "case_id": identity["source_id"],
        "source": identity,
        "evaluation": {
            "split": "calibration",
            "expected_support_status": "partial_by_design" if partial else "supported",
        },
        "annotation": {
            "kind": "independent",
            "status": "frozen",
            "protocol_version": PPTX_PROTOCOL,
            "reviewer_id": ENGINEERING_AUTHOR,
            "created_at": "2026-12-08T00:00:00Z",
        },
        "units": units,
    }
    return data, source, reference


def blocks_for(case):
    result = []
    for unit in case[2]["units"]:
        (segment,) = unit["segments"]
        result.append(
            ParseBlock(
                block_id=unit["unit_id"],
                kind=segment["segment_type"],
                text=segment.get("exact_text"),
                value={"rows": segment["expected_value"]} if "expected_value" in segment else None,
                locator=Locator(kind="pptx_shape", coordinates=segment["structure"]),
                source_digest=ContentDigest(algorithm="sha256", value=case[1]["sha256"]),
                run_id="isolated-pptx-worker",
                selector_version="m6-locator.v1",
            )
        )
    return result


def reply_for(runner, blocks, *, slides=2, shapes=6, capped=False):
    count = len(blocks)
    if capped:
        warnings = (CAP,)
        ledgers = (
            CompletenessLedger(
                unit_name="adapter_output_blocks",
                expected=None,
                attempted=count + 1,
                completed=count,
                skipped=1,
                failed=0,
                reasons=warnings,
                verifiable=False,
            ),
        )
    else:
        warnings = ()
        ledgers = tuple(
            CompletenessLedger(
                unit_name=unit,
                expected=amount,
                attempted=amount,
                completed=amount,
                skipped=0,
                failed=0,
                verifiable=True,
            )
            for unit, amount in (("pptx_slides", slides), ("pptx_shapes", shapes))
        )
    return runner.WorkerReply(
        Detection(family="document", subtype="pptx", supported=True, confidence=0.99),
        AdapterOutput(
            blocks=tuple(blocks),
            status="partial" if capped else "complete",
            warnings=warnings,
            completeness=ledgers,
        ),
        DocumentAdapter.name,
        DocumentAdapter.version,
    )


def run_control(runner, monkeypatch, case, reply, *, limits=None):
    limits = limits or ParserLimits()

    def worker(data, **kwargs):
        assert data is case[0]
        assert kwargs == {
            "filename": "fixture.pptx",
            "media_type": case[1]["media_type"],
            "limits": limits,
        }
        return reply, None

    monkeypatch.setattr(runner, "run_baseline_fixture_worker", worker)
    return runner.run_pptx_fixture(*case, limits=limits)


@WINDOWS
@pytest.mark.parametrize("root_targets", [False, True])
def test_live_pptx_follows_deck_order_and_preserves_exact_cells_and_breaks(runner, root_targets):
    case = deck_case(
        (TEXT, " ", TABLE, "Marker"), (TEXT, "Other"), order=[1, 0], root_targets=root_targets
    )
    result = runner.run_pptx_fixture(*case)
    assert result.failure is None and result.score.route_match and result.score.coverage_match
    assert result.score.unit_counts == {"exact": 5} and result.score.exact_unit_fraction == 1
    assert (
        result.score.slide_order_match
        and result.score.shape_order_match
        and not result.score.publishable
    )
    assert all(unit.shape_index_match and unit.geometry_match for unit in result.score.units)
    blocks = result.reply.output.blocks
    assert blocks[0].text == blocks[2].text == TEXT and blocks[0].locator.coordinates["x_emu"] < 0
    assert blocks[0].locator.coordinates["shape_id"] == blocks[2].locator.coordinates["shape_id"]
    assert blocks[3].locator.coordinates["shape_index"] == 2
    assert tuple(tuple(row) for row in blocks[3].value["rows"]) == TABLE
    slides, shapes = result.reply.output.completeness
    assert slides.completed == 2 and shapes.completed == 6 and len(blocks) == 5


@WINDOWS
def test_live_graphics_and_authored_notes_remain_visible_beside_exact_body(runner):
    case = deck_case(
        (PICTURE, "first", GROUP, CHART, PICTURE),
        ("second",),
        notes={0: "Authored speaker notes", 1: ""},
    )
    result = runner.run_pptx_fixture(*case)
    assert result.failure is None and result.score.route_match and result.score.coverage_match
    assert result.score.observed_status == "expected_partial" and result.score.unit_counts == {
        "exact": 2
    }
    assert [(item.slide_index, item.kind) for item in result.score.source_omissions] == [
        (0, "picture"),
        (0, "group"),
        (0, "chart"),
        (0, "picture"),
        (0, "speaker_notes"),
    ]
    assert result.reply.output.warnings == (
        "slide_1_picture_not_ocr_parsed",
        "slide_1_nontext_graphic_not_parsed:GROUP (6)",
        "slide_1_nontext_graphic_not_parsed:CHART (3)",
        "slide_1_picture_not_ocr_parsed",
    )
    assert result.reply.output.completeness[1].skipped == 4


@WINDOWS
def test_live_notes_are_reported_without_a_worker_warning(runner):
    case = deck_case(("first",), ("second",), notes={0: "", 1: "Remember 007"}, root_targets=True)
    result = runner.run_pptx_fixture(*case)
    assert result.failure is None and result.reply.output.status == "complete"
    assert not result.reply.output.warnings and result.score.observed_status == "complete"
    assert result.score.unit_counts == {"exact": 2}
    (omitted,) = result.score.source_omissions
    assert (omitted.kind, omitted.slide_index, omitted.worker_warning) == ("speaker_notes", 1, None)


@WINDOWS
def test_live_blank_shapes_have_no_content_denominator(runner):
    case = deck_case((" \t", ""), ())
    result = runner.run_pptx_fixture(*case)
    assert result.failure is None and result.score.route_match and result.score.coverage_match
    assert result.reply.output.completeness[1].completed == 2 and not result.reply.output.blocks
    assert result.score.unit_counts == {} and result.score.exact_unit_fraction is None


@WINDOWS
def test_live_native_slide_limit_counts_only_admitted_shapes_and_all_eligible_units(runner):
    case = deck_case(("first", " ", PICTURE), ("later", TABLE), notes={1: "later note"})
    result = runner.run_pptx_fixture(*case, limits=ParserLimits(max_pages=1))
    assert result.failure is None and result.score.observed_status == "slide_cap"
    assert result.score.unit_counts == {"exact": 1, "missing": 2} and not result.score.route_match
    assert result.score.exact_unit_fraction == pytest.approx(1 / 3)
    slide_ledger, shape_ledger = result.reply.output.completeness
    assert (slide_ledger.expected, slide_ledger.completed, slide_ledger.skipped) == (2, 1, 1)
    assert (shape_ledger.expected, shape_ledger.completed, shape_ledger.skipped) == (3, 2, 1)
    assert [item.kind for item in result.score.source_omissions] == ["picture", "speaker_notes"]


@WINDOWS
@pytest.mark.parametrize("max_pages", [1, 2])
@pytest.mark.parametrize("retained", [0, 1])
def test_live_output_caps_with_and_without_slide_cap(runner, retained, max_pages):
    long = "Zo" * 8192
    first = (PICTURE, "small", long) if retained else (PICTURE, long, "small")
    case = deck_case(first, ("later",), notes={1: "Keep these notes visible"})
    result = runner.run_pptx_fixture(
        *case, limits=ParserLimits(max_pages=max_pages, max_output_bytes=4096)
    )
    assert result.failure is None and result.score.observed_status == "output_cap"
    assert len(result.reply.output.blocks) == retained and result.reply.output.warnings == (CAP,)
    assert result.score.exact_unit_fraction == pytest.approx(retained / 3)
    assert [unit.status for unit in result.score.units] == ["exact"] * retained + ["missing"] * (
        3 - retained
    )
    assert [item.kind for item in result.score.source_omissions] == ["picture", "speaker_notes"]
    retry = runner.run_pptx_fixture(*case)
    assert (
        retry.failure is None
        and retry.source_sha256 == result.source_sha256
        and retry.score.unit_counts == {"exact": 3}
    )


@WINDOWS
def test_real_pptx_timeout_reaps_worker_frees_both_slots_and_retries(runner, monkeypatch):
    isolated._get_profile(isolated._resolve_worker_runtime(BASELINE_RUNTIME_ID))
    launch_real = isolated.create_worker_process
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
        return ObservedWorker(launch_real(**kwargs))

    case = deck_case((TEXT, TABLE), ("later",))
    with monkeypatch.context() as patch:
        patch.setattr(isolated, "create_worker_process", launch_stall)
        result = runner.run_pptx_fixture(*case, limits=ParserLimits(max_parser_seconds=3))
    assert result.failure.category == result.score.observed_status == "timeout"
    assert result.failure.deadline_phase == "exchange" and result.reply is None
    assert len(exits) == 1 and exits[0] not in {None, 0}
    assert result.score.unit_counts is None and result.score.exact_unit_fraction is None
    with isolated.parser_capacity_slot(), isolated.parser_capacity_slot():
        with pytest.raises(ParserCapacityError), isolated.parser_capacity_slot():
            pytest.fail("a third slot was available")
    retry = runner.run_pptx_fixture(*case)
    assert retry.source_sha256 == result.source_sha256 and retry.failure is None
    assert retry.score.route_match and retry.score.unit_counts == {"exact": 3}


@pytest.mark.parametrize(
    "change", ["short_table", "reorder_shapes", "reorder_slides", "omit_unit", "wrong_locations"]
)
def test_hand_checked_content_coverage_and_order_are_independent(runner, monkeypatch, change):
    case = deck_case((TEXT, TABLE, "", "Marker"), (TEXT, "Other"))
    blocks = blocks_for(case)
    if change == "short_table":
        blocks[1] = blocks[1].model_copy(update={"value": {"rows": [["007"], list(TABLE[1])]}})
    elif change == "reorder_shapes":
        blocks[0], blocks[2] = blocks[2], blocks[0]
    elif change == "reorder_slides":
        blocks = blocks[3:] + blocks[:3]
    elif change == "omit_unit":
        blocks.pop(1)
    else:
        coords = {**blocks[0].locator.coordinates, "x_emu": 12345, "shape_index": 2}
        blocks[0] = blocks[0].model_copy(
            update={"locator": Locator(kind="pptx_shape", coordinates=coords)}
        )
    result = run_control(runner, monkeypatch, case, reply_for(runner, blocks))
    assert result.failure is None and result.score.route_match
    expected = (
        {"exact": 4, "changed": 1}
        if change == "short_table"
        else {"exact": 4, "missing": 1}
        if change == "omit_unit"
        else {"exact": 5}
    )
    assert result.score.unit_counts == expected
    assert result.score.coverage_match is (change != "omit_unit")
    assert result.score.slide_order_match is (change != "reorder_slides")
    assert result.score.shape_order_match is (change != "reorder_shapes")
    assert result.score.units[0].shape_index_match is (change != "wrong_locations")
    assert result.score.units[0].geometry_match is (change != "wrong_locations")


@pytest.mark.parametrize(
    "fault",
    [
        "digest",
        "duplicate",
        "unknown",
        "wrong_slide_number",
        "bad_matrix",
        "wrong_shape_ledger",
        "bad_cap",
        "later_slide",
        "empty_admitted_window",
    ],
)
def test_invalid_reply_leaves_score_unavailable(runner, monkeypatch, fault):
    first = ("", "", "", "") if fault == "empty_admitted_window" else (TEXT, TABLE, "", "Marker")
    case = deck_case(first, (TEXT, "Other"))
    blocks = blocks_for(case)
    if fault == "digest":
        blocks[0] = blocks[0].model_copy(
            update={"source_digest": ContentDigest(algorithm="sha256", value="0" * 64)}
        )
    elif fault == "duplicate":
        blocks[1] = blocks[0]
    elif fault in {"unknown", "wrong_slide_number"}:
        field = "shape_id" if fault == "unknown" else "slide_number_one_based"
        coords = {**blocks[0].locator.coordinates, field: 200}
        blocks[0] = blocks[0].model_copy(
            update={"locator": Locator(kind="pptx_shape", coordinates=coords)}
        )
    elif fault == "bad_matrix":
        blocks[1] = blocks[1].model_copy(update={"value": {"rows": [[7, ""]]}})
    reply = reply_for(runner, blocks, shapes=5 if fault == "wrong_shape_ledger" else 6)
    limits = None
    if fault in {"bad_cap", "later_slide", "empty_admitted_window"}:
        kept = blocks[1:2] if fault == "bad_cap" else blocks[-1:] if fault == "later_slide" else []
        reply = reply_for(runner, kept, capped=True)
        limits = ParserLimits(max_pages=1)
    result = run_control(runner, monkeypatch, case, reply, limits=limits)
    assert result.failure.category == result.score.observed_status == "invalid_reply"
    assert result.reply is reply and result.score.unit_counts is None
    assert result.score.exact_unit_fraction is None and result.score.coverage_match is None


def test_capped_prefix_keeps_text_credit_when_only_geometry_differs(runner, monkeypatch):
    case = deck_case((TEXT, TABLE), ("later",))
    first = blocks_for(case)[0]
    coords = {**first.locator.coordinates, "x_emu": 91}
    block = first.model_copy(update={"locator": Locator(kind="pptx_shape", coordinates=coords)})
    reply = reply_for(runner, [block], capped=True)
    result = run_control(runner, monkeypatch, case, reply, limits=ParserLimits(max_pages=1))
    assert result.failure is None and result.score.observed_status == "output_cap"
    assert result.score.unit_counts == {"exact": 1, "missing": 2}
    assert result.score.units[0].shape_index_match and result.score.units[0].geometry_match is False


@pytest.mark.parametrize(
    "fault",
    [
        "source_hash",
        "draft",
        "wrong_reference",
        "wrong_location",
        "ambiguous_locator",
        "bad_slide_relationship",
        "duplicate_referenced_slide",
        "missing_notes",
        "merged_table",
        "field",
        "inherited_placeholder",
    ],
)
def test_unverified_sources_or_unsupported_profile_stop_before_launch(runner, monkeypatch, fault):
    from pptx.oxml.xmlchemy import OxmlElement

    transforms = {}
    if fault == "bad_slide_relationship":
        transforms["ppt/_rels/presentation.xml.rels"] = lambda data: data.replace(
            b'Target="slides/slide1.xml"', b'Target="slides/missing.xml"'
        )
    elif fault == "missing_notes":
        transforms["ppt/slides/_rels/slide1.xml.rels"] = lambda data: data.replace(
            b"../notesSlides/notesSlide1.xml", b"../notesSlides/missing.xml"
        )

    def edit(deck):
        slide = deck.slides[0]
        if fault == "merged_table":
            table = slide.shapes[1].table
            table.cell(0, 0).merge(table.cell(0, 1))
        elif fault == "field":
            slide.shapes[0].text_frame.paragraphs[0]._p.append(OxmlElement("a:fld"))
        elif fault == "inherited_placeholder":
            deck.slides.add_slide(deck.slide_layouts[0]).shapes.title.text = "Inherited position"

    order = [0, 0] if fault == "duplicate_referenced_slide" else None
    notes = {0: "authored"} if fault == "missing_notes" else None
    case = deck_case(
        (TEXT, TABLE), ("later",), order=order, notes=notes, transforms=transforms, edit=edit
    )
    source, reference = case[1:]
    (segment,) = reference["units"][0]["segments"]
    if fault == "source_hash":
        source["sha256"] = reference["source"]["sha256"] = "0" * 64
    elif fault == "draft":
        reference["annotation"]["status"] = "draft"
    elif fault == "wrong_reference":
        segment["exact_text"] = "altered"
    elif fault == "wrong_location":
        segment["structure"]["shape_index"] += 1
    elif fault == "ambiguous_locator":
        segment["locator"] = {"scheme": "slide", "page_number": 2}
    monkeypatch.setattr(
        runner, "run_baseline_fixture_worker", lambda *args, **kwargs: pytest.fail("worker started")
    )
    with pytest.raises(runner.ValidationError):
        runner.run_pptx_fixture(*case)


@pytest.mark.parametrize(
    ("fault", "message"),
    [
        ("duplicate_slide_list", "exactly one slide list"),
        ("duplicate_content_type", "duplicate PPTX package content-type override"),
        ("note_owner", "does not link back"),
        ("missing_run_text", "requires one leaf text element"),
        ("media_picture", "extended picture metadata"),
    ],
)
def test_audit_source_guards_stop_ambiguous_decks_before_launch(
    runner, monkeypatch, fault, message
):
    from pptx.oxml.xmlchemy import OxmlElement

    transforms = {}
    if fault == "duplicate_slide_list":
        transforms["ppt/presentation.xml"] = lambda data: data.replace(
            b"</p:sldIdLst>", b"</p:sldIdLst><p:sldIdLst/>"
        )
    elif fault == "duplicate_content_type":
        transforms["[Content_Types].xml"] = lambda data: data.replace(
            b"</Types>",
            b'<Override PartName="/PPT/SLIDES/SLIDE1.XML" ContentType="application/xml"/></Types>',
        )
    elif fault == "note_owner":
        transforms["ppt/notesSlides/_rels/notesSlide1.xml.rels"] = lambda data: data.replace(
            b"../slides/slide1.xml", b"../slides/slide2.xml"
        )

    def edit(deck):
        slide = deck.slides[0]
        if fault == "missing_run_text":
            run = slide.shapes[0].text_frame.paragraphs[0].runs[0]._r
            run.remove(run.find("{http://schemas.openxmlformats.org/drawingml/2006/main}t"))
        elif fault == "media_picture":
            slide.shapes[1]._element.find(f"{P}nvPicPr/{P}nvPr").append(OxmlElement("a:videoFile"))

    first = (TEXT, PICTURE) if fault == "media_picture" else (TEXT, TABLE)
    case = deck_case(
        first,
        ("later",),
        notes={0: "authored"} if fault == "note_owner" else None,
        transforms=transforms,
        edit=edit,
    )
    monkeypatch.setattr(
        runner, "run_baseline_fixture_worker", lambda *args, **kwargs: pytest.fail("worker started")
    )
    with pytest.raises(runner.ValidationError, match=message):
        runner.run_pptx_fixture(*case)
