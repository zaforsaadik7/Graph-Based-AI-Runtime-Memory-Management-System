"""Hand-checked saved HTML and live Windows parser behavior."""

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

WINDOWS = pytest.mark.skipif(os.name != "nt", reason="requires the Windows AppContainer")
FIXTURES = Path(__file__).parents[1] / "fixtures" / "m6_html_snapshots"
CAP = "adapter_output_byte_limit_reached"
COARSE = "locator_coarse:html_text_transform"
FULL_TEXT = (
    "Harbor Desk FIRST-ROW ঢাকা & port desk STAMP-042 "
    "Reply with READY for the display test. STAMP-042 Desk guide"
)
FULL_ORDER = ("FIRST-ROW", "STAMP-042", "Reply with READY", "STAMP-042", "Desk guide")
FULL_EXCLUDES = ("STYLE-SENTINEL", "TEMPLATE-SENTINEL", "SCRIPT-SENTINEL", "NOSCRIPT-SENTINEL")
SNIPPET_TEXT = "Search capture & only this excerpt Open full notice"


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2] / "scripts"))
    import run_m6_html_fixture

    return run_m6_html_fixture


def html_case(name, data, subtype, title, body, *, order=(), excluded=(), size=None, digest=None):
    from score_m6_html_fixture import HTML_PROTOCOL
    from score_m6_json_fixture import ENGINEERING_AUTHOR

    identity = {
        "source_id": name,
        "sha256": digest or hashlib.sha256(data).hexdigest(),
        "byte_length": len(data) if size is None else size,
        "media_type": "text/html",
        "input_family": "web_email",
        "subtype": subtype,
        "lineage_group_id": "html-snapshot-engineering",
        "provenance": "synthetic",
        "rights_status": "approved",
    }
    locator = {"scheme": "byte_offset", "start": 0, "end": len(data), "unit_id": "saved-html"}
    segments = [
        {
            "segment_id": kind,
            "segment_type": kind,
            "ordinal": index,
            "expected_value": value,
            "locator": dict(locator),
            "verification_status": "verified",
            "expected_route_status": "returned",
        }
        for index, (kind, value) in enumerate((("html_title", title), ("html_document_text", body)))
    ]
    segments[1]["structure"] = {"order_markers": list(order), "excluded_markers": list(excluded)}
    reference = {
        "schema_version": "m6-parser-reference.v1",
        "annotation_id": f"hand-checked-{name}",
        "case_id": name,
        "source": identity,
        "evaluation": {
            "split": "calibration",
            "expected_support_status": "supported",
            "route_contract_id": subtype,
        },
        "annotation": {
            "kind": "independent",
            "status": "frozen",
            "protocol_version": HTML_PROTOCOL,
            "reviewer_id": ENGINEERING_AUTHOR,
            "created_at": "2026-12-09T00:00:00Z",
        },
        "units": [
            {"unit_id": "saved-html", "unit_type": "source", "ordinal": 0, "segments": segments}
        ],
    }
    return data, {**identity, "split": "calibration", "inclusion_status": "included"}, reference


def saved_case(name="full-page"):
    data = (FIXTURES / f"{name}.html").read_bytes()
    if name == "full-page":
        return html_case(
            name,
            data,
            "saved_html_page",
            "Harbor Desk",
            FULL_TEXT,
            order=FULL_ORDER,
            excluded=FULL_EXCLUDES,
            size=641,
            digest="be16cb84817e549ed4f4e05a696391c08830cd6d6e7d5a5ff774a5b8c3a4fae1",
        )
    if name == "hidden-page":
        return html_case(
            name,
            data,
            "saved_html_page",
            "Gate Hours",
            "Gate Hours GATE-FIRST GATE-LAST",
            order=("GATE-FIRST", "GATE-LAST"),
            excluded=("HIDDEN-SENTINEL",),
            size=160,
            digest="6c589464c5a2fb9395893b635e4a8e2fb9db825a4a0e18eaca7b568e1c3cd156",
        )
    assert name == "saved-snippet"
    return html_case(
        name,
        data,
        "saved_html_snippet",
        None,
        SNIPPET_TEXT,
        order=("Search capture", "Open full notice"),
        excluded=("LINKED-PAGE-SENTINEL",),
        size=169,
        digest="582f4ef37c6877949ab2319ace860e76da38c29d1d0b8332288104b5fdcd9a8c",
    )


def html_reply(runner, case, *, title="Harbor Desk", text=FULL_TEXT):
    block = ParseBlock(
        block_id="adapter-block-0",
        kind="html_visible_text",
        text=text,
        value={"title": title, "visible_text": text},
        locator=Locator(
            kind="whole_source",
            coordinates={"byte_start": 0, "byte_end": len(case[0])},
            original_label="whole HTML source; transformed text maps to document only",
        ),
        source_digest=ContentDigest(algorithm="sha256", value=case[1]["sha256"]),
        run_id="m6-isolated-worker",
        selector_version="m6-locator.v1",
        warnings=(COARSE,),
    )
    ledger = CompletenessLedger(
        unit_name="html_document",
        expected=1,
        attempted=1,
        completed=1,
        skipped=0,
        failed=0,
        verifiable=True,
    )
    return runner.WorkerReply(
        Detection(family="web_email", subtype="html", confidence=1, supported=True),
        AdapterOutput(status=ProcessingState.COMPLETE, blocks=(block,), completeness=(ledger,)),
        DeterministicAdapter.name,
        DeterministicAdapter.version,
    )


def install_reply(runner, monkeypatch, case, reply):
    def worker(data, *, filename, media_type, limits):
        assert data is case[0] and filename == "fixture.html" and media_type == "text/html"
        assert isinstance(limits, ParserLimits)
        return reply, None

    monkeypatch.setattr(runner, "run_baseline_fixture_worker", worker)


@WINDOWS
@pytest.mark.parametrize(
    ("name", "scope", "fraction", "unexpected"),
    [
        ("full-page", "page", 1, ()),
        ("saved-snippet", "snippet", 1, ()),
        ("hidden-page", "page", 1 / 2, ("HIDDEN-SENTINEL",)),
    ],
)
def test_live_saved_html_title_text_order_and_scope(runner, name, scope, fraction, unexpected):
    case = saved_case(name)
    result = runner.run_html_fixture(*case)
    assert result.failure is None, result.failure
    score = result.score
    assert score.scope == scope and score.observed_status == "complete" and not score.publishable
    assert score.title == "exact" and score.document_text == (
        "exact" if fraction == 1 else "changed"
    )
    assert score.exact_unit_fraction == fraction and score.unexpected_markers == unexpected
    assert score.locator_match and score.order_match
    (block,) = result.reply.output.blocks
    assert block.source_digest.value == result.source_sha256 == case[1]["sha256"]
    assert block.locator.coordinates["byte_end"] == len(case[0])
    assert set(block.value) == {"title", "visible_text"} and "example.invalid" not in block.text
    if name == "full-page":
        assert block.text.count("STAMP-042") == 2 and "Reply with READY" in block.text
        assert "ঢাকা & port desk" in block.text and "CAPTURE-071" not in block.text
        assert block.locator.coordinates["byte_end"] > len(case[0].decode("utf-8"))
    elif name == "saved-snippet":
        assert block.value["title"] is None and "Open full notice" in block.text
        assert "FIRST-ROW" not in block.text


@WINDOWS
def test_live_title_entity_difference_stays_visible(runner):
    case = html_case(
        "entity-title",
        b"<html><head><title>Sea &amp; Sky</title></head><body>Open</body></html>",
        "saved_html_page",
        "Sea & Sky",
        "Sea & Sky Open",
    )
    result = runner.run_html_fixture(*case)
    assert result.failure is None
    assert result.score.title == "changed" and result.score.document_text == "exact"
    assert result.score.exact_unit_fraction == 1 / 2


@WINDOWS
def test_live_non_html_route_has_no_content_score(runner):
    result = runner.run_html_fixture(
        *html_case("mismatch", b'{"a": 12}', "saved_html_page", None, "")
    )
    assert result.failure is None and result.reply.detection.subtype == "json"
    assert (
        result.score.observed_status == "other_route" and result.score.exact_unit_fraction is None
    )


@WINDOWS
def test_live_cap_wire_failure_and_same_bytes_retry(runner):
    body = "repeatable saved text " * 250
    case = html_case(
        "long-page",
        f"<html><title>Long</title><p>{body}</p></html>".encode(),
        "saved_html_page",
        "Long",
        "Long " + body,
    )
    capped = runner.run_html_fixture(*case, limits=ParserLimits(max_output_bytes=1024))
    assert capped.failure is None, capped.failure
    assert capped.score.observed_status == "output_cap" and capped.reply.output.warnings == (CAP,)
    assert not capped.reply.output.blocks
    assert capped.score.title == capped.score.document_text == "missing"
    assert capped.score.exact_unit_fraction == 0 and capped.score.locator_match is None
    wire = runner.run_html_fixture(*case, limits=ParserLimits(max_output_bytes=384))
    assert wire.failure.category == "worker_error" and wire.score.observed_status == "wire_failure"
    assert wire.reply is None and wire.score.exact_unit_fraction is None
    retry = runner.run_html_fixture(*case)
    assert (
        retry.failure is None and retry.source_sha256 == wire.source_sha256 == capped.source_sha256
    )
    assert retry.score.exact_unit_fraction == 1


@WINDOWS
def test_real_html_timeout_reaps_worker_frees_slots_and_retries(runner, monkeypatch):
    isolated._get_profile(isolated._resolve_worker_runtime(BASELINE_RUNTIME_ID))
    launch_real = isolated.create_worker_process
    terminated, reaped = set(), []

    class ObservedWorker:
        def __init__(self, worker):
            self.worker = worker

        def __getattr__(self, name):
            return getattr(self.worker, name)

        def terminate(self):
            self.worker.terminate()
            terminated.add(self.worker.process_id)

        def close(self):
            try:
                if self.worker.wait(0) and self.worker.exit_code() != 0:
                    reaped.append(self.worker.process_id)
            finally:
                self.worker.close()

    def launch_stall(**kwargs):
        kwargs["arguments"] = (*kwargs["arguments"][:-1], "import time; time.sleep(15)")
        return ObservedWorker(launch_real(**kwargs))

    case = saved_case()
    with monkeypatch.context() as patch:
        patch.setattr(isolated, "create_worker_process", launch_stall)
        result = runner.run_html_fixture(*case, limits=ParserLimits(max_parser_seconds=3))
    assert result.failure.category == "timeout" and result.failure.deadline_phase == "exchange"
    assert len(reaped) == 1 and terminated == {reaped[0]}
    assert result.reply is None and result.score.observed_status == "timeout"
    assert result.score.exact_unit_fraction is None
    with isolated.parser_capacity_slot(), isolated.parser_capacity_slot():
        with pytest.raises(ParserCapacityError), isolated.parser_capacity_slot():
            pytest.fail("a third slot was available")
    retry = runner.run_html_fixture(*case)
    assert retry.failure is None and retry.source_sha256 == result.source_sha256
    assert retry.score.exact_unit_fraction == 1


@pytest.mark.parametrize("fault", ["reordered", "duplicate", "linked_text", "whitespace"])
def test_hand_checked_order_duplication_and_extra_text(runner, monkeypatch, fault):
    case = saved_case("saved-snippet" if fault == "linked_text" else "full-page")
    title = None if fault == "linked_text" else "Harbor Desk"
    text = {
        "reordered": FULL_TEXT.replace("FIRST-ROW", "").strip() + " FIRST-ROW",
        "duplicate": FULL_TEXT + " STAMP-042",
        "linked_text": SNIPPET_TEXT + " LINKED-PAGE-SENTINEL",
        "whitespace": FULL_TEXT.replace(" ", "\n\t"),
    }[fault]
    install_reply(runner, monkeypatch, case, html_reply(runner, case, title=title, text=text))
    result = runner.run_html_fixture(*case)
    assert result.failure is None and result.score.locator_match
    assert result.score.title == "exact" and result.score.exact_unit_fraction == (
        1 if fault == "whitespace" else 1 / 2
    )
    assert result.score.order_match is (fault in {"whitespace", "linked_text"})
    assert result.score.unexpected_markers == (
        ("LINKED-PAGE-SENTINEL",) if fault == "linked_text" else ()
    )


@pytest.mark.parametrize(
    "fault",
    [
        "digest",
        "locator",
        "boolean_offset",
        "conflicting_text",
        "structured_link_claim",
        "false_complete",
        "default_cap",
        "cap_too_small",
        "partial_with_block",
    ],
)
def test_untrusted_html_reply_gets_no_score(runner, monkeypatch, fault):
    case = saved_case()
    reply = html_reply(runner, case)
    (block,) = reply.output.blocks
    limits = ParserLimits()
    if fault in {"false_complete", "partial_with_block"}:
        output = reply.output.model_copy(
            update={"blocks": ()}
            if fault == "false_complete"
            else {"status": ProcessingState.PARTIAL}
        )
    elif fault in {"default_cap", "cap_too_small"}:
        if fault == "cap_too_small":
            limits = ParserLimits(max_output_bytes=384)
        cap = CompletenessLedger(
            unit_name="adapter_output_blocks",
            expected=None,
            attempted=1,
            completed=0,
            skipped=1,
            failed=0,
            reasons=(CAP,),
            verifiable=False,
        )
        output = AdapterOutput(status=ProcessingState.PARTIAL, warnings=(CAP,), completeness=(cap,))
    else:
        coords = dict(block.locator.coordinates)
        if fault == "locator":
            coords["byte_end"] = len(case[0]) - 1
        else:
            coords["byte_start"] = False
        updates = {
            "digest": {"source_digest": ContentDigest(algorithm="sha256", value="0" * 64)},
            "locator": {"locator": block.locator.model_copy(update={"coordinates": coords})},
            "boolean_offset": {"locator": block.locator.model_copy(update={"coordinates": coords})},
            "conflicting_text": {"text": "different text"},
            "structured_link_claim": {"value": {**block.value, "links": ["invented title"]}},
        }
        output = reply.output.model_copy(
            update={"blocks": (block.model_copy(update=updates[fault]),)}
        )
    install_reply(runner, monkeypatch, case, reply._replace(output=output))
    result = runner.run_html_fixture(*case, limits=limits)
    assert result.failure.category == result.score.observed_status == "invalid_reply"
    assert result.score.exact_unit_fraction is None and result.score.locator_match is None


@pytest.mark.parametrize("fault", ["bytes", "draft", "scope", "span", "marker"])
def test_invalid_reference_stops_before_launch(runner, monkeypatch, fault):
    data, source, reference = saved_case()
    segments = reference["units"][0]["segments"]
    if fault == "bytes":
        data = data.replace(b"FIRST-ROW", b"OTHER-ROW")
    elif fault == "draft":
        reference["annotation"]["status"] = "draft"
    elif fault == "scope":
        reference["evaluation"]["route_contract_id"] = "saved_html_snippet"
    elif fault == "span":
        segments[0]["locator"]["end"] -= 1
    else:
        segments[1]["structure"]["excluded_markers"].append("FIRST-ROW")
    monkeypatch.setattr(
        runner, "run_baseline_fixture_worker", lambda *a, **kw: pytest.fail("worker launched")
    )
    with pytest.raises(runner.ValidationError):
        runner.run_html_fixture(data, source, reference)
