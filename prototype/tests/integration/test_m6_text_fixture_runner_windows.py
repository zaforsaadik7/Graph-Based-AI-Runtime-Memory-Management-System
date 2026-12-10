"""Plain-text engineering scoring controls and live Windows worker checks."""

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
TEXT = "  লেখা — Note\r\n\r\n\tline 007.\nlast  \r\n"
TASKS = ("pasted_text", "plain_document")


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2] / "scripts"))
    import run_m6_text_fixture

    return run_m6_text_fixture


def text_case(text, task="pasted_text", *, passages=(), empty=False):
    from score_m6_json_fixture import ENGINEERING_AUTHOR
    from score_m6_text_fixture import (
        TEXT_EMPTY_DIAGNOSTIC,
        TEXT_ENGINEERING_PROTOCOL,
        TEXT_PROFILES,
    )

    data = text.encode("utf-8") if isinstance(text, str) else text
    identity = {
        "source_id": "isolated-text-fixture",
        "sha256": hashlib.sha256(data).hexdigest(),
        "byte_length": len(data),
        "media_type": "text/plain",
        "input_family": TEXT_PROFILES[task][0],
        "subtype": task,
        "lineage_group_id": "isolated-text-fixture",
        "provenance": "synthetic",
        "rights_status": "approved",
    }

    def segment(index, start, end, exact_text):
        return {
            "segment_id": f"text-{index}",
            "ordinal": index,
            "segment_type": "text_passage" if index else "whole_text",
            "exact_text": exact_text,
            "verification_status": "verified",
            "expected_route_status": "returned",
            "locator": {"scheme": "byte_offset", "start": start, "end": end},
        }

    units = []
    if not empty:
        segments = [segment(0, 0, len(data), text)]
        for index, passage in enumerate(passages, 1):
            passage_bytes = passage.encode("utf-8")
            start = data.index(passage_bytes)
            segments.append(segment(index, start, start + len(passage_bytes), passage))
        units.append(
            {"unit_id": "source", "unit_type": "source", "ordinal": 0, "segments": segments}
        )
    source = {**identity, "split": "calibration", "inclusion_status": "included"}
    reference = {
        "schema_version": "m6-parser-reference.v1",
        "annotation_id": "isolated-text-fixture-label",
        "case_id": identity["source_id"],
        "source": identity,
        "evaluation": {
            "split": "calibration",
            "expected_support_status": "unsupported" if empty else "supported",
            "route_contract_id": TEXT_EMPTY_DIAGNOSTIC if empty else None,
        },
        "annotation": {
            "kind": "independent",
            "status": "frozen",
            "protocol_version": TEXT_ENGINEERING_PROTOCOL,
            "reviewer_id": ENGINEERING_AUTHOR,
            "created_at": "2026-12-08T00:00:00Z",
        },
        "units": units,
    }
    return data, source, reference


def complete_reply(runner, case, text):
    from score_m6_text_fixture import TEXT_PROFILES

    ledger = CompletenessLedger(
        unit_name="source_bytes",
        expected=1,
        attempted=1,
        completed=1,
        skipped=0,
        failed=0,
        verifiable=True,
    )
    block = ParseBlock(
        block_id="source",
        kind="text",
        text=text,
        locator=Locator(
            kind="whole_source", coordinates={"byte_start": 0, "byte_end": len(case[0])}
        ),
        source_digest=ContentDigest(algorithm="sha256", value=case[1]["sha256"]),
        run_id="isolated-text-worker",
        selector_version="m6-locator.v1",
    )
    return runner.WorkerReply(
        Detection(
            family="conversation",
            subtype=TEXT_PROFILES[case[1]["subtype"]][1],
            supported=True,
            confidence=0.85,
        ),
        AdapterOutput(blocks=(block,), completeness=(ledger,), status="complete"),
        DeterministicAdapter.name,
        DeterministicAdapter.version,
    )


@windows_worker
@pytest.mark.parametrize(
    ("task", "subtype"), [("pasted_text", "plain_text"), ("plain_document", "txt")]
)
def test_real_plain_text_preserves_bytes_and_passage_positions(runner, task, subtype):
    case = text_case(TEXT, task, passages=("লেখা", "last  "))
    result = runner.run_text_fixture(*case)
    assert result.failure is None and result.score.route_match
    assert result.score.whole_source == "exact" and result.score.exact_unit_fraction == 1
    assert result.score.locator_match and result.score.evidence_grade == "engineering_fixture"
    assert not result.score.publishable
    assert result.reply.detection.subtype == subtype
    assert result.reply.detection.family == "conversation"
    (block,) = result.reply.output.blocks
    assert block.text.encode("utf-8") == case[0]
    assert block.locator.coordinates == {"byte_start": 0, "byte_end": len(case[0])}
    (ledger,) = result.reply.output.completeness
    assert (ledger.unit_name, ledger.expected, ledger.attempted, ledger.completed) == (
        "source_bytes",
        1,
        1,
        1,
    )
    assert [check.status for check in result.score.same_offset_checks] == ["exact", "exact"]
    assert result.score.same_offset_checks[0].passage.span == (2, 14)


@windows_worker
@pytest.mark.parametrize(
    ("text", "task", "status"),
    [
        ("", "pasted_text", "empty"),
        ("", "plain_document", "empty"),
        (" \t\r\n", "pasted_text", "empty_text"),
    ],
)
def test_real_empty_diagnostics_have_no_accuracy_score(runner, text, task, status):
    result = runner.run_text_fixture(*text_case(text, task, empty=True))
    assert result.failure is None and result.score.route_match
    assert result.score.observed_status == status and result.score.exact_unit_fraction is None
    assert result.score.locator_match is None and result.score.same_offset_checks is None
    assert result.reply.detection.family == "unknown" and not result.reply.output.blocks


@windows_worker
def test_real_whitespace_txt_and_specialized_json_route(runner):
    spaces = runner.run_text_fixture(*text_case("  \t\r\n", "plain_document"))
    assert (
        spaces.failure is None and spaces.score.route_match and spaces.score.whole_source == "exact"
    )
    result = runner.run_text_fixture(*text_case('{"number": 7}\r\n', "plain_document"))
    assert result.failure is None and result.score.observed_status == "other_route"
    assert not result.score.route_match and result.score.exact_unit_fraction is None
    assert (
        result.reply.detection.family == "structured" and result.reply.detection.subtype == "json"
    )


@windows_worker
@pytest.mark.parametrize("task", TASKS)
def test_real_cap_keeps_missing_block_and_same_source_can_be_retried(runner, task):
    case = text_case("a" * 16_384, task)
    capped = runner.run_text_fixture(*case, limits=ParserLimits(max_output_bytes=4096))
    assert capped.failure is None and capped.score.observed_status == "capped"
    assert not capped.score.route_match and not capped.reply.output.blocks
    assert capped.score.whole_source == "missing" and capped.score.exact_unit_fraction == 0
    normal = runner.run_text_fixture(*case)
    assert normal.source_sha256 == capped.source_sha256
    assert (
        normal.failure is None and normal.score.route_match and normal.score.whole_source == "exact"
    )


@windows_worker
def test_real_timeout_reaps_worker_releases_both_slots_and_allows_retry(runner, monkeypatch):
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

    case = text_case(TEXT)
    with monkeypatch.context() as patch:
        patch.setattr(isolated, "create_worker_process", launch_stall)
        result = runner.run_text_fixture(*case, limits=ParserLimits(max_parser_seconds=3))
    assert result.failure.category == "timeout" and result.failure.deadline_phase == "exchange"
    assert len(exits) == 1 and exits[0] not in {None, 0}
    assert result.reply is None and result.score.observed_status == "timeout"
    assert not result.score.route_match and result.score.exact_unit_fraction is None
    with isolated.parser_capacity_slot(), isolated.parser_capacity_slot():
        with pytest.raises(ParserCapacityError), isolated.parser_capacity_slot():
            pytest.fail("a third slot was available")
    retry = runner.run_text_fixture(*case)
    assert retry.source_sha256 == result.source_sha256 and retry.failure is None
    assert retry.score.route_match and retry.score.whole_source == "exact"


@pytest.mark.parametrize(
    ("task", "filename"), [("pasted_text", None), ("plain_document", "fixture.txt")]
)
def test_worker_receives_only_original_bytes_and_neutral_route_metadata(
    runner, monkeypatch, task, filename
):
    case = text_case(TEXT, task, passages=("লেখা",))

    def worker(data, **kwargs):
        assert data is case[0]
        assert kwargs == {
            "filename": filename,
            "media_type": "text/plain",
            "limits": ParserLimits(),
        }
        return complete_reply(runner, case, TEXT), None

    monkeypatch.setattr(runner, "run_baseline_fixture_worker", worker)
    assert runner.run_text_fixture(*case).score.whole_source == "exact"


@pytest.mark.parametrize(
    ("observed", "passage_statuses"),
    [
        ("ABC\nDEF", None),
        ("DEF\nABC\n", ["unmatched", "unmatched"]),
        ("ABC\nXYZ\n", ["exact", "unmatched"]),
    ],
)
def test_changed_source_does_not_search_for_moved_passages(
    runner, monkeypatch, observed, passage_statuses
):
    case = text_case("ABC\nDEF\n", passages=("ABC", "DEF"))
    reply = complete_reply(runner, case, observed)
    monkeypatch.setattr(
        runner, "run_baseline_fixture_worker", lambda *args, **kwargs: (reply, None)
    )
    result = runner.run_text_fixture(*case)
    assert result.failure is None and result.score.route_match and result.score.locator_match
    assert result.score.whole_source == "changed" and result.score.exact_unit_fraction == 0
    checks = result.score.same_offset_checks
    assert (None if checks is None else [check.status for check in checks]) == passage_statuses


@pytest.mark.parametrize(
    "fault",
    [
        "digest",
        "locator",
        "coordinate_type",
        "kind",
        "value",
        "ledger",
        "duplicates",
        "bad_cap",
        "adapter",
        "unsupported",
    ],
)
def test_inconsistent_worker_reply_is_not_scored(runner, monkeypatch, fault):
    case = text_case(TEXT)
    reply = complete_reply(runner, case, TEXT)
    (block,) = reply.output.blocks
    if fault in {"digest", "locator", "coordinate_type", "kind", "value"}:
        updates = {
            "digest": {"source_digest": ContentDigest(algorithm="sha256", value="0" * 64)},
            "locator": {
                "locator": Locator(
                    kind="whole_source", coordinates={"byte_start": 0, "byte_end": 1}
                )
            },
            "coordinate_type": {
                "locator": Locator(
                    kind="whole_source", coordinates={"byte_start": False, "byte_end": len(case[0])}
                )
            },
            "kind": {"kind": "json"},
            "value": {"value": {"text": TEXT}},
        }
        output = reply.output.model_copy(
            update={"blocks": (block.model_copy(update=updates[fault]),)}
        )
    elif fault in {"ledger", "duplicates", "bad_cap"}:
        updates = {
            "ledger": {"completeness": ()},
            "duplicates": {"blocks": (block, block)},
            "bad_cap": {
                "status": "partial",
                "blocks": (),
                "warnings": ("adapter_output_byte_limit_reached",),
            },
        }
        output = reply.output.model_copy(update=updates[fault])
    else:
        output = reply.output
        if fault == "adapter":
            reply = reply._replace(adapter_version="different")
        else:
            reply = reply._replace(
                detection=reply.detection.model_copy(update={"supported": False})
            )
    reply = reply._replace(output=output)
    monkeypatch.setattr(
        runner, "run_baseline_fixture_worker", lambda *args, **kwargs: (reply, None)
    )
    result = runner.run_text_fixture(*case)
    assert result.failure.category == result.score.observed_status == "invalid_reply"
    assert result.score.exact_unit_fraction is None and not result.score.route_match
    assert result.score.locator_match is None
    if fault == "digest":
        assert "digest disagrees" in result.failure.detail
    if fault in {"locator", "coordinate_type"}:
        assert "locator does not cover" in result.failure.detail


@pytest.mark.parametrize("subtype", ["plain_text", "empty"])
def test_empty_text_reference_keeps_expected_status_when_worker_disagrees(
    runner, monkeypatch, subtype
):
    case = text_case(" \t", empty=True)
    reply = complete_reply(runner, case, " \t")
    if subtype == "empty":
        reply = runner.WorkerReply(
            Detection(
                family="unknown",
                subtype="empty",
                supported=False,
                confidence=0,
                evidence=("empty_source",),
            ),
            AdapterOutput(status="unsupported"),
            "unsupported-content-router",
            "0.1.0",
        )
    monkeypatch.setattr(
        runner, "run_baseline_fixture_worker", lambda *args, **kwargs: (reply, None)
    )
    result = runner.run_text_fixture(*case)
    assert result.score.expected_status == "empty_text" and not result.score.route_match
    assert result.reply is reply and result.score.exact_unit_fraction is None
    if subtype == "empty":
        assert result.failure.category == result.score.observed_status == "invalid_reply"
    else:
        assert result.failure is None and result.score.observed_status == "other_route"


@pytest.mark.parametrize(
    "fault",
    [
        "hash",
        "draft",
        "split",
        "family",
        "whole_text",
        "short_whole_span",
        "overlap",
        "mid_character",
    ],
)
def test_bad_evidence_stops_before_launch(runner, monkeypatch, fault):
    data, source, reference = text_case(TEXT, passages=("লেখা", "last  "))
    whole, first, second = reference["units"][0]["segments"]
    if fault == "hash":
        reference["source"]["sha256"] = source["sha256"] = "0" * 64
    elif fault == "draft":
        reference["annotation"]["status"] = "draft"
    elif fault == "split":
        source["split"] = reference["evaluation"]["split"] = "development"
    elif fault == "family":
        reference["source"]["input_family"] = source["input_family"] = "document"
    elif fault == "whole_text":
        whole["exact_text"] = TEXT.rstrip("\r\n")
    elif fault == "short_whole_span":
        whole["locator"]["end"] -= 1
        whole["exact_text"] = TEXT[:-1]
    elif fault == "overlap":
        second["locator"] = first["locator"].copy()
        second["exact_text"] = first["exact_text"]
    else:
        first["locator"]["start"] += 1

    monkeypatch.setattr(
        runner, "run_baseline_fixture_worker", lambda *args, **kwargs: pytest.fail("worker started")
    )
    with pytest.raises(runner.ValidationError):
        runner.run_text_fixture(data, source, reference)


@pytest.mark.parametrize(
    ("data", "task"),
    [
        (b"\xff", "pasted_text"),
        (b"\xef\xbb\xbftext", "pasted_text"),
        ("text".encode("utf-16"), "plain_document"),
        (b"a\x00b", "plain_document"),
        (b"\t ", "plain_document"),
        (b"not empty", "pasted_text"),
    ],
)
def test_unsupported_encoding_or_misdeclared_empty_diagnostic_stops_before_launch(
    runner, monkeypatch, data, task
):
    monkeypatch.setattr(
        runner, "run_baseline_fixture_worker", lambda *args, **kwargs: pytest.fail("worker started")
    )
    with pytest.raises(runner.ValidationError):
        runner.run_text_fixture(*text_case(data, task, empty=True))
