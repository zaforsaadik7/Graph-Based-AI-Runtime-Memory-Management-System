"""Hand-checked YAML scoring controls and real Windows worker tests."""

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


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2] / "scripts"))
    import run_m6_yaml_fixture

    return run_m6_yaml_fixture


def yaml_case(text, *expected, diagnostic=False):
    from score_m6_json_fixture import ENGINEERING_AUTHOR
    from score_m6_yaml_fixture import YAML_ENGINEERING_PROTOCOL, YAML_REJECTION_DIAGNOSTIC

    data = text.encode("utf-8")
    identity = {
        "source_id": "isolated-yaml-fixture",
        "sha256": hashlib.sha256(data).hexdigest(),
        "byte_length": len(data),
        "media_type": "application/yaml",
        "input_family": "structured",
        "subtype": "yaml",
        "lineage_group_id": "isolated-yaml-fixture",
        "provenance": "synthetic",
        "rights_status": "approved",
    }
    source = {**identity, "split": "calibration", "inclusion_status": "included"}
    reference = {
        "schema_version": "m6-parser-reference.v1",
        "annotation_id": "isolated-yaml-fixture-label",
        "case_id": source["source_id"],
        "source": identity,
        "evaluation": {
            "split": "calibration",
            "expected_support_status": "unsupported" if diagnostic else "supported",
            "route_contract_id": YAML_REJECTION_DIAGNOSTIC if diagnostic else None,
        },
        "annotation": {
            "kind": "independent",
            "status": "frozen",
            "protocol_version": YAML_ENGINEERING_PROTOCOL,
            "reviewer_id": ENGINEERING_AUTHOR,
            "created_at": "2026-12-08T00:00:00Z",
        },
        "units": [
            {
                "unit_id": f"document-{index}",
                "unit_type": "record",
                "ordinal": index,
                "segments": [
                    {
                        "segment_id": f"value-{index}",
                        "ordinal": 0,
                        "segment_type": "yaml_value",
                        "verification_status": "verified",
                        "expected_route_status": "returned",
                        "expected_value": value,
                        "locator": {"scheme": "source_order", "unit_id": f"document-{index}"},
                    },
                ],
            }
            for index, value in enumerate(expected)
        ],
    }
    return data, source, reference


def block(case, index, value):
    return ParseBlock(
        block_id=f"document-{index}",
        kind="yaml_document",
        text="",
        value=value,
        locator=Locator(kind="yaml_document", coordinates={"document_index": index}),
        source_digest=ContentDigest(algorithm="sha256", value=case[1]["sha256"]),
        run_id="isolated-yaml-worker",
        selector_version="m6-locator.v1",
        warnings=("locator_coarse:yaml_document",),
    )


def complete_reply(runner, blocks):
    size = len(blocks)
    ledger = CompletenessLedger(
        unit_name="yaml_documents",
        expected=size,
        attempted=size,
        completed=size,
        skipped=0,
        failed=0,
        verifiable=True,
    )
    return runner.WorkerReply(
        Detection(family="structured", subtype="yaml", supported=True, confidence=0.9),
        AdapterOutput(blocks=tuple(blocks), completeness=(ledger,), status="complete"),
        DeterministicAdapter.name,
        DeterministicAdapter.version,
    )


@windows_worker
@pytest.mark.parametrize("extension", ["yaml", "yml"])
def test_real_yaml_keeps_pinned_scalar_types_and_document_ordinals(runner, extension):
    case = yaml_case(
        'city: ঢাকা\r\ncode: "007"\r\nwhen: 2026-04-23\r\n'
        'flag: yes\r\nliteral: "yes"\r\nitems: [null, false, 0]\r\n'
        "message: |-\r\n  first\r\n  ---\r\n  last\r\n---\r\nnull\r\n",
        {
            "city": "ঢাকা",
            "code": "007",
            "when": "2026-04-23",
            "flag": True,
            "literal": "yes",
            "items": [None, False, 0],
            "message": "first\n---\nlast",
        },
        None,
    )
    result = runner.run_yaml_fixture(*case, extension=extension)
    assert result.failure is None and result.score.route_match and result.score.order_match
    assert result.score.typed_path_counts == {"exact": 10}
    assert result.score.typed_exact_fraction == 1 and result.score.missing_document_indices == ()
    assert result.score.exact_document_text is None and result.score.field_byte_locations is None
    assert [dict(item.locator.coordinates) for item in result.reply.output.blocks] == [
        {"document_index": 0},
        {"document_index": 1},
    ]
    assert result.score.evidence_grade == "engineering_fixture" and not result.score.publishable


@windows_worker
def test_real_comment_only_and_explicit_null_are_distinct(runner):
    empty = runner.run_yaml_fixture(*yaml_case("# a comment\n"))
    null = runner.run_yaml_fixture(*yaml_case("null\n", None))
    assert (
        empty.score.route_match and empty.score.typed_score_unavailable_reason == "zero_denominator"
    )
    assert empty.score.document_outcomes == () and empty.score.typed_path_counts is None
    assert null.score.route_match and null.score.typed_path_counts == {"exact": 1}


@windows_worker
@pytest.mark.parametrize(
    "tail",
    ["id: 1\nid: 2\n", "value: !unregistered sample\n", "value: [1,\n", "data: !!binary SGk=\n"],
    ids=["duplicate", "unknown_tag", "malformed", "binary_tag"],
)
def test_real_invalid_second_document_is_a_generic_failure(runner, tail):
    good = runner.run_yaml_fixture(*yaml_case("status: ready\n", {"status": "ready"}))
    case = yaml_case("status: ready\n---\n" + tail, diagnostic=True)
    result = runner.run_yaml_fixture(*case)

    assert good.score.route_match
    assert result.failure.category == "worker_error"
    assert result.failure.detail.endswith("parser_worker_failed")
    assert result.reply is None and result.score.document_outcomes == ()
    assert result.score.expected_status == "rejection_diagnostic"
    assert result.score.observed_status == "failed" and not result.score.route_match
    assert result.score.typed_path_counts is None and result.score.typed_exact_fraction is None
    assert result.score.typed_score_unavailable_reason == "rejection_diagnostic"


@windows_worker
def test_real_alias_limits_with_same_source_bytes(runner):
    text = "items: &items [1, 2]\nfirst: *items\nsecond: *items\n"
    expected = {"items": [1, 2], "first": [1, 2], "second": [1, 2]}
    good = runner.run_yaml_fixture(
        *yaml_case(text, expected), limits=ParserLimits(max_yaml_aliases=2)
    )
    rejected = runner.run_yaml_fixture(
        *yaml_case(text, diagnostic=True), limits=ParserLimits(max_yaml_aliases=1)
    )
    assert good.source_sha256 == rejected.source_sha256
    assert good.score.route_match and good.score.typed_path_counts == {"exact": 6}
    assert rejected.failure.category == "worker_error" and rejected.reply is None
    assert not rejected.score.route_match and rejected.score.typed_path_counts is None


@windows_worker
@pytest.mark.parametrize("retained", [0, 1])
def test_real_output_caps_with_and_without_retained_documents(runner, retained):
    large = "x" * 16_384
    docs = [(f'value: "{large}"\n', {"value": large}), ("small: 1\n", {"small": 1})]
    if retained:
        docs.reverse()
    case = yaml_case("---\n".join(text for text, _ in docs), *(value for _, value in docs))
    capped = runner.run_yaml_fixture(*case, limits=ParserLimits(max_output_bytes=4096))
    normal = runner.run_yaml_fixture(*case)
    assert capped.failure is None and capped.score.observed_status == "partial"
    assert not capped.score.route_match and len(capped.reply.output.blocks) == retained
    assert capped.score.missing_document_indices == tuple(range(retained, 2))
    assert capped.score.typed_path_counts == (
        {"exact": 1, "missing": 1} if retained else {"missing": 2}
    )
    assert capped.score.typed_exact_fraction == retained / 2
    assert capped.score.typed_score_unavailable_reason is None
    assert capped.reply.output.warnings == ("adapter_output_byte_limit_reached",)
    assert not capped.reply.output.completeness[0].verifiable
    assert normal.source_sha256 == capped.source_sha256
    assert normal.score.route_match and normal.score.typed_path_counts == {"exact": 2}


def test_capped_document_penalizes_every_verified_typed_path(runner, monkeypatch):
    case = yaml_case(
        "1\n---\na/b: [null, false]\nempty: {}\n", 1, {"a/b": [None, False], "empty": {}}
    )
    reply = complete_reply(runner, [block(case, 0, 1)])
    from score_m6_yaml_fixture import YAML_CAP_WARNING

    ledger = CompletenessLedger(
        unit_name="adapter_output_blocks",
        expected=None,
        attempted=2,
        completed=1,
        skipped=1,
        failed=0,
        reasons=(YAML_CAP_WARNING,),
        verifiable=False,
    )
    reply = reply._replace(
        output=AdapterOutput(
            blocks=reply.output.blocks,
            completeness=(ledger,),
            warnings=(YAML_CAP_WARNING,),
            status="partial",
        )
    )
    monkeypatch.setattr(runner, "run_baseline_fixture_worker", lambda *a, **kw: (reply, None))
    score = runner.run_yaml_fixture(*case).score
    assert not score.route_match and score.missing_document_indices == (1,)
    assert score.typed_path_counts == {"exact": 1, "missing": 3}
    assert score.typed_exact_fraction == 0.25
    assert not score.document_outcomes[1].returned
    assert [field.pointer for field in score.document_outcomes[1].fields] == [
        "/a~1b/0",
        "/a~1b/1",
        "/empty",
    ]


@windows_worker
def test_real_json_detection_on_a_yaml_filename_gets_no_yaml_credit(runner):
    result = runner.run_yaml_fixture(*yaml_case('{"value": 1}\n', {"value": 1}))
    assert result.reply.detection.subtype == "json"
    assert result.failure.category == "invalid_reply" and not result.score.route_match
    assert result.score.typed_path_counts is None


@windows_worker
def test_real_yaml_timeout_reaps_worker_releases_slots_and_allows_retry(runner, monkeypatch):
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

    case = yaml_case("first: 1\n---\nsecond: 2\n", {"first": 1}, {"second": 2})
    with monkeypatch.context() as patch:
        patch.setattr(isolated, "create_worker_process", launch_stall)
        result = runner.run_yaml_fixture(*case, limits=ParserLimits(max_parser_seconds=3))

    assert result.failure.category == "timeout" and result.failure.deadline_phase == "exchange"
    assert len(exits) == 1 and exits[0] not in {None, 0}
    assert result.reply is None and not result.score.route_match
    assert result.score.typed_score_unavailable_reason == "timeout"
    assert result.score.missing_document_indices == (0, 1)
    with isolated.parser_capacity_slot(), isolated.parser_capacity_slot():
        with pytest.raises(ParserCapacityError), isolated.parser_capacity_slot():
            pytest.fail("a third slot was available")
    assert runner.run_yaml_fixture(*case).score.typed_path_counts == {"exact": 2}


def test_matched_paths_keep_mapping_identity_order_and_missing_null_separate(runner, monkeypatch):
    expected = {
        "label": "ঢাকা",
        "id": "007",
        "optional": None,
        "items": [False, 0],
        "nested": {"a": 1, "b": 2},
    }
    case = yaml_case(
        'label: ঢাকা\nid: "007"\noptional: null\nitems: [false, 0]\n'
        "nested: {a: 1, b: 2}\n---\nother: 1\n",
        expected,
        {"other": 1},
    )
    changed = {"items": [0, False], "id": 7, "label": "ঢাকা", "added": [1, 2]}
    reply = complete_reply(runner, [block(case, 1, {"other": 1}), block(case, 0, changed)])
    monkeypatch.setattr(runner, "run_baseline_fixture_worker", lambda *a, **kw: (reply, None))
    result = runner.run_yaml_fixture(*case)
    assert result.score.route_match and result.score.order_match is False
    assert result.score.typed_path_counts == {"exact": 2, "changed": 3, "missing": 2, "extra": 1}
    assert result.score.typed_exact_fraction == 0.25
    assert {
        (field.pointer, field.status) for field in result.score.document_outcomes[0].fields
    } == {
        ("/id", "type_mismatch"),
        ("/added", "extra"),
        ("/optional", "missing"),
        ("/items/0", "type_mismatch"),
        ("/items/1", "type_mismatch"),
        ("/nested", "missing"),
        ("/label", "match"),
    }


@pytest.mark.parametrize(
    "issue",
    [
        "wrong_digest",
        "bool_index",
        "duplicate",
        "out_of_bounds",
        "incomplete_ledger",
        "missing_value",
        "raw_document_text",
        "omitted_document_text",
        "bad_partial_ledger",
        "wrong_adapter",
    ],
)
def test_contradictory_worker_reply_is_invalid(runner, monkeypatch, issue):
    case = yaml_case("null\n---\n2\n", None, 2)
    first, second = block(case, 0, None), block(case, 1, 2)
    if issue == "wrong_digest":
        digest = ContentDigest(algorithm="sha256", value="0" * 64)
        first = first.model_copy(update={"source_digest": digest})
    elif issue == "bool_index":
        first = block(case, False, None)
    elif issue == "duplicate":
        second = first
    elif issue == "out_of_bounds":
        second = block(case, 2, 2)
    elif issue == "missing_value":
        first = ParseBlock.model_validate(first.model_dump(exclude={"value"}))
    elif issue == "raw_document_text":
        first = first.model_copy(update={"text": "fabricated YAML text"})
    elif issue == "omitted_document_text":
        first = ParseBlock.model_validate(first.model_dump(exclude={"text"}))
    reply = complete_reply(runner, [first, second])
    if issue == "incomplete_ledger":
        reply = reply._replace(output=reply.output.model_copy(update={"completeness": ()}))
    elif issue == "bad_partial_ledger":
        reply = reply._replace(output=reply.output.model_copy(update={"status": "partial"}))
    elif issue == "wrong_adapter":
        reply = reply._replace(adapter_version="unapproved")

    monkeypatch.setattr(runner, "run_baseline_fixture_worker", lambda *a, **kw: (reply, None))
    result = runner.run_yaml_fixture(*case)
    assert result.reply is reply and result.failure.category == "invalid_reply"
    assert result.score.observed_status == "failed" and not result.score.route_match
    assert result.score.typed_path_counts is None


@pytest.mark.parametrize(
    "issue",
    [
        "hash",
        "draft",
        "source_id",
        "split",
        "ordinal",
        "locator",
        "missing_value",
        "duplicate_unit_id",
        "duplicate_segment_id",
        "diagnostic_targets",
        "diagnostic_route",
        "extension",
        "bom",
    ],
)
def test_ineligible_yaml_case_fails_preflight(runner, monkeypatch, issue):
    data, source, reference = yaml_case("1\n---\n2\n", 1, 2)
    extension = "yaml"
    if issue == "hash":
        data = data.replace(b"1", b"3")
    elif issue == "draft":
        reference["annotation"]["status"] = "draft"
    elif issue == "source_id":
        reference["source"]["source_id"] = "other-source"
    elif issue == "split":
        reference["evaluation"]["split"] = "dev"
    elif issue == "ordinal":
        reference["units"][1]["ordinal"] = 2
    elif issue == "locator":
        reference["units"][1]["segments"][0]["locator"].update(
            {"scheme": "byte_offset", "start": 0}
        )
    elif issue == "missing_value":
        del reference["units"][1]["segments"][0]["expected_value"]
    elif issue == "duplicate_unit_id":
        reference["units"][1]["unit_id"] = reference["units"][0]["unit_id"]
        reference["units"][1]["segments"][0]["locator"].pop("unit_id")
    elif issue == "duplicate_segment_id":
        reference["units"][1]["segments"][0]["segment_id"] = reference["units"][0]["segments"][0][
            "segment_id"
        ]
    elif issue == "diagnostic_targets":
        _, _, diagnostic = yaml_case("1\n---\n2\n", diagnostic=True)
        reference["evaluation"] = diagnostic["evaluation"]
    elif issue == "diagnostic_route":
        reference["evaluation"]["expected_support_status"] = "unsupported"
        reference["units"].clear()
    elif issue == "extension":
        extension = "json"
    else:
        data = b"\xef\xbb\xbf" + data
        identity = {"sha256": hashlib.sha256(data).hexdigest(), "byte_length": len(data)}
        source.update(identity)
        reference["source"].update(identity)

    def should_not_launch(*_args, **_kwargs):
        pytest.fail("an ineligible YAML fixture reached the worker")

    monkeypatch.setattr(runner, "run_baseline_fixture_worker", should_not_launch)
    with pytest.raises(runner.ValidationError):
        runner.run_yaml_fixture(data, source, reference, extension=extension)


def test_worker_receives_only_bytes_neutral_metadata_and_limits(runner, monkeypatch):
    case = yaml_case("status: ready\n", {"status": "ready"})
    case[1]["source_locator_ref"] = "local-only/path"
    limits = ParserLimits(max_parser_seconds=10)
    reply = complete_reply(runner, [block(case, 0, {"status": "ready"})])

    def run(data, **kwargs):
        assert data == case[0]
        assert kwargs == {
            "filename": "fixture.yml",
            "media_type": "application/yaml",
            "limits": limits,
        }
        return reply, None

    monkeypatch.setattr(runner, "run_baseline_fixture_worker", run)
    assert runner.run_yaml_fixture(*case, extension="yml", limits=limits).score.route_match


def test_diagnostic_never_awards_credit_for_unexpected_content(runner, monkeypatch):
    case = yaml_case("status: ready\n", diagnostic=True)
    reply = complete_reply(runner, [block(case, 0, {"status": "ready"})])
    monkeypatch.setattr(runner, "run_baseline_fixture_worker", lambda *a, **kw: (reply, None))
    result = runner.run_yaml_fixture(*case)
    assert result.reply is reply and result.score.observed_status == "complete"
    assert not result.score.route_match and result.score.typed_path_counts is None
