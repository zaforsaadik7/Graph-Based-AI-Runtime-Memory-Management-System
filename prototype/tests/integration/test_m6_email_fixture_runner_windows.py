"""Static email evidence, cap, and timeout controls for the Windows worker."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from memory_service.core.contracts import ContentDigest, ProcessingState
from memory_service.core.parsing import isolated
from memory_service.core.parsing.isolated import ParserCapacityError
from memory_service.core.parsing.models import ParserLimits
from memory_service.core.parsing.windows_launcher import BASELINE_RUNTIME_ID

WINDOWS = pytest.mark.skipif(os.name != "nt", reason="requires the Windows AppContainer")
FIXTURES = Path(__file__).parents[1] / "fixtures" / "m6_static_email"
MINA = "Mina Das <mina@desk.example.invalid>"
NOE = "Noé Silva <noe@desk.example.invalid>"
REPLY_BODY = (
    "Correction: desk D-07 is pending verification.\n"
    "The attached CSV lists the provisional setting.\n\n"
    "On 9 December, Noé Silva wrote:\n"
    "> Desk D-07 was marked ready.\n"
    ">> The earlier note said ready.\n"
)


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2] / "scripts"))
    import run_m6_email_fixture

    return run_m6_email_fixture


def body(index, text, sections=()):
    return (
        "email_body_part",
        text,
        {
            "part_index": index,
            "content_type": "text/plain",
            "sections": list(sections),
        },
    )


def attachment(index, filename, size, media="application/octet-stream"):
    return (
        "email_attachment_inventory",
        {"filename": filename, "byte_length": size},
        {
            "part_index": index,
            "content_type": media,
        },
    )


def email_case(name, data, fields, parts, size, digest, *, thread=None):
    from score_m6_email_fixture import EMAIL_PROTOCOL, EMAIL_SUBTYPE, HEADER_KEYS
    from score_m6_json_fixture import ENGINEERING_AUTHOR

    identity = {
        "source_id": name,
        "sha256": digest,
        "byte_length": size,
        "media_type": "message/rfc822",
        "input_family": "web_email",
        "subtype": EMAIL_SUBTYPE,
        "lineage_group_id": "desk-email-fixture",
        "provenance": "synthetic",
        "rights_status": "approved",
    }
    locator = {"scheme": "source_order", "unit_id": "email-document"}
    header = (
        "email_headers",
        dict(zip(HEADER_KEYS, fields, strict=True)),
        {"thread_headers": thread or {}},
    )
    segments = [
        {
            "segment_id": f"segment-{position}",
            "segment_type": kind,
            "ordinal": position,
            "expected_value": value,
            "structure": details,
            "locator": dict(locator),
            "verification_status": "verified",
            "expected_route_status": "omitted_by_contract"
            if kind in {"email_decode_failed", "email_unparsed_part"}
            else "returned",
        }
        for position, (kind, value, details) in enumerate((header, *parts))
    ]
    reference = {
        "schema_version": "m6-parser-reference.v1",
        "annotation_id": f"checked-{name}",
        "case_id": name,
        "source": identity,
        "evaluation": {"split": "calibration", "expected_support_status": "supported"},
        "annotation": {
            "kind": "independent",
            "status": "frozen",
            "protocol_version": EMAIL_PROTOCOL,
            "reviewer_id": ENGINEERING_AUTHOR,
            "created_at": "2026-12-09T00:00:00Z",
        },
        "units": [
            {"unit_id": "email-document", "unit_type": "source", "ordinal": 0, "segments": segments}
        ],
    }
    return data, {**identity, "split": "calibration", "inclusion_status": "included"}, reference


def saved_case(name):
    data = (FIXTURES / f"{name}.eml").read_bytes()
    if name == "original":
        return email_case(
            name,
            data,
            (
                NOE,
                MINA,
                "",
                "Wed, 09 Dec 2026 09:00:00 +0600",
                "Desk D-07 status",
                "<desk-01@desk.example.invalid>",
            ),
            [body(0, "Desk D-07 was marked ready.\n")],
            295,
            "9743eceae68efd1667dadaf628c2fcdf43c7520523508db30379adf23199ddac",
        )
    if name == "reply":
        return email_case(
            name,
            data,
            (
                MINA,
                NOE,
                "",
                "Wed, 09 Dec 2026 10:05:00 +0600",
                "Re: Desk D-07 status",
                "<desk-02@desk.example.invalid>",
            ),
            [
                body(
                    1,
                    REPLY_BODY,
                    (
                        {"role": "reply", "start": 0, "end": 2},
                        {"role": "attribution", "start": 3, "end": 4},
                        {"role": "quote", "start": 4, "end": 6},
                    ),
                ),
                attachment(2, "réglage.csv", 19, "text/csv"),
            ],
            866,
            "656cef9ae77682924fb04ea54ee3bf72dc8258daff39d8bc00d79ca85429be87",
            thread={
                "in_reply_to": "<desk-01@desk.example.invalid>",
                "references": "<desk-01@desk.example.invalid>",
            },
        )
    assert name == "multipart"
    return email_case(
        name,
        data,
        (
            MINA,
            "Noe Silva <noe@desk.example.invalid>",
            "",
            "Wed, 09 Dec 2026 11:00:00 +0600",
            "Desk evidence bundle",
            "<desk-03@desk.example.invalid>",
        ),
        [
            body(2, "Readable message part.\n"),
            ("email_decode_failed", None, {"part_index": 3, "content_type": "text/plain"}),
            attachment(4, "reading.bin", 3),
            attachment(5, "reading.bin", 5),
            (
                "email_unparsed_part",
                None,
                {"part_index": 6, "content_type": "application/octet-stream"},
            ),
        ],
        889,
        "48c7602146ccf8d43726262a22569d17029ea15ac5e7776b93ed9c99d411b85e",
    )


@WINDOWS
def test_real_original_and_reply_keep_text_and_list_attachment(runner):
    original_case, reply_case = saved_case("original"), saved_case("reply")
    original, reply = (
        runner.run_email_fixture(*original_case),
        runner.run_email_fixture(*reply_case),
    )
    assert original.failure is None and reply.failure is None, (original.failure, reply.failure)
    assert original.score.observed_status == "complete" and reply.score.observed_status == "partial"
    assert original.score.reference_units == 7 and reply.score.reference_units == 8
    assert original.score.exact_unit_fraction == reply.score.exact_unit_fraction == 1
    assert original.source_sha256 != reply.source_sha256 and not reply.score.publishable
    assert reply.score.thread_headers_unavailable == ("in_reply_to", "references")
    assert not reply.score.structured_quote_attribution
    assert [(s.role, s.status) for s in reply.score.sections] == [
        ("reply", "exact"),
        ("attribution", "exact"),
        ("quote", "exact"),
    ]
    headers, message, inventory = reply.reply.output.blocks
    assert original.reply.output.blocks[0].value["from"] == headers.value["to"] == NOE
    assert b"\nCc:" not in original_case[0] and b"\nCc:\n" in reply_case[0]
    assert original.reply.output.blocks[0].value["cc"] == headers.value["cc"] == ""
    assert (
        not original.score.header_presence_available and not reply.score.header_presence_available
    )
    assert message.text == REPLY_BODY and "code,value" not in message.text
    assert inventory.value == {
        "filename": "réglage.csv",
        "content_type": "text/csv",
        "byte_length": 19,
        "part_index": 2,
        "parsed": False,
    }
    assert inventory.text is None
    assert all(
        block.source_digest.value == reply.source_sha256 for block in reply.reply.output.blocks
    )


@WINDOWS
def test_nested_multipart_keeps_readable_sibling_and_repeated_filenames(runner):
    result = runner.run_email_fixture(*saved_case("multipart"))
    assert result.failure is None, result.failure
    assert result.score.observed_status == "partial" and result.score.reference_units == 9
    assert result.score.exact_unit_fraction == 1
    assert result.reply.output.warnings == (
        "locator_coarse:email_mime_parts",
        "email_part_decode_failed:3",
        "email_nontext_part_not_parsed:6",
    )
    (ledger,) = result.reply.output.completeness
    assert (ledger.expected, ledger.attempted, ledger.completed, ledger.skipped, ledger.failed) == (
        5,
        5,
        1,
        3,
        1,
    )
    _, message, first, second = result.reply.output.blocks
    assert message.locator.coordinates == {"part_index": 2}
    assert first.value["filename"] == second.value["filename"] == "reading.bin"
    assert [(part.value["part_index"], part.value["byte_length"]) for part in (first, second)] == [
        (4, 3),
        (5, 5),
    ]


@WINDOWS
def test_real_cap_retains_headers_and_body_omits_attachment_then_retries(runner):
    case = saved_case("reply")
    capped = runner.run_email_fixture(*case, limits=ParserLimits(max_output_bytes=2048))
    assert capped.failure is None, capped.failure
    assert capped.score.observed_status == "output_cap"
    assert [block.kind for block in capped.reply.output.blocks] == [
        "email_headers",
        "email_body_part",
    ]
    assert [(unit.unit, unit.index) for unit in capped.score.units if unit.status == "missing"] == [
        ("attachment", 2)
    ]
    assert capped.score.reference_units == 8 and capped.score.exact_unit_fraction == 7 / 8
    assert all(section.status == "exact" for section in capped.score.sections)
    wire = runner.run_email_fixture(*case, limits=ParserLimits(max_output_bytes=384))
    assert wire.failure.category == "worker_error" and wire.score.observed_status == "wire_failure"
    assert wire.reply is None and wire.score.exact_unit_fraction is None
    retry = runner.run_email_fixture(*case)
    assert (
        retry.failure is None and retry.source_sha256 == wire.source_sha256 == capped.source_sha256
    )
    assert retry.score.exact_unit_fraction == 1


@WINDOWS
def test_real_cap_before_headers_has_no_available_sections(runner):
    result = runner.run_email_fixture(
        *saved_case("reply"), limits=ParserLimits(max_output_bytes=740)
    )
    assert result.failure is None, result.failure
    assert result.score.observed_status == "output_cap" and not result.reply.output.blocks
    assert result.score.reference_units == 8 and result.score.exact_unit_fraction == 0
    assert all(unit.status == "missing" for unit in result.score.units)
    assert all(section.status == "unavailable" for section in result.score.sections)


@WINDOWS
def test_real_email_timeout_reaps_worker_frees_slots_and_retries(runner, monkeypatch):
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

    case = saved_case("reply")
    with monkeypatch.context() as patch:
        patch.setattr(isolated, "create_worker_process", launch_stall)
        result = runner.run_email_fixture(*case, limits=ParserLimits(max_parser_seconds=3))
    assert result.failure.category == "timeout" and result.failure.deadline_phase == "exchange"
    assert len(reaped) == 1 and terminated == {reaped[0]}
    assert result.reply is None and result.score.observed_status == "timeout"
    assert result.score.exact_unit_fraction is None
    with isolated.parser_capacity_slot(), isolated.parser_capacity_slot():
        with pytest.raises(ParserCapacityError), isolated.parser_capacity_slot():
            pytest.fail("a third slot was available")
    retry = runner.run_email_fixture(*case)
    assert retry.failure is None and retry.source_sha256 == result.source_sha256
    assert retry.score.exact_unit_fraction == 1


@pytest.fixture
def reply_control(runner):
    return adapter_reply(runner, saved_case("reply"))


def adapter_reply(runner, case):
    from datetime import UTC, datetime

    from memory_service.core.contracts import Provenance, SourceItem
    from memory_service.core.parsing.deterministic import DeterministicAdapter
    from memory_service.core.parsing.models import Detection, ParseContext

    data, source, _ = case
    digest = ContentDigest(algorithm="sha256", value=source["sha256"])
    detection = Detection(family="web_email", subtype="email", confidence=1, supported=True)
    adapter = DeterministicAdapter()
    context = ParseContext(
        source_id="fixture",
        scope_id="fixture",
        digest=digest,
        run_id="m6-isolated-worker",
        parser_version=adapter.version,
        source=SourceItem(
            source_id="fixture",
            scope_id="fixture",
            payload_ref="test:fixture",
            declared_media_type="message/rfc822",
            recorded_at=datetime(2026, 12, 9, tzinfo=UTC),
            provenance=Provenance(kind="synthetic"),
            content_digest=digest,
        ),
        detection=detection,
    )
    output = adapter.parse(data, context)
    return case, runner.WorkerReply(detection, output, adapter.name, adapter.version)


def install_reply(runner, monkeypatch, case, reply):
    def worker(data, *, filename, media_type, limits):
        assert data is case[0] and filename == "fixture.eml" and media_type == "message/rfc822"
        assert isinstance(limits, ParserLimits)
        return reply, None

    monkeypatch.setattr(runner, "run_baseline_fixture_worker", worker)


@pytest.mark.parametrize(
    ("fault", "quote_status"),
    [
        ("lost_marker", "changed"),
        ("reordered", "changed"),
        ("moved", "moved"),
        ("repeated", "ambiguous"),
    ],
)
def test_quote_preservation_and_order_are_scored_without_attribution(
    runner, monkeypatch, reply_control, fault, quote_status
):
    case, reply = reply_control
    headers, message, inventory = reply.output.blocks
    lines = REPLY_BODY.splitlines(keepends=True)
    if fault == "lost_marker":
        lines[4] = lines[4].removeprefix("> ")
    elif fault == "reordered":
        lines[4], lines[5] = lines[5], lines[4]
    elif fault == "moved":
        lines.insert(4, "Inserted source comment.\n")
    else:
        lines[4:4] = ["Inserted source comment.\n"]
        lines.extend(lines[-2:])
    updated = message.model_copy(update={"text": "".join(lines)})
    reply = reply._replace(
        output=reply.output.model_copy(update={"blocks": (headers, updated, inventory)})
    )
    install_reply(runner, monkeypatch, case, reply)
    result = runner.run_email_fixture(*case)
    assert result.failure is None and result.score.exact_unit_fraction == 7 / 8
    assert result.score.sections[-1].status == quote_status
    assert not result.score.structured_quote_attribution


@pytest.mark.parametrize(
    "fault",
    [
        "wrong_digest",
        "wrong_index",
        "false_ledger",
        "missing_attachment",
        "attachment_claims_parsed",
        "wrong_message_id",
        "forged_cap",
        "spliced_prefix",
    ],
)
def test_invalid_email_receipt_leaves_score_unavailable(runner, monkeypatch, reply_control, fault):
    from memory_service.core.parsing.models import CompletenessLedger

    case, reply = reply_control
    headers, message, attachment_block = reply.output.blocks
    output = reply.output
    limits = ParserLimits()
    if fault in {"forged_cap", "spliced_prefix"}:
        reason = ("adapter_output_byte_limit_reached",)
        ledger = CompletenessLedger(
            unit_name="adapter_output_blocks",
            expected=None,
            attempted=3,
            completed=2,
            skipped=1,
            failed=0,
            reasons=reason,
            verifiable=False,
        )
        if fault == "spliced_prefix":
            limits = ParserLimits(max_output_bytes=2048)
            message = attachment_block.model_copy(update={"block_id": "adapter-block-1"})
        output = output.model_copy(
            update={
                "status": ProcessingState.PARTIAL,
                "warnings": reason,
                "completeness": (ledger,),
                "blocks": (headers, message),
            }
        )
    elif fault == "false_ledger":
        (ledger,) = output.completeness
        output = output.model_copy(
            update={"completeness": (ledger.model_copy(update={"skipped": 0}),)}
        )
    elif fault == "missing_attachment":
        output = output.model_copy(update={"blocks": (headers, message)})
    else:
        if fault == "wrong_digest":
            message = message.model_copy(
                update={"source_digest": ContentDigest(algorithm="sha256", value="0" * 64)}
            )
        elif fault == "wrong_index":
            message = message.model_copy(
                update={
                    "locator": message.locator.model_copy(update={"coordinates": {"part_index": 2}})
                }
            )
        elif fault == "attachment_claims_parsed":
            attachment_block = attachment_block.model_copy(
                update={"value": {**attachment_block.value, "parsed": True}}
            )
        else:
            headers = headers.model_copy(
                update={"value": {**headers.value, "message_id": "<other@desk.example.invalid>"}}
            )
        output = output.model_copy(update={"blocks": (headers, message, attachment_block)})
    install_reply(runner, monkeypatch, case, reply._replace(output=output))
    result = runner.run_email_fixture(*case, limits=limits)
    assert result.failure.category == result.score.observed_status == "invalid_reply"
    assert result.score.reference_units == 8 and result.score.exact_unit_fraction is None


@pytest.mark.parametrize(
    "fault",
    [
        "bytes",
        "draft",
        "overlap",
        "duplicate_index",
        "wrong_increasing_index",
        "attachment_length",
        "thread_identity",
    ],
)
def test_invalid_email_reference_stops_before_launch(runner, monkeypatch, fault):
    data, source, reference = saved_case("reply")
    segments = reference["units"][0]["segments"]
    if fault == "bytes":
        data = data.replace(b"pending", b"cleared")
    elif fault == "draft":
        reference["annotation"]["status"] = "draft"
    elif fault == "overlap":
        segments[1]["structure"]["sections"][1]["start"] = 1
    elif fault == "duplicate_index":
        segments[2]["structure"]["part_index"] = 1
    elif fault == "wrong_increasing_index":
        segments[2]["structure"]["part_index"] = 3
    elif fault == "attachment_length":
        segments[2]["expected_value"]["byte_length"] = 20
    else:
        segments[0]["structure"]["thread_headers"]["references"] = "<other@desk.example.invalid>"
    monkeypatch.setattr(
        runner, "run_baseline_fixture_worker", lambda *a, **kw: pytest.fail("worker launched")
    )
    with pytest.raises(runner.ValidationError):
        runner.run_email_fixture(data, source, reference)


@pytest.mark.parametrize(
    "fault", ["fits_first_block", "altered_header", "altered_body", "altered_attachment"]
)
def test_cap_requires_source_consistent_prefix_and_next_block_budget(runner, monkeypatch, fault):
    from memory_service.core.parsing.models import CompletenessLedger

    case, reply = adapter_reply(
        runner, saved_case("multipart" if fault == "altered_attachment" else "reply")
    )
    headers, message, attachment_block, *_ = reply.output.blocks
    if fault == "fits_first_block":
        blocks = ()
    elif fault == "altered_header":
        blocks = (
            headers.model_copy(update={"value": {**headers.value, "subject": "Other subject"}}),
            message,
        )
    elif fault == "altered_body":
        blocks = (headers, message.model_copy(update={"text": "Other correction"}))
    else:
        blocks = (
            headers,
            message,
            attachment_block.model_copy(
                update={"value": {**attachment_block.value, "byte_length": 8}}
            ),
        )
    reason = ("adapter_output_byte_limit_reached",)
    count = len(blocks)
    ledger = CompletenessLedger(
        unit_name="adapter_output_blocks",
        expected=None,
        attempted=count + 1,
        completed=count,
        skipped=1,
        failed=0,
        reasons=reason,
        verifiable=False,
    )
    output = reply.output.model_copy(
        update={
            "status": ProcessingState.PARTIAL,
            "warnings": reason,
            "completeness": (ledger,),
            "blocks": blocks,
        }
    )
    install_reply(runner, monkeypatch, case, reply._replace(output=output))
    result = runner.run_email_fixture(
        *case, limits=ParserLimits(max_output_bytes=4096 if count == 3 else 2048)
    )
    assert result.failure.category == result.score.observed_status == "invalid_reply"
    assert ("available block budget" if not count else "prefix disagrees") in result.failure.detail
    assert result.score.exact_unit_fraction is None


def test_matching_quote_text_under_wrong_media_type_gets_no_section_credit(
    runner, monkeypatch, reply_control
):
    case, reply = reply_control
    headers, message, attachment_block = reply.output.blocks
    message = message.model_copy(update={"value": {**message.value, "content_type": "text/html"}})
    output = reply.output.model_copy(update={"blocks": (headers, message, attachment_block)})
    install_reply(runner, monkeypatch, case, reply._replace(output=output))
    result = runner.run_email_fixture(*case)
    assert result.failure is None and result.score.exact_unit_fraction == 7 / 8
    assert all(section.status == "unavailable" for section in result.score.sections)


@pytest.mark.parametrize(
    "header", [b"Content-Type", b"Content-Disposition", b"Content-Transfer-Encoding"]
)
def test_duplicate_leaf_mime_headers_fail_even_with_a_matching_source_hash(
    runner, monkeypatch, header
):
    data, source, reference = saved_case("reply")
    _, opening, attachment_bytes = data.partition(b"\n--desk-reply\nContent-Type: text/csv;")
    assert opening and attachment_bytes
    header_line = next(
        line for line in (opening + attachment_bytes).splitlines() if line.startswith(header + b":")
    )
    data = data.replace(header_line, header_line + b"\n" + header_line, 1)
    identity = {"sha256": hashlib.sha256(data).hexdigest(), "byte_length": len(data)}
    source.update(identity)
    reference["source"].update(identity)
    monkeypatch.setattr(
        runner, "run_baseline_fixture_worker", lambda *a, **kw: pytest.fail("worker launched")
    )
    with pytest.raises(runner.ValidationError, match="Duplicate MIME headers"):
        runner.run_email_fixture(data, source, reference)
