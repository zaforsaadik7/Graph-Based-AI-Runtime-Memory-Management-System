"""Hand-checked XLSX scoring controls and live Windows worker tests."""

from __future__ import annotations

import hashlib
import os
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

import pytest

from memory_service.core.contracts import (
    ContentDigest,
    ProcessingState,
    Provenance,
    SourceItem,
    _thaw_json,
)
from memory_service.core.parsing import isolated
from memory_service.core.parsing.isolated import ParserCapacityError
from memory_service.core.parsing.models import ParserLimits
from memory_service.core.parsing.windows_launcher import BASELINE_RUNTIME_ID

WINDOWS = pytest.mark.skipif(os.name != "nt", reason="requires the Windows AppContainer")
NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
CONTENT_TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2] / "scripts"))
    import run_m6_xlsx_fixture

    return run_m6_xlsx_fixture


def package(*sheets, paths=None):
    """Build original test bytes with explicit cache states and no calculation engine."""
    if paths is None:
        paths = tuple(f"worksheets/sheet{i}.xml" for i in range(1, len(sheets) + 1))
    declarations = "".join(
        f'<sheet name="{name}" state="{state}" sheetId="{i}" r:id="rId{i}"/>'
        for i, (name, state, *_rest) in enumerate(sheets, 1)
    )
    relationships = "".join(
        f'<Relationship Id="rId{i}" Type="{REL}/worksheet" Target="{path}"/>'
        for i, path in enumerate(paths, 1)
    )
    overrides = "".join(
        f'<Override PartName="/xl/{path}" ContentType="application/vnd.openxmlformats-'
        'officedocument.spreadsheetml.worksheet+xml"/>'
        for path in paths
    )
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr(
            "[Content_Types].xml",
            f'<Types xmlns="{CONTENT_TYPES}">'
            '<Default Extension="rels" '
            'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-'
            f'officedocument.spreadsheetml.sheet.main+xml"/>{overrides}</Types>',
        )
        archive.writestr(
            "_rels/.rels",
            f'<Relationships xmlns="{PACKAGE_REL}"><Relationship Id="rId1" '
            f'Type="{REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        )
        archive.writestr(
            "xl/workbook.xml",
            f'<workbook xmlns="{NS}" xmlns:r="{REL}"><sheets>{declarations}</sheets>'
            '<calcPr calcMode="manual"/></workbook>',
        )
        archive.writestr(
            "xl/_rels/workbook.xml.rels",
            f'<Relationships xmlns="{PACKAGE_REL}">{relationships}</Relationships>',
        )
        for path, (_, _, dimensions, rows, trailing) in zip(paths, sheets, strict=True):
            dimension = f'<dimension ref="{dimensions}"/>' if dimensions is not None else ""
            archive.writestr(
                "xl/" + path,
                f'<worksheet xmlns="{NS}">{dimension}'
                f"<sheetData>{rows}</sheetData>{trailing}</worksheet>",
            )
    return stream.getvalue()


def xlsx_case(data, *sheets):
    from score_m6_json_fixture import ENGINEERING_AUTHOR
    from score_m6_xlsx_fixture import XLSX_ENGINEERING_PROTOCOL, XLSX_MEDIA_TYPE

    identity = {
        "source_id": "isolated-xlsx-fixture",
        "sha256": hashlib.sha256(data).hexdigest(),
        "byte_length": len(data),
        "media_type": XLSX_MEDIA_TYPE,
        "input_family": "table",
        "subtype": "xlsx",
        "lineage_group_id": "isolated-xlsx-fixture",
        "provenance": "synthetic",
        "rights_status": "approved",
    }
    units = []
    for i, (name, state, height, width, expected) in enumerate(sheets):
        segments = [
            {
                "segment_id": f"summary-{i}",
                "ordinal": 0,
                "segment_type": "xlsx_sheet",
                "expected_value": {"name": name, "state": state, "height": height, "width": width},
                "verification_status": "verified",
                "expected_route_status": "returned",
            }
        ]
        for address, value in expected.items():
            segments.append(
                {
                    "segment_id": f"sheet-{i}-{address}",
                    "ordinal": len(segments),
                    "segment_type": "xlsx_cell",
                    "expected_value": value.copy(),
                    "locator": {"scheme": "sheet_cell", "sheet_name": name, "cell_ref": address},
                    "verification_status": "verified",
                    "expected_route_status": "returned",
                }
            )
        units.append(
            {"unit_id": f"sheet-{i}", "unit_type": "sheet", "ordinal": i, "segments": segments}
        )
    return (
        data,
        {**identity, "split": "calibration", "inclusion_status": "included"},
        {
            "schema_version": "m6-parser-reference.v1",
            "annotation_id": "isolated-xlsx-fixture-label",
            "case_id": identity["source_id"],
            "source": identity,
            "evaluation": {"split": "calibration", "expected_support_status": "supported"},
            "annotation": {
                "kind": "independent",
                "status": "frozen",
                "protocol_version": XLSX_ENGINEERING_PROTOCOL,
                "reviewer_id": ENGINEERING_AUTHOR,
                "created_at": "2026-12-08T00:00:00Z",
            },
            "units": units,
        },
    )


def literal(value):
    return {"value": value, "is_formula": False}


def formula(value, **saved):
    return {"value": value, "is_formula": True, **saved}


@pytest.fixture
def workbook_case(runner):
    data = package(
        (
            "Summary",
            "visible",
            "A1:C4",
            '<row r="1"><c r="A1" t="inlineStr"><is><t>007</t></is></c>'
            '<c r="C1" t="b"><v>0</v></c></row>'
            '<row r="2"><c r="A2" t="inlineStr"><is><t>=B5</t></is></c><c r="B2"/>'
            '<c r="C2"><f>2+3</f><v>4</v></c></row>'
            '<row r="3"><c r="A3" t="inlineStr"><is><t>ঢাকা</t></is></c>'
            '<c r="C3"><f>2+3</f></c></row>'
            '<row r="4"><c r="A4"><f>1-1</f><v>0</v></c><c r="C4"><f>2*5</f><v>10</v></c></row>',
            '<mergeCells count="1"><mergeCell ref="A3:B3"/></mergeCells>',
        ),
        (
            "Details",
            "hidden",
            "A1:C2",
            '<row r="1"><c r="A1"><v>0</v></c></row><row r="2"><c r="C2"><v>42</v></c></row>',
            "",
        ),
    )
    return xlsx_case(
        data,
        (
            "Summary",
            "visible",
            4,
            3,
            {
                "A1": literal("007"),
                "C1": literal(False),
                "A2": literal("=B5"),
                "B2": literal(None),
                "C2": formula("=2+3", cache=4),
                "A3": literal("ঢাকা"),
                "C3": formula("=2+3"),
                "A4": formula("=1-1", cache=0),
                "C4": formula("=2*5", cache=10),
            },
        ),
        ("Details", "hidden", 2, 3, {"A1": literal(0), "C2": literal(42)}),
    )


@pytest.fixture
def control_case(runner):
    return xlsx_case(
        package(
            (
                "Sheet",
                "visible",
                "A1:B1",
                '<row r="1"><c r="A1"><v>7</v></c><c r="B1"><f>2+3</f><v>4</v></c></row>',
                "",
            )
        ),
        ("Sheet", "visible", 1, 2, {"A1": literal(7), "B1": formula("=2+3", cache=4)}),
    )


@WINDOWS
def test_live_sparse_workbook_preserves_saved_values_and_locations(runner, workbook_case):
    with ZipFile(BytesIO(workbook_case[0])) as archive:
        raw = ElementTree.fromstring(archive.read("xl/worksheets/sheet1.xml"))
    ns = {"x": NS}
    for address, value in {"C2": "4", "C3": None, "A4": "0", "C4": "10"}.items():
        node = raw.find(f".//x:c[@r='{address}']", ns)
        assert node.find("x:f", ns) is not None and node.findtext("x:v", namespaces=ns) == value
    assert raw.find(".//x:c[@r='B1']", ns) is None
    assert raw.find(".//x:c[@r='B2']", ns) is not None

    result = runner.run_xlsx_fixture(*workbook_case)
    score = result.score
    assert result.failure is None and score.route_match and score.observed_status == "partial"
    assert score.field_counts == {"exact": 14} and score.exact_field_fraction == 1
    assert score.sheet_order_match and dict(score.sheet_visibility) == {
        "Summary": True,
        "Details": True,
    }
    assert score.missing_sheets == () and score.display_values is None and not score.publishable
    cache = {
        (item.sheet, item.address): (item.saved, item.returned) for item in score.cache_availability
    }
    assert cache == {
        ("Summary", "C2"): (True, True),
        ("Summary", "C3"): (False, False),
        ("Summary", "A4"): (True, True),
        ("Summary", "C4"): (True, True),
    }
    first, second, third, *_ = result.reply.output.blocks
    assert first.value["cells"][1]["cell_coordinate"] == "B1"
    assert first.value["cells"][1]["cell_present"] is False
    assert second.value["cells"][0]["is_formula"] is False
    assert second.value["cells"][1]["cell_present"] is True
    assert third.value["cells"][1]["cell_present"] is False  # Inside the merged range.
    assert (result.reply.output.completeness[0].completed, len(score.fields)) == (18, 14)


@WINDOWS
@pytest.mark.parametrize(("limit", "retained"), [(11, 0), (12, 1), (17, 1)])
def test_live_workbook_cell_limit_counts_grid_and_skips_whole_sheets(
    runner,
    workbook_case,
    limit,
    retained,
):
    result = runner.run_xlsx_fixture(*workbook_case, limits=ParserLimits(max_workbook_cells=limit))
    assert result.failure is None and result.score.observed_status == "cell_cap"
    assert not result.score.route_match
    assert result.score.missing_sheets == (("Details",) if retained else ("Summary", "Details"))
    assert result.score.field_counts == (
        {"exact": 12, "missing": 2} if retained else {"missing": 14}
    )
    ledger = result.reply.output.completeness[0]
    assert ledger.expected == 18 and ledger.completed == retained * 12
    assert ledger.skipped == 18 - retained * 12


@WINDOWS
@pytest.mark.parametrize("retain_first", [False, True])
def test_live_output_cap_retains_a_row_prefix_then_same_bytes_score_exact(runner, retain_first):
    values = ["x" * 16_000, "small"]
    if retain_first:
        values.reverse()
    rows = "".join(
        f'<row r="{i}"><c r="A{i}" t="inlineStr"><is><t>{value}</t></is></c></row>'
        for i, value in enumerate(values, 1)
    )
    case = xlsx_case(
        package(("Sheet", "visible", "A1:A2", rows, "")),
        ("Sheet", "visible", 2, 1, {f"A{i}": literal(value) for i, value in enumerate(values, 1)}),
    )
    capped = runner.run_xlsx_fixture(*case, limits=ParserLimits(max_output_bytes=4096))
    full = runner.run_xlsx_fixture(*case)
    assert capped.failure is None and capped.score.observed_status == "output_cap"
    assert (
        not capped.score.route_match and capped.score.exact_field_fraction == int(retain_first) / 2
    )
    assert len(capped.reply.output.blocks) == int(retain_first)
    assert capped.reply.output.completeness[0].unit_name == "adapter_output_blocks"
    assert capped.source_sha256 == full.source_sha256
    assert full.score.route_match and full.score.field_counts == {"exact": 2}


@WINDOWS
def test_real_xlsx_timeout_reaps_worker_and_allows_retry(runner, control_case, monkeypatch):
    profile = isolated._get_profile(isolated._resolve_worker_runtime(BASELINE_RUNTIME_ID))
    private_temp = profile.local_data / "Temp"
    scratch_before = set(private_temp.iterdir())
    launch_real, exits = isolated.create_worker_process, []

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
        assert "scratch_root=None" in kwargs["arguments"][-1]
        kwargs["arguments"] = (*kwargs["arguments"][:-1], "import time; time.sleep(15)")
        return ObservedWorker(launch_real(**kwargs))

    with monkeypatch.context() as patch:
        patch.setattr(isolated, "create_worker_process", launch_stall)
        result = runner.run_xlsx_fixture(*control_case, limits=ParserLimits(max_parser_seconds=3))
    assert result.failure.category == "timeout" and result.failure.deadline_phase == "exchange"
    assert len(exits) == 1 and exits[0] not in {None, 0}
    assert result.reply is None and result.score.observed_status == "timeout"
    assert not result.score.route_match and result.score.field_counts is None
    assert set(private_temp.iterdir()) == scratch_before
    with isolated.parser_capacity_slot(), isolated.parser_capacity_slot():
        with pytest.raises(ParserCapacityError), isolated.parser_capacity_slot():
            pytest.fail("a third slot was available")
    retry = runner.run_xlsx_fixture(*control_case)
    assert retry.score.route_match and retry.score.field_counts == {"exact": 3}
    assert retry.source_sha256 == result.source_sha256
    assert set(private_temp.iterdir()) == scratch_before


def _changed_row(reply, index, change):
    output = reply.output
    blocks = list(output.blocks)
    original = blocks[index]
    value = _thaw_json(original.value)
    change(value)
    blocks[index] = original.model_copy(update={"value": value})
    return reply._replace(output=output.model_copy(update={"blocks": tuple(blocks)}))


@WINDOWS
def test_scores_formula_cache_and_wrong_sheet_cells_independently(
    runner, workbook_case, monkeypatch
):
    live = runner.run_xlsx_fixture(*workbook_case)
    reply = _changed_row(live.reply, 1, lambda row: row["cells"][2].update(cached_value=5))
    reply = _changed_row(
        reply,
        0,
        lambda row: row["cells"][0].update(
            cell_present=False,
            formula_or_value=None,
            cached_value=None,
        ),
    )
    reply = _changed_row(
        reply,
        4,
        lambda row: row["cells"][1].update(
            cell_present=True,
            formula_or_value="007",
        ),
    )
    monkeypatch.setattr(runner, "run_baseline_fixture_worker", lambda *args, **kw: (reply, None))
    score = runner.run_xlsx_fixture(*workbook_case).score
    assert score.route_match and score.field_counts == {
        "exact": 12,
        "changed": 1,
        "missing": 1,
        "extra": 1,
    }
    assert {
        (item.field.sheet, item.field.address, item.field.kind, item.status)
        for item in score.fields
        if item.status != "exact"
    } == {
        ("Summary", "C2", "cache", "changed"),
        ("Summary", "A1", "literal", "missing"),
        ("Details", "B1", "literal", "extra"),
    }


@WINDOWS
def test_fabricated_cache_and_wrong_sheet_entry_cannot_get_credit(
    runner, workbook_case, monkeypatch
):
    live = runner.run_xlsx_fixture(*workbook_case)
    reply = _changed_row(live.reply, 2, lambda row: row["cells"][2].update(cached_value=0))
    reply = _changed_row(
        reply,
        4,
        lambda row: row["cells"][0].update(
            formula_or_value="007",
        ),
    )
    warning = "nonvisible_sheet_preserved:Details"
    ledger = reply.output.completeness[0].model_copy(update={"reasons": (warning,)})
    reply = reply._replace(
        output=reply.output.model_copy(update={"warnings": (warning,), "completeness": (ledger,)})
    )
    monkeypatch.setattr(runner, "run_baseline_fixture_worker", lambda *args, **kw: (reply, None))
    score = runner.run_xlsx_fixture(*workbook_case).score
    assert score.field_counts == {"exact": 13, "changed": 1, "extra": 1}
    assert any(
        item.field.sheet == "Details" and item.field.address == "A1" and item.status == "changed"
        for item in score.fields
    )
    assert any(
        item.address == "C3" and not item.saved and item.returned
        for item in score.cache_availability
    )


@pytest.mark.parametrize("issue", ["hash", "draft", "address", "duplicate", "cache", "sheet"])
def test_ineligible_workbook_stops_before_launch(runner, control_case, monkeypatch, issue):
    data, source, reference = control_case
    target = reference["units"][0]["segments"][2]
    if issue == "hash":
        data = data[:-1] + bytes([data[-1] ^ 1])
    elif issue == "draft":
        reference["annotation"]["status"] = "draft"
    elif issue == "address":
        target["locator"]["cell_ref"] = "C2"
    elif issue == "duplicate":
        target["locator"]["cell_ref"] = "A1"
    elif issue == "cache":
        target["expected_value"]["cache"] = None
    elif issue == "sheet":
        target["locator"]["sheet_name"] = "wrong"
    monkeypatch.setattr(
        runner,
        "run_baseline_fixture_worker",
        lambda *a, **kw: pytest.fail(
            "ineligible workbook reached the worker",
        ),
    )
    with pytest.raises(runner.ValidationError):
        runner.run_xlsx_fixture(data, source, reference)


@WINDOWS
@pytest.mark.parametrize(
    "issue", ["digest", "locator", "address", "ledger", "adapter", "route", "literal_cache"]
)
def test_inconsistent_xlsx_replies_earn_no_score(runner, control_case, monkeypatch, issue):
    live = runner.run_xlsx_fixture(*control_case)
    reply = live.reply
    (block,) = reply.output.blocks
    if issue == "digest":
        block = block.model_copy(
            update={"source_digest": ContentDigest(algorithm="sha256", value="0" * 64)}
        )
    elif issue == "locator":
        locator = block.locator.model_copy(
            update={
                "coordinates": {
                    **block.locator.coordinates,
                    "row_number_one_based": 2,
                }
            }
        )
        block = block.model_copy(update={"locator": locator})
    elif issue in {"address", "literal_cache"}:
        change = {"cell_coordinate": "B1"} if issue == "address" else {"cached_value": 7}
        reply = _changed_row(live.reply, 0, lambda row: row["cells"][0].update(change))
        (block,) = reply.output.blocks
    elif issue == "adapter":
        reply = reply._replace(adapter_version="unapproved")
    elif issue == "route":
        reply = reply._replace(detection=reply.detection.model_copy(update={"subtype": "csv"}))
    output = reply.output.model_copy(update={"blocks": (block,)})
    if issue == "ledger":
        output = output.model_copy(update={"completeness": ()})
    reply = reply._replace(output=output)
    monkeypatch.setattr(runner, "run_baseline_fixture_worker", lambda *args, **kw: (reply, None))
    result = runner.run_xlsx_fixture(*control_case)
    assert result.failure.category == "invalid_reply" and result.score.field_counts is None


@WINDOWS
def test_swapped_sheet_indices_lose_route_credit_but_keep_cell_scores(
    runner,
    workbook_case,
    monkeypatch,
):
    live = runner.run_xlsx_fixture(*workbook_case)
    rows = []
    for block in live.reply.output.blocks:
        swapped = 1 - block.value["sheet_index"]
        value = _thaw_json(block.value)
        value["sheet_index"] = swapped
        locator = block.locator.model_copy(
            update={
                "coordinates": {**block.locator.coordinates, "sheet_index": swapped},
            }
        )
        rows.append(block.model_copy(update={"value": value, "locator": locator}))
    reply = live.reply._replace(output=live.reply.output.model_copy(update={"blocks": tuple(rows)}))
    monkeypatch.setattr(runner, "run_baseline_fixture_worker", lambda *args, **kw: (reply, None))
    score = runner.run_xlsx_fixture(*workbook_case).score
    assert not score.route_match and score.sheet_order_match is False
    assert score.field_counts == {"exact": 14}


@WINDOWS
def test_omitted_row_cannot_redefine_workbook_completeness(runner, workbook_case, monkeypatch):
    live = runner.run_xlsx_fixture(*workbook_case)
    output = live.reply.output
    ledger = output.completeness[0].model_copy(
        update={"expected": 15, "attempted": 15, "completed": 15}
    )
    reply = live.reply._replace(
        output=output.model_copy(
            update={
                "blocks": output.blocks[1:],
                "completeness": (ledger,),
            }
        )
    )
    monkeypatch.setattr(runner, "run_baseline_fixture_worker", lambda *args, **kw: (reply, None))
    result = runner.run_xlsx_fixture(*workbook_case)
    assert result.failure.category == "invalid_reply"
    assert not result.score.route_match and result.score.field_counts is None


@WINDOWS
def test_balanced_bad_widths_cannot_hide_a_short_row(runner, workbook_case, monkeypatch):
    live = runner.run_xlsx_fixture(*workbook_case)
    reply = live.reply
    # The extra position in Details conceals the missing position in Summary in the total.
    reply = _changed_row(reply, 0, lambda row: row["cells"].pop())
    reply = _changed_row(
        reply,
        4,
        lambda row: row["cells"].append(
            {
                "column_index": 3,
                "cell_coordinate": "D1",
                "cell_present": False,
                "formula_or_value": None,
                "is_formula": False,
                "cached_value": None,
            }
        ),
    )
    monkeypatch.setattr(runner, "run_baseline_fixture_worker", lambda *a, **k: (reply, None))
    result = runner.run_xlsx_fixture(*workbook_case)
    assert result.failure.category == "invalid_reply"
    assert "verified worksheet grid" in result.failure.detail


@WINDOWS
@pytest.mark.parametrize("dimension", [None, "A1", "A1:XFD1048576"])
def test_actual_grid_ignores_dimensions_and_keeps_blank_kinds(runner, dimension):
    rows = '<row><c/><c r="C1" t="inlineStr"><is><t></t></is></c></row><row r="1048576" s="0"/>'
    case = xlsx_case(
        package(("Cells", "visible", dimension, rows, ""), ("Empty", "visible", dimension, "", "")),
        ("Cells", "visible", 1, 3, {"A1": literal(None), "C1": literal("")}),
        ("Empty", "visible", 1, 1, {}),
    )
    result = runner.run_xlsx_fixture(*case, limits=ParserLimits(max_workbook_cells=4))
    assert result.failure is None and result.score.route_match
    assert result.score.content_field_counts == {"exact": 1}
    assert result.score.blank_field_counts == {"exact": 1}
    cells, empty = result.reply.output.blocks
    assert [(c["cell_present"], c["formula_or_value"]) for c in cells.value["cells"]] == [
        (True, None),
        (False, None),
        (True, ""),
    ]
    assert not empty.value["cells"][0]["cell_present"]
    assert result.reply.output.completeness[0].completed == 4


@WINDOWS
def test_relative_positions_and_escaped_package_part(runner):
    data = package(
        (
            "Sheet",
            "visible",
            None,
            '<row r="2"><c r="B2"><v>7</v></c><c><v>8</v></c></row>'
            '<row><c r="B3"><v>9</v></c><c/></row>',
            "",
        ),
        paths=("worksheets/stock%20sheet.xml",),
    )
    case = xlsx_case(
        data,
        (
            "Sheet",
            "visible",
            3,
            3,
            {"B2": literal(7), "C2": literal(8), "B3": literal(9), "C3": literal(None)},
        ),
    )
    result = runner.run_xlsx_fixture(*case, limits=ParserLimits(max_workbook_cells=9))
    assert result.failure is None and result.score.route_match
    assert result.score.content_field_counts == {"exact": 3}
    assert result.score.blank_field_counts == {"exact": 1}
    assert result.reply.output.completeness[0].completed == 9


def test_blank_score_distinguishes_omission_replacement_and_invention(runner):
    C = runner.WorkbookCell
    reference = runner.PreparedXlsxFixture(
        "digest",
        (),
        (
            C("S", "A1", None, False),
            C("S", "A2", None, False),
            C("S", "A3", "", False),
            C("S", "A4", "", False),
        ),
    )
    result = runner.WorkbookObservation(
        "complete",
        (C("S", "A2", "", False), C("S", "A3", "", False), C("S", "A5", None, False)),
    )
    score = runner.score_prepared_xlsx_fixture(reference, result)
    assert score.blank_field_counts == {"missing": 1, "changed": 1, "extra": 1}
    assert score.content_field_counts == {"exact": 1, "extra": 1, "missing": 1}


@pytest.mark.parametrize(
    ("rows", "reason"),
    [
        ('<row r="1"><c r="A2"/></row>', "invalid_cell_coordinate"),
        ('<row r="1"><c r="A1"/><c r="A1"/></row>', "invalid_cell_coordinate"),
        ('<row r="1"><c r="B1"/><c r="A1"/></row>', "invalid_cell_coordinate"),
        ('<row r="1"><c r="XFE1"/></row>', "invalid_cell_coordinate"),
        ('<row r="2"><c r="A2"/></row><row r="1"/>', "invalid_row_coordinate"),
        ('<row r="1048577"/>', "invalid_row_coordinate"),
        ('<row r="1"><c r="A1"/><row r="2"/></row>', "unexpected_row_child"),
    ],
)
def test_layout_rejects_inconsistent_coordinates(rows, reason):
    from memory_service.core.parsing.xlsx_layout import workbook_layout

    data = package(("S", "visible", None, rows, ""))
    with ZipFile(BytesIO(data)) as archive, pytest.raises(ValueError, match=reason):
        workbook_layout(archive)


@pytest.mark.parametrize(
    ("replacement", "reason"),
    [
        ('Target="worksheets/missing.xml"', "missing_package_part"),
        ('Target="worksheets/sheet1.xml" TargetMode="External"', "invalid_worksheet_target"),
        ('Target="../../worksheets/sheet1.xml"', "invalid_worksheet_target"),
    ],
)
def test_layout_rejects_broken_worksheet_relationships(replacement, reason):
    from memory_service.core.parsing.xlsx_layout import workbook_layout

    data = package(("S", "visible", None, '<row r="1"><c r="A1"/></row>', ""))
    changed = BytesIO()
    with ZipFile(BytesIO(data)) as source, ZipFile(changed, "w") as target:
        for name in source.namelist():
            content = source.read(name)
            if name == "xl/_rels/workbook.xml.rels":
                content = content.replace(b'Target="worksheets/sheet1.xml"', replacement.encode())
            target.writestr(name, content)
    with ZipFile(changed) as archive, pytest.raises(ValueError, match=reason):
        workbook_layout(archive)


def test_far_cell_charged_before_value_read(runner, monkeypatch):
    from score_m6_xlsx_fixture import XLSX_MEDIA_TYPE

    from memory_service.core.parsing.detection import detect_input
    from memory_service.core.parsing.models import ParseContext

    data = package(
        ("Far", "visible", "A1", '<row r="1048576"><c r="XFD1048576"/></row>', ""),
        ("Small", "visible", None, '<row r="1"><c/></row>', ""),
    )

    def forbid_reader(*args, **kwargs):
        pytest.fail("A sheet over the workbook cap reached the value reader")

    monkeypatch.setattr("openpyxl.load_workbook", forbid_reader)
    metadata = {"filename": "far.xlsx"}
    digest = ContentDigest(algorithm="sha256", value=hashlib.sha256(data).hexdigest())
    source = SourceItem(
        source_id="far",
        scope_id="test",
        payload_ref="filecas://fixture",
        declared_media_type=XLSX_MEDIA_TYPE,
        source_metadata=metadata,
        content_digest=digest,
        recorded_at="2026-12-09T00:00:00Z",
        provenance=Provenance(kind="fixture"),
    )
    context = ParseContext(
        source_id="far",
        scope_id="test",
        digest=digest,
        source=source,
        detection=detect_input(data, declared_media_type=XLSX_MEDIA_TYPE, source_metadata=metadata),
        run_id="run:far",
        parser_version="xlsx-test",
    )
    output = runner.DocumentAdapter(ParserLimits(max_workbook_cells=1)).parse(data, context)
    (ledger,) = output.completeness
    assert output.blocks == () and output.status == ProcessingState.PARTIAL
    assert ledger.expected == ledger.skipped == 1_048_576 * 16_384 + 1
    assert ledger.attempted == ledger.completed == 0
