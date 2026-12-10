"""Hand-checked CSV/TSV scoring controls and live Windows regression tests."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from memory_service.core.contracts import ContentDigest, Locator
from memory_service.core.parsing import isolated
from memory_service.core.parsing.deterministic import DeterministicAdapter
from memory_service.core.parsing.isolated import ParserCapacityError
from memory_service.core.parsing.models import (
    AdapterOutput,
    CompletenessLedger,
    Detection,
    ParseBlock,
    ParserLimits,
)
from memory_service.core.parsing.windows_launcher import BASELINE_RUNTIME_ID

windows_worker = pytest.mark.skipif(os.name != "nt", reason="requires the Windows AppContainer")
CSV = 'id,note\r\n007,"line one\r\nঢাকা, line two"\r\n008,\r\n009\r\n'
CSV_ROWS = [
    (1, 1, ["id", "note"]),
    (2, 3, ["007", "line one\r\nঢাকা, line two"]),
    (4, 4, ["008", ""]),
    (5, 5, ["009"]),
]
TSV = '"A\tB"\t007\nঢাকা\t 0 '
TSV_ROWS = [(1, 1, ["A\tB", "007"]), (2, 2, ["ঢাকা", " 0 "])]


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2] / "scripts"))
    import run_m6_delimited_fixture

    return run_m6_delimited_fixture


def table_case(text, rows=(), *, subtype="csv", header=False, support="supported"):
    from score_m6_delimited_fixture import (
        DELIMITED_DIAGNOSTIC,
        DELIMITED_ENGINEERING_PROTOCOL,
        DELIMITED_PROFILES,
    )
    from score_m6_json_fixture import ENGINEERING_AUTHOR

    data = text.encode("utf-8")
    media_type, delimiter = DELIMITED_PROFILES[subtype]
    identity = {
        "source_id": "isolated-delimited-fixture",
        "sha256": hashlib.sha256(data).hexdigest(),
        "byte_length": len(data),
        "media_type": media_type,
        "input_family": "table",
        "subtype": subtype,
        "lineage_group_id": "isolated-delimited-fixture",
        "provenance": "synthetic",
        "rights_status": "approved",
    }
    source = {**identity, "split": "calibration", "inclusion_status": "included"}
    reference = {
        "schema_version": "m6-parser-reference.v1",
        "annotation_id": "isolated-delimited-fixture-label",
        "case_id": source["source_id"],
        "source": identity,
        "evaluation": {
            "split": "calibration",
            "expected_support_status": support,
            "route_contract_id": DELIMITED_DIAGNOSTIC if support == "unsupported" else None,
        },
        "annotation": {
            "kind": "independent",
            "status": "frozen",
            "protocol_version": DELIMITED_ENGINEERING_PROTOCOL,
            "reviewer_id": ENGINEERING_AUTHOR,
            "created_at": "2026-12-08T00:00:00Z",
        },
        "units": [
            {
                "unit_id": f"row-{index}",
                "unit_type": "record",
                "ordinal": index,
                "segments": [
                    {
                        "segment_id": f"cells-{index}",
                        "ordinal": 0,
                        "segment_type": "delimited_row",
                        "expected_value": cells.copy(),
                        "verification_status": "verified",
                        "expected_route_status": "returned",
                        "locator": {"scheme": "code_line", "line_start": start, "line_end": end},
                        "structure": {"delimiter": delimiter, "header": header and index == 0},
                    }
                ],
            }
            for index, (start, end, cells) in enumerate(rows)
        ],
    }
    return data, source, reference


def make_block(case, index, start, end, cells, *, delimiter=None):
    source = case[1]
    if delimiter is None:
        delimiter = "," if source["subtype"] == "csv" else "\t"
    return ParseBlock(
        block_id=f"row-{index}",
        kind="table_row",
        text=delimiter.join(str(cell) for cell in cells),
        value={"row_index": index, "values": cells, "candidate_header": index == 0},
        locator=Locator(
            kind="delimited_row",
            coordinates={
                "row_index": index,
                "physical_line_start": start,
                "physical_line_end": end,
                "delimiter": delimiter,
            },
        ),
        source_digest=ContentDigest(algorithm="sha256", value=source["sha256"]),
        run_id="isolated-delimited-worker",
        selector_version="m6-locator.v1",
    )


def make_reply(runner, case, blocks, *, widths=()):
    count = len(blocks)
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
    return runner.WorkerReply(
        Detection(family="table", subtype=case[1]["subtype"], supported=True, confidence=0.85),
        AdapterOutput(
            blocks=tuple(blocks),
            completeness=(ledger,),
            warnings=widths,
            status="partial" if widths else "complete",
        ),
        DeterministicAdapter.name,
        DeterministicAdapter.version,
    )


@windows_worker
def test_real_csv_multiline_and_uneven_rows_preserve_blank_and_absent(runner):
    case = table_case(CSV, CSV_ROWS, header=True, support="partial_by_design")
    result = runner.run_delimited_fixture(*case)
    score = result.score
    assert result.failure is None and score.observed_status == "ragged" and score.route_match
    assert score.cell_counts == {"exact": 7} and score.exact_cell_fraction == 1
    assert score.delimiter_match and score.header_hint_match and score.row_order_match
    assert all(row.line_range_match for row in score.rows)
    assert score.raw_record_text is None and score.cell_byte_locations is None
    assert score.evidence_grade == "engineering_fixture" and not score.publishable
    rows = result.reply.output.blocks
    assert [tuple(block.value["values"]) for block in rows] == [tuple(row[2]) for row in CSV_ROWS]
    assert rows[1].locator.coordinates["physical_line_end"] == 3
    assert result.reply.output.warnings == ("row_4_column_count_mismatch",)
    (ledger,) = result.reply.output.completeness
    assert (ledger.completed, ledger.failed) == (4, 1)


@windows_worker
def test_real_tsv_quoted_tab_and_headerless_table(runner):
    result = runner.run_delimited_fixture(*table_case(TSV, TSV_ROWS, subtype="tsv"))
    score = result.score
    assert result.failure is None and score.route_match and score.delimiter_match
    assert score.header_hint_match is False and score.row_order_match
    assert score.cell_counts == {"exact": 4}
    assert all(row.line_range_match for row in score.rows)
    assert tuple(result.reply.output.blocks[0].value["values"]) == ("A\tB", "007")


@windows_worker
def test_real_csv_sniffer_mismatch_keeps_route_failure_visible(runner):
    case = table_case(
        "alpha;bravo\ncharlie;delta\n",
        [
            (1, 1, ["alpha;bravo"]),
            (2, 2, ["charlie;delta"]),
        ],
    )
    result = runner.run_delimited_fixture(*case)
    score = result.score
    assert result.failure is None and not score.route_match
    assert score.delimiter_match is False and score.unavailable_reason == "delimiter_mismatch"
    assert score.cell_counts is None and score.exact_cell_fraction is None
    assert {row.locator.coordinates["delimiter"] for row in result.reply.output.blocks} == {";"}


@windows_worker
def test_real_unterminated_quote_is_diagnostic_even_if_baseline_returns_it(runner):
    case = table_case('id,note\n007,"unfinished\n', support="unsupported")
    result = runner.run_delimited_fixture(*case)
    assert result.failure is None and result.score.observed_status == "complete"
    assert not result.score.route_match and result.score.cell_counts is None
    assert result.score.unavailable_reason == "diagnostic_fixture"
    assert tuple(result.reply.output.blocks[1].value["values"]) == ("007", "unfinished\n")


@windows_worker
@pytest.mark.parametrize(("subtype", "retained"), [("tsv", 0), ("tsv", 1), ("csv", 0)])
def test_real_output_cap_preserves_prefix_and_charges_missing_cells(runner, subtype, retained):
    long = "x" * 16_384
    values = [("007", long), ("008", "ok")]
    if retained:
        values.reverse()
    delimiter = "," if subtype == "csv" else "\t"
    text = "".join(f"{identifier}{delimiter}{value}\n" for identifier, value in values)
    case = table_case(
        text, [(i, i, list(cells)) for i, cells in enumerate(values, 1)], subtype=subtype
    )
    capped = runner.run_delimited_fixture(*case, limits=ParserLimits(max_output_bytes=4096))
    normal = runner.run_delimited_fixture(*case)
    assert capped.failure is None and capped.score.observed_status == "capped"
    assert not capped.score.route_match and len(capped.reply.output.blocks) == retained
    assert capped.score.delimiter_match is (True if retained else None)
    assert capped.score.exact_cell_fraction == retained / 2
    assert capped.score.cell_counts["missing"] == 4 - 2 * retained
    assert [row.row for row in capped.score.rows if row.status == "missing"] == list(
        range(retained + 1, 3)
    )
    assert normal.source_sha256 == capped.source_sha256
    assert normal.score.route_match and normal.score.cell_counts == {"exact": 4}


@windows_worker
def test_real_timeout_reaps_table_worker_releases_slots_and_allows_retry(runner, monkeypatch):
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

    case = table_case(TSV, TSV_ROWS, subtype="tsv")
    with monkeypatch.context() as patch:
        patch.setattr(isolated, "create_worker_process", launch_stall)
        result = runner.run_delimited_fixture(*case, limits=ParserLimits(max_parser_seconds=3))
    assert result.failure.category == "timeout" and result.failure.deadline_phase == "exchange"
    assert len(exits) == 1 and exits[0] not in {None, 0}
    assert result.reply is None and result.score.unavailable_reason == "timeout"
    assert not result.score.route_match and result.score.cell_counts is None
    with isolated.parser_capacity_slot(), isolated.parser_capacity_slot():
        with pytest.raises(ParserCapacityError), isolated.parser_capacity_slot():
            pytest.fail("a third slot was available")
    retry = runner.run_delimited_fixture(*case)
    assert retry.score.route_match and retry.score.cell_counts == {"exact": 4}


def test_csv_example_counts_missing_blank_and_extra_cell_instead_of_realigning(
    runner,
    monkeypatch,
):
    case = table_case(CSV, CSV_ROWS, header=True, support="partial_by_design")
    reply = make_reply(
        runner,
        case,
        [
            make_block(case, 0, 1, 1, ["id", "note"]),
            make_block(case, 1, 2, 3, ["007", "line one\r\nঢাকা, line two"]),
            make_block(case, 2, 4, 4, ["008"]),
            make_block(case, 3, 5, 5, ["009", ""]),
        ],
        widths=("row_3_column_count_mismatch",),
    )
    monkeypatch.setattr(runner, "run_baseline_fixture_worker", lambda *a, **kw: (reply, None))
    score = runner.run_delimited_fixture(*case).score
    assert score.observed_status == "ragged" and not score.route_match
    assert score.cell_counts == {"exact": 6, "missing": 1, "extra": 1}
    assert score.exact_cell_fraction == 0.75 and score.header_hint_match and score.row_order_match
    assert [
        (cell.row, cell.column, cell.status) for cell in score.cells if cell.status != "exact"
    ] == [
        (3, 2, "missing"),
        (4, 2, "extra"),
    ]


def test_tsv_example_counts_identifier_change_and_header_hint_independently(runner, monkeypatch):
    case = table_case(TSV, TSV_ROWS, subtype="tsv")
    reply = make_reply(
        runner,
        case,
        [
            make_block(case, 0, 1, 1, ["A\tB", "7"]),
            make_block(case, 1, 2, 2, ["ঢাকা", " 0 "]),
        ],
    )
    monkeypatch.setattr(runner, "run_baseline_fixture_worker", lambda *a, **kw: (reply, None))
    score = runner.run_delimited_fixture(*case).score
    assert score.route_match and score.cell_counts == {"exact": 3, "changed": 1}
    assert score.exact_cell_fraction == 0.75 and score.header_hint_match is False


def test_missing_row_keeps_later_source_bound_cells_scorable(runner, monkeypatch):
    rows = [(1, 1, ["a", "1"]), (2, 2, ["b", "2"]), (3, 3, ["c", "3"])]
    case = table_case("a,1\nb,2\nc,3\n", rows)
    reply = make_reply(
        runner,
        case,
        [
            make_block(case, 0, 1, 1, ["a", "1"]),
            make_block(case, 2, 3, 3, ["c", "3"]),
        ],
    )
    monkeypatch.setattr(runner, "run_baseline_fixture_worker", lambda *a, **kw: (reply, None))
    result = runner.run_delimited_fixture(*case)
    assert result.failure is None and not result.score.route_match
    assert result.score.observed_status == "complete"
    assert result.score.cell_counts == {"exact": 4, "missing": 2}
    assert result.score.rows[1].status == "missing"
    assert result.score.rows[2].line_range_match is True


def test_row_column_shifts_and_line_ranges_have_separate_outcomes(runner, monkeypatch):
    case = table_case('a,"b\nbb"\nc,d\n', [(1, 2, ["a", "b\nbb"]), (3, 3, ["c", "d"])])
    reply = make_reply(
        runner,
        case,
        [
            make_block(case, 1, 2, 3, ["b\nbb", "a"]),
            make_block(case, 0, 1, 1, ["c", "d"]),
        ],
    )
    monkeypatch.setattr(runner, "run_baseline_fixture_worker", lambda *a, **kw: (reply, None))
    score = runner.run_delimited_fixture(*case).score
    assert score.cell_counts == {"changed": 4}
    assert score.row_order_match is False
    assert [row.line_range_match for row in score.rows] == [False, False]


@pytest.mark.parametrize(
    "issue",
    [
        "digest",
        "adapter",
        "route",
        "ledger",
        "ragged_warning",
        "index_disagreement",
        "duplicate_index",
        "boolean_index",
        "invalid_cells",
        "header_type",
        "false_first_header_hint",
        "invalid_line",
        "mixed_delimiters",
        "cap_order",
        "cap_ledger",
    ],
)
def test_contradictory_worker_reply_cannot_earn_credit(runner, monkeypatch, issue):
    from score_m6_delimited_fixture import DELIMITED_PROFILES

    case = table_case(TSV, TSV_ROWS, subtype="tsv")
    first = make_block(case, 0, 1, 1, ["A\tB", "007"])
    second = make_block(case, 1, 2, 2, ["ঢাকা", " 0 "])
    if issue == "digest":
        first = first.model_copy(
            update={
                "source_digest": ContentDigest(algorithm="sha256", value="0" * 64),
            }
        )
    elif issue == "duplicate_index":
        second = first
    elif issue == "invalid_cells":
        first = make_block(case, 0, 1, 1, ["A\tB", 7])
    elif issue in {"index_disagreement", "header_type", "false_first_header_hint"}:
        value = dict(first.value)
        if issue == "index_disagreement":
            value["row_index"] = 1
        else:
            value["candidate_header"] = 1 if issue == "header_type" else False
        first = first.model_copy(update={"value": value})
    elif issue == "invalid_line":
        second = make_block(case, 1, 1, 2, ["ঢাকা", " 0 "])
    elif issue == "mixed_delimiters":
        second = make_block(case, 1, 2, 2, ["ঢাকা", " 0 "], delimiter=DELIMITED_PROFILES["csv"][1])
    elif issue == "boolean_index":
        first = make_block(case, False, 1, 1, ["A\tB", "007"])
    reply = make_reply(runner, case, [first, second])
    if issue == "adapter":
        reply = reply._replace(adapter_version="unapproved")
    elif issue == "route":
        reply = reply._replace(detection=reply.detection.model_copy(update={"subtype": "csv"}))
    elif issue == "ledger":
        reply = reply._replace(output=reply.output.model_copy(update={"completeness": ()}))
    elif issue == "ragged_warning":
        reply = make_reply(runner, case, [first, second], widths=("row_2_column_count_mismatch",))
    elif issue in {"cap_order", "cap_ledger"}:
        warning = "adapter_output_byte_limit_reached"
        ledger = CompletenessLedger(
            unit_name="adapter_output_blocks",
            expected=None,
            attempted=1 if issue == "cap_ledger" else 2,
            completed=1,
            skipped=1,
            failed=0,
            reasons=(warning,),
            verifiable=False,
        )
        reply = reply._replace(
            output=AdapterOutput(
                blocks=(first if issue == "cap_ledger" else second,),
                warnings=(warning,),
                completeness=(ledger,),
                status="partial",
            )
        )
    monkeypatch.setattr(runner, "run_baseline_fixture_worker", lambda *a, **kw: (reply, None))
    result = runner.run_delimited_fixture(*case)
    assert result.failure.category == "invalid_reply" and result.reply is reply
    assert not result.score.route_match and result.score.cell_counts is None


@pytest.mark.parametrize(
    "issue",
    [
        "hash",
        "draft",
        "source_id",
        "split",
        "subtype",
        "ordinal",
        "delimiter",
        "header",
        "line_range",
        "cell_type",
        "width_expectation",
        "bom",
        "diagnostic_labels",
        "unresolved_delimiter",
    ],
)
def test_ineligible_reference_stops_before_worker_launch(runner, monkeypatch, issue):
    data, source, reference = table_case(TSV, TSV_ROWS, subtype="tsv")
    segment = reference["units"][1]["segments"][0]
    if issue == "hash":
        data = data.replace(b"007", b"008")
    elif issue == "draft":
        reference["annotation"]["status"] = "draft"
    elif issue == "source_id":
        reference["source"]["source_id"] = "other-source"
    elif issue == "split":
        reference["evaluation"]["split"] = "dev"
    elif issue == "subtype":
        source["subtype"] = "tsv_draft_review"
    elif issue == "ordinal":
        reference["units"][1]["ordinal"] = 2
    elif issue == "delimiter":
        segment["structure"]["delimiter"] = ","
    elif issue == "header":
        segment["structure"]["header"] = True
    elif issue == "line_range":
        segment["locator"]["line_end"] = 3
    elif issue == "cell_type":
        segment["expected_value"][1] = 0
    elif issue == "width_expectation":
        reference["evaluation"]["expected_support_status"] = "partial_by_design"
    elif issue == "diagnostic_labels":
        reference["evaluation"] = table_case(TSV, subtype="tsv", support="unsupported")[2][
            "evaluation"
        ]
    elif issue == "unresolved_delimiter":
        reference["ambiguities"] = [
            {
                "ambiguity_id": "delimiter",
                "description": "Two delimiter interpretations remain possible.",
                "affected_dimensions": ["delimiter"],
                "resolution": "mark_uncertain",
            }
        ]
    else:
        data = b"\xef\xbb\xbf" + data
        identity = {"sha256": hashlib.sha256(data).hexdigest(), "byte_length": len(data)}
        source.update(identity)
        reference["source"].update(identity)

    monkeypatch.setattr(
        runner,
        "run_baseline_fixture_worker",
        lambda *a, **kw: pytest.fail(
            "ineligible table fixture reached the worker",
        ),
    )
    with pytest.raises(runner.ValidationError):
        runner.run_delimited_fixture(data, source, reference)


@pytest.mark.parametrize(
    ("subtype", "text", "media_type"),
    [
        ("csv", "1,2", "text/csv"),
        ("tsv", "1\t2", "text/tab-separated-values"),
    ],
)
def test_only_source_bytes_neutral_metadata_and_trusted_limits_go_to_worker(
    runner,
    monkeypatch,
    subtype,
    text,
    media_type,
):
    case = table_case(text, [(1, 1, ["1", "2"])], subtype=subtype)
    case[1]["source_locator_ref"] = "local-only/path"
    reply = make_reply(runner, case, [make_block(case, 0, 1, 1, ["1", "2"])])
    limits = ParserLimits(max_parser_seconds=10)

    def launch(data, **kwargs):
        assert data == case[0]
        assert kwargs == {
            "filename": f"fixture.{subtype}",
            "media_type": media_type,
            "limits": limits,
        }
        return reply, None

    monkeypatch.setattr(runner, "run_baseline_fixture_worker", launch)
    assert runner.run_delimited_fixture(*case, limits=limits).score.route_match
