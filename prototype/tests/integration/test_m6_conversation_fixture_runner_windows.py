"""Hand-checked turn scoring controls and live Windows worker checks."""

from __future__ import annotations

import hashlib
import json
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
CAP = "adapter_output_byte_limit_reached"
FIRST = {"source_id": "007", "speaker": "Kai", "text": 'Quoted: "Mei: ১২".\nKeep 007.  '}
SECOND = {"source_id": "008", "speaker": "Mei", "text": FIRST["text"]}
THIRD = {
    "source_id": "009",
    "speaker": "Kai",
    "text": "Correction: ১৪.",
    "recorded_at": "2026-04-23T09:00:00+06:00",
}


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2] / "scripts"))
    import run_m6_conversation_fixture
    from run_m6_json_fixture import WorkerReply

    return run_m6_conversation_fixture, WorkerReply


def conversation_case(*rows, endings=None, raw_lines=None):
    from score_m6_conversation_fixture import CONVERSATION_PROTOCOL
    from score_m6_json_fixture import ENGINEERING_AUTHOR

    if endings is None:
        endings = [b"\n"] * len(rows)
    if raw_lines is None:
        raw_lines = [json.dumps(row, ensure_ascii=False).encode("utf-8") for row in rows]
    data = bytearray()
    units = []
    for index, (row, raw_line, ending) in enumerate(zip(rows, raw_lines, endings, strict=True)):
        start, end = len(data), len(data) + len(raw_line)
        data.extend(raw_line + ending)
        units.append(
            {
                "unit_id": f"turn-{index}",
                "unit_type": "turn",
                "ordinal": index,
                "locator": {"scheme": "byte_offset", "start": start, "end": end},
                "segments": [
                    {
                        "segment_id": f"text-{index}",
                        "ordinal": 0,
                        "segment_type": "turn_text",
                        "verification_status": "verified",
                        "expected_route_status": "returned",
                        "exact_text": row["text"],
                        "structure": {key: value for key, value in row.items() if key != "text"},
                        "locator": {
                            "scheme": "code_line",
                            "line_start": index + 1,
                            "line_end": index + 1,
                        },
                    }
                ],
            }
        )
    identity = {
        "source_id": "isolated-turns-fixture",
        "sha256": hashlib.sha256(data).hexdigest(),
        "byte_length": len(data),
        "media_type": "application/jsonl",
        "input_family": "conversation",
        "subtype": "conversation_turns",
        "lineage_group_id": "isolated-turns-fixture",
        "provenance": "synthetic",
        "rights_status": "approved",
    }
    source = {**identity, "split": "calibration", "inclusion_status": "included"}
    reference = {
        "schema_version": "m6-parser-reference.v1",
        "annotation_id": "isolated-turns-label",
        "case_id": identity["source_id"],
        "source": identity,
        "evaluation": {"split": "calibration", "expected_support_status": "supported"},
        "annotation": {
            "kind": "independent",
            "status": "frozen",
            "protocol_version": CONVERSATION_PROTOCOL,
            "reviewer_id": ENGINEERING_AUTHOR,
            "created_at": "2026-12-08T00:00:00Z",
        },
        "units": units,
    }
    return bytes(data), source, reference


def block_for(case, index, value):
    data, source, reference = case
    locator = reference["units"][index]["locator"]
    start, end = locator["start"], locator["end"]
    return ParseBlock(
        block_id=f"record-{index}",
        kind="json_record",
        value=value,
        text=data[start:end].decode("utf-8"),
        locator=Locator(
            kind="jsonl_record",
            coordinates={"record_index": index, "byte_start": start, "byte_end": end},
        ),
        source_digest=ContentDigest(algorithm="sha256", value=source["sha256"]),
        run_id="isolated-turns-worker",
        selector_version="m6-locator.v1",
    )


def reply_for(runner, *blocks, capped=False):
    count = len(blocks)
    reasons = (CAP,) if capped else ()
    ledger = CompletenessLedger(
        unit_name="adapter_output_blocks" if capped else "jsonl_records",
        expected=None if capped else count,
        attempted=count + int(capped),
        completed=count,
        skipped=int(capped),
        failed=0,
        reasons=reasons,
        verifiable=not capped,
    )
    return runner[1](
        Detection(family="structured", subtype="jsonl", supported=True, confidence=0.9),
        AdapterOutput(
            blocks=blocks,
            status="partial" if capped else "complete",
            warnings=reasons,
            completeness=(ledger,),
        ),
        DeterministicAdapter.name,
        DeterministicAdapter.version,
    )


def run_control(runner, monkeypatch, case, reply):
    module = runner[0]

    def worker(data, **kwargs):
        assert data is case[0]
        assert kwargs == {
            "filename": "fixture.jsonl",
            "media_type": "application/jsonl",
            "limits": ParserLimits(),
        }
        return reply, None

    monkeypatch.setattr(module, "run_baseline_fixture_worker", worker)
    return module.run_conversation_fixture(*case)


@windows_worker
@pytest.mark.parametrize("with_ids", [True, False])
def test_real_mixed_language_preserves_original_turns_and_lexical_metadata(runner, with_ids):
    rows = [{**FIRST, "recorded_at": "2026-04-24T16:30:00Z"}, SECOND, THIRD]
    if not with_ids:
        rows = [{key: value for key, value in row.items() if key != "source_id"} for row in rows]
    case = conversation_case(*rows, endings=[b"\r\n", b"\n", b""])
    result = runner[0].run_conversation_fixture(*case)
    assert (
        result.failure is None and result.score.route_match and result.score.identity_coverage_match
    )
    assert result.score.turn_counts == {"exact": 3} and result.score.exact_turn_fraction == 1
    assert result.score.evidence_grade == "engineering_fixture" and not result.score.publishable
    assert (
        result.reply.detection.family == "structured" and result.reply.detection.subtype == "jsonl"
    )
    assert result.score.emission_order_match is True
    assert [turn.source_id for turn in result.score.turns] == [row.get("source_id") for row in rows]
    assert [turn.recorded_at for turn in result.score.turns] == ["exact", None, "exact"]
    for turn, block, unit, row in zip(
        result.score.turns, result.reply.output.blocks, case[2]["units"], rows, strict=True
    ):
        assert turn.location_match and turn.raw_line_match and turn.speaker == "exact"
        assert block.value["text"] == row["text"]
        assert block.locator.coordinates["byte_start"] == unit["locator"]["start"]
        assert block.locator.coordinates["byte_end"] == unit["locator"]["end"]


@windows_worker
def test_real_detector_specialization_remains_visible_without_a_turn_score(runner):
    case = conversation_case({"text": 'The message quotes "<html>".'})
    result = runner[0].run_conversation_fixture(*case)
    assert result.failure is None and result.score.observed_status == "other_route"
    assert result.reply.detection.family == "web_email" and result.reply.detection.subtype == "html"
    assert result.score.turn_counts is None and result.score.exact_turn_fraction is None
    assert result.score.identity_coverage_match is None and not result.score.route_match


@windows_worker
@pytest.mark.parametrize("retained", [0, 1])
def test_real_caps_score_only_the_retained_prefix_and_keep_all_turns_in_denominator(
    runner, retained
):
    long = {**SECOND, "text": "q" * 16_384}
    rows = (FIRST, long, THIRD) if retained else (long, FIRST, THIRD)
    case = conversation_case(*rows)
    run = runner[0].run_conversation_fixture
    result = run(*case, limits=ParserLimits(max_output_bytes=4096))
    assert result.failure is None and result.score.observed_status == "capped"
    assert not result.score.route_match and not result.score.identity_coverage_match
    assert len(result.reply.output.blocks) == retained
    assert [turn.status for turn in result.score.turns] == ["exact"] * retained + ["missing"] * (
        3 - retained
    )
    assert result.score.exact_turn_fraction == pytest.approx(retained / 3)
    (ledger,) = result.reply.output.completeness
    assert ledger.attempted == retained + 1 and ledger.completed == retained
    assert ledger.skipped == 1 and ledger.expected is None and ledger.reasons == (CAP,)
    retry = run(*case)
    assert retry.failure is None and retry.source_sha256 == result.source_sha256
    assert retry.score.route_match and retry.score.turn_counts == {"exact": 3}


@windows_worker
def test_real_timeout_kills_worker_releases_both_slots_and_retries_same_bytes(runner, monkeypatch):
    isolated._get_profile(isolated._resolve_worker_runtime(BASELINE_RUNTIME_ID))
    launch = isolated.create_worker_process
    terminated, reaped = [], []

    class ObservedWorker:
        def __init__(self, worker):
            self.worker = worker

        def __getattr__(self, name):
            return getattr(self.worker, name)

        def terminate(self):
            self.worker.terminate()
            terminated.append(self.worker.process_id)

        def close(self):
            try:
                if self.worker.wait(0) and self.worker.exit_code() != 0:
                    reaped.append(self.worker.process_id)
            finally:
                self.worker.close()

    def launch_stall(**kwargs):
        kwargs["arguments"] = (*kwargs["arguments"][:-1], "import time; time.sleep(15)")
        return ObservedWorker(launch(**kwargs))

    case = conversation_case(FIRST, SECOND)
    run = runner[0].run_conversation_fixture
    with monkeypatch.context() as patch:
        patch.setattr(isolated, "create_worker_process", launch_stall)
        timed_out = run(*case, limits=ParserLimits(max_parser_seconds=3))
    assert timed_out.failure.category == timed_out.score.observed_status == "timeout"
    assert timed_out.failure.deadline_phase == "exchange" and timed_out.reply is None
    assert timed_out.score.turn_counts is None and timed_out.score.exact_turn_fraction is None
    assert len(set(terminated)) == 1 and reaped == [terminated[0]]
    with isolated.parser_capacity_slot(), isolated.parser_capacity_slot():
        with pytest.raises(ParserCapacityError), isolated.parser_capacity_slot():
            pytest.fail("a third slot was available")
    retry = run(*case)
    assert retry.failure is None and retry.source_sha256 == timed_out.source_sha256
    assert retry.score.route_match and retry.score.turn_counts == {"exact": 2}


def test_hand_checked_swapped_speakers_and_unattributed_quoted_name(runner, monkeypatch):
    quoted = {"source_id": "010", "text": 'Quote: "Kai: test".'}
    case = conversation_case(FIRST, SECOND, quoted)
    reply = reply_for(
        runner,
        block_for(case, 0, {**FIRST, "speaker": "Mei"}),
        block_for(case, 1, {**SECOND, "speaker": "Kai"}),
        block_for(case, 2, {**quoted, "speaker": "Kai"}),
    )
    result = run_control(runner, monkeypatch, case, reply)
    assert result.failure is None and result.score.route_match
    assert result.score.turn_counts == {"exact": 3}
    assert [turn.speaker for turn in result.score.turns] == ["changed", "changed", "unexpected"]


def test_hand_checked_known_ids_moved_keep_text_but_fail_location_and_order(runner, monkeypatch):
    case = conversation_case(FIRST, THIRD)
    reply = reply_for(runner, block_for(case, 0, THIRD), block_for(case, 1, FIRST))
    result = run_control(runner, monkeypatch, case, reply)
    assert result.failure is None and result.score.route_match
    assert result.score.turn_counts == {"exact": 2} and result.score.emission_order_match is False
    assert [turn.location_match for turn in result.score.turns] == [False, False]
    assert [turn.observed_line for turn in result.score.turns] == [2, 1]


def test_hand_checked_unknown_id_adds_extra_and_keeps_missing(runner, monkeypatch):
    case = conversation_case(FIRST, THIRD)
    reply = reply_for(
        runner, block_for(case, 0, FIRST), block_for(case, 1, {**THIRD, "source_id": "foreign"})
    )
    result = run_control(runner, monkeypatch, case, reply)
    assert (
        result.failure is None
        and result.score.route_match
        and not result.score.identity_coverage_match
    )
    assert result.score.turn_counts == {"exact": 1, "missing": 1, "extra": 1}
    assert result.score.exact_turn_fraction == pytest.approx(1 / 3)
    assert [turn.source_id for turn in result.score.turns] == ["007", "009", "foreign"]
    assert result.score.turns[1].speaker == result.score.turns[1].recorded_at == "missing"


def test_swapped_no_id_texts_stay_at_their_line_and_invented_id_is_flagged(runner, monkeypatch):
    first, second = {"text": "First line"}, {"text": "Second line"}
    case = conversation_case(first, second)
    reply = reply_for(
        runner, block_for(case, 0, {**second, "source_id": "invented"}), block_for(case, 1, first)
    )
    result = run_control(runner, monkeypatch, case, reply)
    assert result.failure is None and result.score.turn_counts == {"changed": 2}
    assert result.score.route_match and not result.score.identity_coverage_match
    assert result.score.emission_order_match is True
    assert [turn.unexpected_id for turn in result.score.turns] == [True, False]
    assert all(turn.location_match for turn in result.score.turns)


def test_same_instant_reformatted_timestamp_is_a_metadata_change_only(runner, monkeypatch):
    case = conversation_case(THIRD)
    reply = reply_for(runner, block_for(case, 0, {**THIRD, "recorded_at": "2026-04-23T03:00:00Z"}))
    result = run_control(runner, monkeypatch, case, reply)
    assert result.failure is None and result.score.turn_counts == {"exact": 1}
    (turn,) = result.score.turns
    assert turn.recorded_at == "changed" and turn.speaker == "exact" and turn.location_match


@pytest.mark.parametrize(
    "fault",
    [
        "digest",
        "duplicate_id",
        "missing_id",
        "duplicate_line",
        "out_of_range",
        "short_complete",
        "wrong_worker",
        "wrong_cap",
        "shifted_prefix",
        "wrong_prefix_id",
    ],
)
def test_invalid_reply_leaves_all_turn_scores_unavailable(runner, monkeypatch, fault):
    case = conversation_case(FIRST, SECOND)
    first, second = block_for(case, 0, FIRST), block_for(case, 1, SECOND)
    if fault == "digest":
        first = first.model_copy(
            update={"source_digest": ContentDigest(algorithm="sha256", value="0" * 64)}
        )
    elif fault == "duplicate_id":
        second = block_for(case, 1, FIRST)
    elif fault == "missing_id":
        second = block_for(case, 1, {"text": SECOND["text"]})
    elif fault == "duplicate_line":
        second = block_for(case, 0, SECOND)
    elif fault == "out_of_range":
        coords = dict(second.locator.coordinates)
        coords["byte_start"] -= 1
        second = second.model_copy(
            update={"locator": Locator(kind="jsonl_record", coordinates=coords)}
        )
    reply = reply_for(runner, first, second)
    if fault == "short_complete":
        reply = reply_for(runner, first)
    elif fault == "wrong_worker":
        reply = reply._replace(adapter_version="different")
    elif fault == "wrong_cap":
        reply = reply_for(runner, first, capped=True)
        (ledger,) = reply.output.completeness
        reply = reply._replace(
            output=reply.output.model_copy(
                update={"completeness": (ledger.model_copy(update={"skipped": 0}),)}
            )
        )
    elif fault == "shifted_prefix":
        reply = reply_for(runner, second, capped=True)
    elif fault == "wrong_prefix_id":
        reply = reply_for(runner, block_for(case, 0, SECOND), capped=True)
    result = run_control(runner, monkeypatch, case, reply)
    assert result.failure.category == result.score.observed_status == "invalid_reply"
    assert (
        result.reply is reply and result.score.turn_counts is None and not result.score.route_match
    )
    assert result.score.exact_turn_fraction is None


@pytest.mark.parametrize("split_character", [False, True])
def test_location_distinguishes_valid_shorter_range_from_split_utf8(
    runner, monkeypatch, split_character
):
    turn = {"text": "বাংলা"}
    case = conversation_case(turn)
    block = block_for(case, 0, turn)
    coords = dict(block.locator.coordinates)
    bangla_start = case[0].index(turn["text"].encode("utf-8"))
    coords["byte_start"] = bangla_start + int(split_character)
    block = block.model_copy(update={"locator": Locator(kind="jsonl_record", coordinates=coords)})
    result = run_control(runner, monkeypatch, case, reply_for(runner, block))
    if split_character:
        assert (
            result.failure.category == "invalid_reply" and "splits a UTF-8" in result.failure.detail
        )
        assert result.score.turn_counts is None
    else:
        assert result.failure is None and result.score.turn_counts == {"exact": 1}
        assert result.score.turns[0].location_match is False


def test_valid_cap_ledger_cannot_attest_to_a_different_raw_turn(runner, monkeypatch):
    first, second = {"text": "alpha"}, {"text": "bravo"}
    case = conversation_case(first, second)
    second_block = block_for(case, 1, second)
    alleged_prefix = block_for(case, 0, second).model_copy(update={"text": second_block.text})
    result = run_control(runner, monkeypatch, case, reply_for(runner, alleged_prefix, capped=True))
    assert (
        result.failure.category == "invalid_reply"
        and "original turn prefix" in result.failure.detail
    )
    assert result.score.turn_counts is None


@pytest.mark.parametrize(
    ("raw_line", "error"),
    [
        (b"", "one valid JSON object"),
        (b"{", "valid JSON object"),
        (b'{"text":"a","text":"b"}', "Duplicate JSON key"),
        (b'\xef\xbb\xbf{"text":"a"}', "BOM-free UTF-8"),
        (b'{"text":"\\ud800"}', "valid UTF-8 text"),
        (b'{"text":7}', "supported string metadata"),
        (b'{"text":"x","speaker":null}', "supported string metadata"),
        (b'{"source_id":"  ","text":"a"}', "supported string metadata"),
        ('{"text":"a\u2028b"}'.encode(), "only LF and CRLF"),
    ],
)
def test_bad_source_stops_before_launch(runner, monkeypatch, raw_line, error):
    case = conversation_case({"text": "a"}, raw_lines=[raw_line])
    monkeypatch.setattr(
        runner[0],
        "run_baseline_fixture_worker",
        lambda *args, **kwargs: pytest.fail("worker started"),
    )
    with pytest.raises(runner[0].ValidationError, match=error):
        runner[0].run_conversation_fixture(*case)


@pytest.mark.parametrize(
    "fault",
    [
        "mixed_ids",
        "duplicate_ids",
        "wrong_text",
        "wrong_speaker",
        "wrong_span",
        "wrong_line",
        "wrong_hash",
        "draft",
    ],
)
def test_bad_reference_or_unstable_identity_stops_before_launch(runner, monkeypatch, fault):
    second = THIRD if fault != "duplicate_ids" else FIRST
    if fault == "mixed_ids":
        second = {"text": "A turn with no ID."}
    case = conversation_case(FIRST, second)
    source, reference = case[1:]
    unit = reference["units"][0]
    (segment,) = unit["segments"]
    if fault == "wrong_text":
        segment["exact_text"] = "different"
    elif fault == "wrong_speaker":
        segment["structure"]["speaker"] = "someone else"
    elif fault == "wrong_span":
        unit["locator"]["end"] -= 1
    elif fault == "wrong_line":
        segment["locator"]["line_end"] = 2
    elif fault == "wrong_hash":
        reference["source"]["sha256"] = source["sha256"] = "0" * 64
    elif fault == "draft":
        reference["annotation"]["status"] = "draft"
    monkeypatch.setattr(
        runner[0],
        "run_baseline_fixture_worker",
        lambda *args, **kwargs: pytest.fail("worker started"),
    )
    with pytest.raises(runner[0].ValidationError):
        runner[0].run_conversation_fixture(*case)
