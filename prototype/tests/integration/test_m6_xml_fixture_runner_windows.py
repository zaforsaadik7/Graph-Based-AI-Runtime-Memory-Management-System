"""Hand-checked XML scoring controls and real Windows worker evidence."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from memory_service.core.contracts import ContentDigest, Locator, ProcessingState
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
DECLARATION = '<?xml version="1.0" encoding="UTF-8"?>'
XML_NAMESPACE = "http://www.w3.org/XML/1998/namespace"
REPEAT_SOURCE = DECLARATION + '<r xmlns:m="urn:m6" m:id="007"><v>A</v><v>B</v></r>'


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2] / "scripts"))
    import run_m6_xml_fixture

    return run_m6_xml_fixture


def element(tag, *children, attrs=None, text=None, tail=None):
    return {
        "tag": tag,
        "attributes": attrs or {},
        "text": text,
        "tail": tail,
        "children": list(children),
    }


def repeated(*values):
    return element(
        "r", *(element("v", text=value) for value in values), attrs={"{urn:m6}id": "007"}
    )


def xml_case(text, expected=None, *, diagnostic=False, media_type="application/xml"):
    from score_m6_json_fixture import ENGINEERING_AUTHOR
    from score_m6_xml_fixture import XML_ENGINEERING_PROTOCOL, XML_REJECTION_DIAGNOSTIC

    data = text.encode("utf-8")
    identity = {
        "source_id": "isolated-xml-fixture",
        "sha256": hashlib.sha256(data).hexdigest(),
        "byte_length": len(data),
        "media_type": media_type,
        "input_family": "structured",
        "subtype": "xml",
        "lineage_group_id": "isolated-xml-fixture",
        "provenance": "synthetic",
        "rights_status": "approved",
    }
    source = {**identity, "split": "calibration", "inclusion_status": "included"}
    reference = {
        "schema_version": "m6-parser-reference.v1",
        "annotation_id": "isolated-xml-fixture-label",
        "case_id": source["source_id"],
        "source": identity,
        "evaluation": {
            "split": "calibration",
            "expected_support_status": "unsupported" if diagnostic else "supported",
            "route_contract_id": XML_REJECTION_DIAGNOSTIC if diagnostic else None,
        },
        "annotation": {
            "kind": "independent",
            "status": "frozen",
            "protocol_version": XML_ENGINEERING_PROTOCOL,
            "reviewer_id": ENGINEERING_AUTHOR,
            "created_at": "2026-12-08T00:00:00Z",
        },
        "units": []
        if diagnostic
        else [
            {
                "unit_id": "xml-file",
                "unit_type": "source",
                "ordinal": 0,
                "segments": [
                    {
                        "segment_id": "xml-tree",
                        "ordinal": 0,
                        "segment_type": "xml_tree",
                        "exact_text": text,
                        "expected_value": expected,
                        "verification_status": "verified",
                        "expected_route_status": "returned",
                        "locator": {
                            "scheme": "byte_offset",
                            "unit_id": "xml-file",
                            "start": 0,
                            "end": len(data),
                        },
                    }
                ],
            }
        ],
    }
    return data, source, reference


def complete_reply(runner, case, tree, *, text=None):
    data, source, _ = case
    block = ParseBlock(
        block_id="xml-file",
        kind="xml_document",
        text=data.decode() if text is None else text,
        value=tree,
        locator=Locator(kind="whole_source", coordinates={"byte_start": 0, "byte_end": len(data)}),
        source_digest=ContentDigest(algorithm="sha256", value=source["sha256"]),
        run_id="isolated-xml-worker",
        selector_version="m6-locator.v1",
        warnings=("locator_coarse:whole_xml_document",),
    )
    ledger = CompletenessLedger(
        unit_name="xml_document",
        expected=1,
        attempted=1,
        completed=1,
        skipped=0,
        failed=0,
        verifiable=True,
    )
    return runner.WorkerReply(
        Detection(family="structured", subtype="xml", supported=True, confidence=0.95),
        AdapterOutput(blocks=(block,), completeness=(ledger,), status="complete"),
        DeterministicAdapter.name,
        DeterministicAdapter.version,
    )


@windows_worker
@pytest.mark.parametrize("aliases", [False, True], ids=["original-prefixes", "prefix-aliases"])
def test_real_namespaces_attribute_positions_and_namespace_reset(runner, aliases):
    if aliases:
        text = (
            '<alt:root xmlns:alt="urn:m6/one" xmlns:q="urn:m6/two" xmlns="urn:m6/one"'
            ' xml:lang="bn" q:id="8" id="007"><item/><q:item/><item xmlns=""/></alt:root>'
        )
    else:
        text = (
            '<p:root xmlns="urn:m6/one" xmlns:p="urn:m6/one" xmlns:x="urn:m6/two"'
            ' id="007" x:id="8" xml:lang="bn"><item/><x:item/><item xmlns=""/></p:root>'
        )
    tree = element(
        "{urn:m6/one}root",
        element("{urn:m6/one}item"),
        element("{urn:m6/two}item"),
        element("item"),
        attrs={"id": "007", "{urn:m6/two}id": "8", f"{{{XML_NAMESPACE}}}lang": "bn"},
    )
    result = runner.run_xml_fixture(*xml_case(DECLARATION + text, tree))
    assert result.failure is None and result.score.route_match
    assert result.score.unit_counts == {"exact": 7}
    assert result.score.exact_unit_fraction == result.score.child_order_fraction == 1
    assert result.score.raw_text_match and result.score.document_locator_match
    assert result.score.element_byte_locations is None
    assert result.score.evidence_grade == "engineering_fixture" and not result.score.publishable


@windows_worker
def test_real_preserves_mixed_text_and_raw_spelling_separately(runner):
    text = (
        DECLARATION + '\r\n<p xml:space="preserve" label="a\tb&#x9;c" empty="">Keep \r\n'
        "<em>both &amp; &#x09A2;াকা<![CDATA[ <literal>]]></em> fragments.  </p>\r\n"
    )
    tree = element(
        "p",
        element("em", text="both & ঢাকা <literal>", tail=" fragments.  "),
        attrs={f"{{{XML_NAMESPACE}}}space": "preserve", "label": "a b\tc", "empty": ""},
        text="Keep \n",
    )
    result = runner.run_xml_fixture(*xml_case(text, tree))
    assert result.failure is None and result.score.route_match
    assert result.score.unit_counts == {"exact": 8}
    assert result.reply.output.blocks[0].text == text
    assert dict(result.reply.output.blocks[0].locator.coordinates) == {
        "byte_start": 0,
        "byte_end": len(text.encode("utf-8")),
    }
    assert result.score.raw_text_match and result.score.document_locator_match
    assert result.score.child_order_fraction is None


@windows_worker
def test_real_repeated_elements_and_qualified_attribute_are_all_observed(runner):
    result = runner.run_xml_fixture(*xml_case(REPEAT_SOURCE, repeated("A", "B")))
    assert result.failure is None and result.score.route_match
    assert result.score.unit_counts == {"exact": 6}
    assert result.score.child_order == ()


@pytest.mark.parametrize(
    ("expected", "observed", "counts", "changed_slots"),
    [
        (("A", "B"), ("B", "A"), {"exact": 4, "changed": 2}, (1, 2)),
        (("A", "B"), ("X", "A", "B"), {"exact": 4, "changed": 2, "extra": 2}, (1, 2)),
        (("A", "B", "C"), ("B", "C"), {"exact": 4, "changed": 2, "missing": 2}, (1, 2)),
    ],
    ids=["swap", "insert-first", "delete-first"],
)
def test_repeated_sibling_slots_do_not_realign_by_value(
    runner,
    monkeypatch,
    expected,
    observed,
    counts,
    changed_slots,
):
    children = "".join(f"<v>{value}</v>" for value in expected)
    text = DECLARATION + f'<r xmlns:m="urn:m6" m:id="007">{children}</r>'
    case = xml_case(text, repeated(*expected))
    reply = complete_reply(runner, case, repeated(*observed))
    monkeypatch.setattr(runner, "run_baseline_fixture_worker", lambda *a, **kw: (reply, None))
    score = runner.run_xml_fixture(*case).score

    assert score.unit_counts == counts and score.child_order_fraction is None
    assert (
        tuple(item.unit.path[-1][1] for item in score.units if item.status == "changed")
        == changed_slots
    )
    assert all(item.unit.kind == "text" for item in score.units if item.status == "changed")


def test_namespaces_key_units_and_order_surviving_children_independently(runner, monkeypatch):
    case = xml_case(
        DECLARATION + '<r xmlns:a="urn:a" xmlns:b="urn:b"><a:item/><b:item/><keep/></r>',
        element("r", element("{urn:a}item"), element("{urn:b}item"), element("keep")),
    )
    reply = complete_reply(
        runner,
        case,
        element(
            "r",
            element("keep"),
            element("{urn:c}item"),
            element("{urn:a}item"),
        ),
    )
    monkeypatch.setattr(runner, "run_baseline_fixture_worker", lambda *a, **kw: (reply, None))
    score = runner.run_xml_fixture(*case).score
    assert score.unit_counts == {"exact": 3, "missing": 1, "extra": 1}
    assert score.child_order_fraction == 0 and len(score.child_order) == 1
    assert {
        (item.unit.path[-1][0], item.status) for item in score.units if item.status != "exact"
    } == {
        (("urn:b", "item"), "missing"),
        (("urn:c", "item"), "extra"),
    }


def test_repeated_value_swap_and_distinct_child_order_are_independent(runner, monkeypatch):
    case = xml_case(
        DECLARATION + "<r><v>A</v><marker/><v>B</v></r>",
        element("r", element("v", text="A"), element("marker"), element("v", text="B")),
    )
    reply = complete_reply(
        runner,
        case,
        element("r", element("v", text="B"), element("v", text="A"), element("marker")),
    )
    monkeypatch.setattr(runner, "run_baseline_fixture_worker", lambda *a, **kw: (reply, None))
    score = runner.run_xml_fixture(*case).score
    assert score.unit_counts == {"exact": 4, "changed": 2}
    assert len(score.child_order) == 1 and score.child_order_fraction == 0


def test_order_denominator_counts_only_matched_parents_with_distinct_shared_children(
    runner,
    monkeypatch,
):
    case = xml_case(
        DECLARATION + "<r><a><x/><y/></a><b><x/><x/></b><c><x/><y/></c></r>",
        element(
            "r",
            element("a", element("x"), element("y")),
            element("b", element("x"), element("x")),
            element("c", element("x"), element("y")),
        ),
    )
    reply = complete_reply(
        runner,
        case,
        element(
            "r",
            element("a", element("y"), element("x")),
            element("b", element("x"), element("x")),
            element("c", element("x")),
        ),
    )
    monkeypatch.setattr(runner, "run_baseline_fixture_worker", lambda *a, **kw: (reply, None))
    score = runner.run_xml_fixture(*case).score
    assert score.unit_counts == {"exact": 9, "missing": 1}
    assert {(order.parent[-1][0][1], order.matches) for order in score.child_order} == {
        ("r", True),
        ("a", False),
    }
    assert score.child_order_fraction == 0.5


def test_moving_tail_is_visible_even_when_flattened_text_is_unchanged(runner, monkeypatch):
    case = xml_case(
        DECLARATION + "<p>Keep <em>both</em> fragments.</p>",
        element("p", element("em", text="both", tail=" fragments."), text="Keep "),
    )
    reply = complete_reply(
        runner,
        case,
        element(
            "p",
            element("em", text="both fragments."),
            text="Keep ",
        ),
    )
    monkeypatch.setattr(runner, "run_baseline_fixture_worker", lambda *a, **kw: (reply, None))
    score = runner.run_xml_fixture(*case).score
    assert score.unit_counts == {"exact": 3, "changed": 1, "missing": 1}
    assert score.document_locator_match and score.raw_text_match
    assert {(item.unit.kind, item.status) for item in score.units if item.status != "exact"} == {
        ("text", "changed"),
        ("tail", "missing"),
    }


def test_changed_raw_text_does_not_change_matching_tree_units(runner, monkeypatch):
    case = xml_case(REPEAT_SOURCE, repeated("A", "B"))
    reply = complete_reply(
        runner, case, repeated("A", "B"), text=REPEAT_SOURCE.replace("m6", "changed")
    )
    monkeypatch.setattr(runner, "run_baseline_fixture_worker", lambda *a, **kw: (reply, None))
    score = runner.run_xml_fixture(*case).score
    assert score.unit_counts == {"exact": 6}
    assert score.document_locator_match and not score.raw_text_match


@windows_worker
@pytest.mark.parametrize(
    "markup",
    ["<r><part></r>", '<!DOCTYPE r [<!ENTITY note "local fixture">]><r>&note;</r>'],
    ids=["malformed", "entity-declaration"],
)
def test_real_malformed_and_entity_inputs_are_generic_diagnostics(runner, markup):
    result = runner.run_xml_fixture(*xml_case(DECLARATION + markup, diagnostic=True))
    assert result.failure.category == "worker_error"
    assert result.failure.detail.endswith("parser_worker_failed")
    assert result.reply is None and result.score.observed_status == "failed"
    assert not result.score.route_match and result.score.exact_unit_fraction is None
    assert result.score.typed_score_unavailable_reason == "rejection_diagnostic"


@windows_worker
def test_real_suffix_routes_declarationless_self_closing_xml(runner):
    result = runner.run_xml_fixture(*xml_case("<r/>", element("r"), media_type="text/xml"))
    assert result.failure is None and result.reply.detection.subtype == "xml"
    assert result.score.route_match and result.score.unit_counts == {"exact": 1}


@windows_worker
def test_real_json_detected_despite_xml_filename_gets_no_xml_credit(runner):
    result = runner.run_xml_fixture(*xml_case('{"value": 1}', diagnostic=True))
    assert result.reply.detection.subtype == "json"
    assert result.failure.category == "invalid_reply" and not result.score.route_match
    assert result.score.unit_counts is None


@windows_worker
def test_real_xml_cap_returns_no_tree_and_counts_expected_units_missing(runner):
    long = "x" * 16_384
    case = xml_case(
        DECLARATION + f'<r id="1"><v>{long}</v></r>',
        element("r", element("v", text=long), attrs={"id": "1"}),
    )
    limited = runner.run_xml_fixture(*case, limits=ParserLimits(max_output_bytes=4096))
    normal = runner.run_xml_fixture(*case)
    assert limited.failure is None and limited.score.observed_status == "partial"
    assert (
        limited.reply.output.status == ProcessingState.PARTIAL and limited.reply.output.blocks == ()
    )
    assert limited.reply.output.warnings == ("adapter_output_byte_limit_reached",)
    assert limited.score.unit_counts == {"missing": 4} and limited.score.exact_unit_fraction == 0
    assert not limited.score.route_match and limited.score.document_locator_match is None
    assert normal.source_sha256 == limited.source_sha256
    assert normal.score.route_match and normal.score.unit_counts == {"exact": 4}


@windows_worker
def test_real_xml_timeout_reaps_worker_releases_slots_and_allows_retry(runner, monkeypatch):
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

    case = xml_case(REPEAT_SOURCE, repeated("A", "B"))
    with monkeypatch.context() as patch:
        patch.setattr(isolated, "create_worker_process", launch_stall)
        result = runner.run_xml_fixture(*case, limits=ParserLimits(max_parser_seconds=3))

    assert result.failure.category == "timeout" and result.failure.deadline_phase == "exchange"
    assert len(exits) == 1 and exits[0] not in {None, 0}
    assert result.reply is None and result.score.observed_status == "timeout"
    assert not result.score.route_match and result.score.unit_counts is None
    with isolated.parser_capacity_slot(), isolated.parser_capacity_slot():
        with pytest.raises(ParserCapacityError), isolated.parser_capacity_slot():
            pytest.fail("a third slot was available")
    retry = runner.run_xml_fixture(*case)
    assert retry.score.route_match and retry.score.unit_counts == {"exact": 6}


@pytest.mark.parametrize(
    "issue",
    [
        "wrong_digest",
        "locator_span",
        "malformed_tree",
        "prefixed_name",
        "invalid_attribute_type",
        "tail_on_root",
        "missing_value",
        "duplicate_blocks",
        "empty_complete",
        "bad_ledger",
        "partial_with_tree",
        "wrong_identity",
    ],
)
def test_forged_or_contradictory_reply_cannot_earn_credit(runner, monkeypatch, issue):
    case = xml_case(REPEAT_SOURCE, repeated("A", "B"))
    reply = complete_reply(runner, case, repeated("A", "B"))
    (block,) = reply.output.blocks
    if issue == "wrong_digest":
        block = block.model_copy(
            update={
                "source_digest": ContentDigest(algorithm="sha256", value="0" * 64),
            }
        )
    elif issue == "locator_span":
        block = block.model_copy(
            update={
                "locator": Locator(
                    kind="whole_source",
                    coordinates={"byte_start": 0, "byte_end": len(case[0]) - 1},
                ),
            }
        )
    elif issue in {"malformed_tree", "prefixed_name", "invalid_attribute_type", "tail_on_root"}:
        value = repeated("A", "B")
        changes = {
            "malformed_tree": {"children": "not a list"},
            "prefixed_name": {"tag": "p:r"},
            "invalid_attribute_type": {"attributes": {"id": 7}},
            "tail_on_root": {"tail": "extra"},
        }
        value.update(changes[issue])
        block = block.model_copy(update={"value": value})
    elif issue == "missing_value":
        block = ParseBlock.model_validate(block.model_dump(exclude={"value"}))
    blocks = (block,)
    if issue == "duplicate_blocks":
        blocks = (block, block)
    elif issue == "empty_complete":
        blocks = ()
    reply = reply._replace(output=reply.output.model_copy(update={"blocks": blocks}))
    if issue == "bad_ledger":
        reply = reply._replace(output=reply.output.model_copy(update={"completeness": ()}))
    elif issue == "partial_with_tree":
        reply = reply._replace(
            output=reply.output.model_copy(update={"status": ProcessingState.PARTIAL})
        )
    elif issue == "wrong_identity":
        reply = reply._replace(adapter_version="unapproved")
    monkeypatch.setattr(runner, "run_baseline_fixture_worker", lambda *a, **kw: (reply, None))
    result = runner.run_xml_fixture(*case)
    assert result.reply is reply and result.failure.category == "invalid_reply"
    assert not result.score.route_match and result.score.unit_counts is None


@pytest.mark.parametrize(
    "issue",
    [
        "hash",
        "draft",
        "source_id",
        "split",
        "locator",
        "source_text",
        "invalid_tree",
        "missing_target",
        "diagnostic_targets",
        "diagnostic_id",
        "bom",
        "non_utf8_declaration",
    ],
)
def test_invalid_reference_stops_before_worker_launch(runner, monkeypatch, issue):
    data, source, reference = xml_case(REPEAT_SOURCE, repeated("A", "B"))
    segment = reference["units"][0]["segments"][0]
    if issue == "hash":
        data = data.replace(b"<v>A</v>", b"<v>C</v>")
    elif issue == "draft":
        reference["annotation"]["status"] = "draft"
    elif issue == "source_id":
        reference["source"]["source_id"] = "other-source"
    elif issue == "split":
        reference["evaluation"]["split"] = "dev"
    elif issue == "locator":
        segment["locator"]["end"] -= 1
    elif issue == "source_text":
        segment["exact_text"] += "\n"
    elif issue == "invalid_tree":
        segment["expected_value"]["tail"] = "invalid root tail"
    elif issue == "missing_target":
        del segment["expected_value"]
    elif issue == "diagnostic_targets":
        reference["evaluation"] = xml_case(REPEAT_SOURCE, diagnostic=True)[2]["evaluation"]
    elif issue == "diagnostic_id":
        reference["evaluation"]["expected_support_status"] = "unsupported"
        reference["units"].clear()
    else:
        data = (
            b"\xef\xbb\xbf" + data
            if issue == "bom"
            else data.replace(b'encoding="UTF-8"', b'encoding="ISO-8859-1"')
        )
        identity = {"byte_length": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        source.update(identity)
        reference["source"].update(identity)
        segment["locator"]["end"] = len(data)
        segment["exact_text"] = data.decode("utf-8")
    monkeypatch.setattr(
        runner,
        "run_baseline_fixture_worker",
        lambda *a, **kw: pytest.fail(
            "ineligible XML fixture reached the worker",
        ),
    )
    with pytest.raises(runner.ValidationError):
        runner.run_xml_fixture(data, source, reference)


def test_runner_only_sends_neutral_metadata_and_source_bytes(runner, monkeypatch):
    case = xml_case(REPEAT_SOURCE, repeated("A", "B"))
    case[1]["source_locator_ref"] = "local-only/path"
    reply = complete_reply(runner, case, repeated("A", "B"))
    limits = ParserLimits(max_parser_seconds=10)

    def run(data, **kwargs):
        assert data == case[0]
        assert kwargs == {
            "filename": "fixture.xml",
            "media_type": "application/xml",
            "limits": limits,
        }
        return reply, None

    monkeypatch.setattr(runner, "run_baseline_fixture_worker", run)
    assert runner.run_xml_fixture(*case, limits=limits).score.route_match
