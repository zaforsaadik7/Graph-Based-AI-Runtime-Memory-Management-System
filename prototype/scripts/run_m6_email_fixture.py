"""Validate and score saved email replies from the isolated Windows baseline."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from run_m6_json_fixture import WorkerFailure, WorkerReply, run_baseline_fixture_worker
from score_m6_email_fixture import (
    EMAIL_MEDIA_TYPE,
    HEADER_KEYS,
    EmailScore,
    Part,
    PreparedEmail,
    prepare_email_fixture,
    score_email,
)
from validate_m6_reference_dataset import ValidationError

from memory_service.core.contracts import ContentDigest, Locator, ProcessingState
from memory_service.core.parsing.deterministic import DeterministicAdapter
from memory_service.core.parsing.models import (
    CompletenessLedger,
    InputFamily,
    ParseBlock,
    ParserLimits,
)
from memory_service.core.parsing.output_budget import OutputBudget, ParserOutputBudgetExceeded
from memory_service.core.parsing.worker import _PROTOCOL, _encode_json_bounded, _OutputLimitExceeded

_CAP = "adapter_output_byte_limit_reached"
_SKIPPED = "attachments_or_binary_parts_listed_but_not_independently_parsed"
_MIME_WARNING = "locator_coarse:email_mime_parts"
_HEADER_WARNING = "locator_coarse:email_header_fields"
_HEADER_LOCATOR = Locator(kind="whole_source", original_label="complete email source")
_BODY_LABEL = "MIME part index; no byte-span mapping"
_ATTACHMENT_LABEL = "MIME part index; attachment bytes remain in source"


@dataclass(frozen=True)
class EmailFixtureRun:
    source_sha256: str
    limits: ParserLimits
    score: EmailScore
    reply: WorkerReply | None = None
    failure: WorkerFailure | None = None


def _read_headers(block: ParseBlock, fixture: PreparedEmail) -> dict[str, str]:
    value = block.value
    if (
        block.kind != "email_headers"
        or block.text is not None
        or block.warnings != (_HEADER_WARNING,)
        or block.locator != _HEADER_LOCATOR
        or not isinstance(value, dict)
        or value.keys() != set(HEADER_KEYS)
        or any(type(item) is not str for item in value.values())
        or value["message_id"] != fixture.headers["message_id"]
    ):
        raise ValidationError(
            "Email header block lacks the current message identity or canonical fields"
        )
    return value


def _read_part(block: ParseBlock, expected: Part) -> Part:
    value = block.value
    coords = block.locator.coordinates
    if (
        block.locator.kind != "email_mime_part"
        or coords.keys() != {"part_index"}
        or type(coords["part_index"]) is not int
        or coords["part_index"] != expected.index
        or block.warnings
        or not isinstance(value, dict)
        or type(value.get("part_index")) is not int
        or value["part_index"] != expected.index
        or type(value.get("content_type")) is not str
        or not value["content_type"]
    ):
        raise ValidationError("Email part contradicts the authored MIME order or locator")
    mime = value["content_type"]
    if expected.kind == "body" and (
        block.kind == "email_body_part"
        and type(block.text) is str
        and block.locator.original_label == _BODY_LABEL
        and value.keys() == {"part_index", "content_type"}
        and mime in {"text/plain", "text/html"}
    ):
        return Part(expected.index, "body", mime, text=block.text)
    if expected.kind == "attachment" and (
        block.kind == "email_attachment_inventory"
        and block.text is None
        and block.locator.original_label == _ATTACHMENT_LABEL
        and value.keys() == {"part_index", "content_type", "filename", "byte_length", "parsed"}
        and value["parsed"] is False
        and (value["filename"] is None or type(value["filename"]) is str)
        and type(value["byte_length"]) is int
        and value["byte_length"] >= 0
    ):
        return Part(
            expected.index,
            "attachment",
            mime,
            filename=value["filename"],
            byte_length=value["byte_length"],
        )
    raise ValidationError("Email part claims unsupported body or attachment evidence")


def _source_block(fixture: PreparedEmail, ordinal: int, part: Part | None) -> ParseBlock:
    if part is None:
        kind, locator, text = "email_headers", _HEADER_LOCATOR, None
        value = fixture.headers
        warnings = (_HEADER_WARNING,)
    else:
        value = {"part_index": part.index, "content_type": part.content_type}
        warnings = ()
        if part.kind == "body":
            kind, label, text = "email_body_part", _BODY_LABEL, part.text
        else:
            kind, label, text = "email_attachment_inventory", _ATTACHMENT_LABEL, None
            value.update(filename=part.filename, byte_length=part.byte_length, parsed=False)
        locator = Locator(
            kind="email_mime_part", coordinates={"part_index": part.index}, original_label=label
        )
    return ParseBlock(
        block_id=f"adapter-block-{ordinal}",
        kind=kind,
        text=text,
        value=value,
        locator=locator,
        source_digest=ContentDigest(algorithm="sha256", value=fixture.sha256),
        run_id="m6-isolated-worker",
        selector_version="m6-locator.v1",
        warnings=warnings,
    )


def _verify_cap_reservation(
    blocks: tuple[ParseBlock, ...],
    fixture: PreparedEmail,
    limits: ParserLimits,
    expected: list[Part],
) -> None:
    budget = OutputBudget(limits.max_output_bytes)
    source_parts = (None, *expected)
    try:
        for ordinal, block in enumerate(blocks):
            if block != _source_block(fixture, ordinal, source_parts[ordinal]):
                raise ValidationError("Retained email prefix disagrees with the original source")
            budget.reserve_block(block.model_dump())
    except ParserOutputBudgetExceeded as error:
        raise ValidationError("Retained email blocks exceed the claimed adapter budget") from error

    count = len(blocks)
    next_block = _source_block(fixture, count, source_parts[count])
    try:
        budget.reserve_block(next_block.model_dump())
    except ParserOutputBudgetExceeded:
        return
    raise ValidationError("Saved email output cap contradicts the available block budget")


def _verify_complete_receipt(reply: WorkerReply, fixture: PreparedEmail) -> None:
    output = reply.output
    skipped = sum(part.kind in {"attachment", "unparsed"} for part in fixture.parts)
    failed = sum(part.kind == "decode_failed" for part in fixture.parts)
    ledger = CompletenessLedger(
        unit_name="email_mime_parts",
        expected=len(fixture.parts),
        attempted=len(fixture.parts),
        completed=len(fixture.parts) - skipped - failed,
        skipped=skipped,
        failed=failed,
        reasons=(_SKIPPED,) if skipped else (),
        verifiable=True,
    )
    warnings = [_MIME_WARNING]
    for part in fixture.parts:
        if part.kind == "decode_failed":
            warnings.append(f"email_part_decode_failed:{part.index}")
        elif part.kind == "unparsed":
            warnings.append(f"email_nontext_part_not_parsed:{part.index}")
    if (
        output.status
        != (ProcessingState.PARTIAL if skipped or failed else ProcessingState.COMPLETE)
        or output.completeness != (ledger,)
        or output.warnings != tuple(warnings)
    ):
        raise ValidationError(
            "Email MIME ledger or warnings contradict the authored part accounting"
        )


def _score_reply(reply: WorkerReply, fixture: PreparedEmail, limits: ParserLimits) -> EmailScore:
    detection, output, name, version = reply
    if fixture.size > limits.max_input_bytes:
        raise ValidationError("Saved email reply contradicts the input byte limit")
    if (detection.family, detection.subtype) != (InputFamily.WEB_EMAIL, "email"):
        return score_email(fixture, "other_route")
    if not detection.supported or (name, version) != (
        DeterministicAdapter.name,
        DeterministicAdapter.version,
    ):
        raise ValidationError("Saved email reply has an unexpected parser identity")
    if fixture.character_count > limits.max_text_characters:
        raise ValidationError("Saved email reply contradicts the input character limit")
    try:
        _encode_json_bounded(
            {
                "protocol": _PROTOCOL,
                "detection": detection,
                "adapter_name": name,
                "adapter_version": version,
                "output": output,
            },
            limits.max_output_bytes,
        )
    except _OutputLimitExceeded as error:
        raise ValidationError("Saved email reply cannot fit the wire response limit") from error
    blocks = output.blocks
    expected = [part for part in fixture.parts if part.kind in {"body", "attachment"}]
    total = len(expected) + 1
    if output.warnings == (_CAP,):
        count = len(blocks)
        ledger = CompletenessLedger(
            unit_name="adapter_output_blocks",
            expected=None,
            attempted=count + 1,
            completed=count,
            skipped=1,
            failed=0,
            reasons=(_CAP,),
            verifiable=False,
        )
        if (
            output.status != ProcessingState.PARTIAL
            or output.completeness != (ledger,)
            or count >= total
        ):
            raise ValidationError("Saved email output cap must describe a strict block prefix")
        _verify_cap_reservation(blocks, fixture, limits, expected)
        status = "output_cap"
    else:
        if len(blocks) != total:
            raise ValidationError("Saved email receipt omitted an expected header or MIME block")
        _verify_complete_receipt(reply, fixture)
        status = "partial" if output.status == ProcessingState.PARTIAL else "complete"
    for index, block in enumerate(blocks):
        if (
            block.block_id != f"adapter-block-{index}"
            or block.run_id != "m6-isolated-worker"
            or block.selector_version != "m6-locator.v1"
            or block.source_digest.algorithm != "sha256"
            or block.source_digest.value != fixture.sha256
        ):
            raise ValidationError("Saved email block contradicts its source identity or order")
    headers = _read_headers(blocks[0], fixture) if blocks else None
    parts = tuple(
        _read_part(block, part) for block, part in zip(blocks[1:], expected, strict=False)
    )
    return score_email(fixture, status, headers, parts)


def run_email_fixture(
    data: bytes,
    source: dict[str, Any],
    reference: dict[str, Any],
    *,
    limits: ParserLimits | None = None,
) -> EmailFixtureRun:
    fixture = prepare_email_fixture(data, source, reference)
    limits = limits if limits is not None else ParserLimits()
    reply, failure = run_baseline_fixture_worker(
        data, filename="fixture.eml", media_type=EMAIL_MEDIA_TYPE, limits=limits
    )
    if failure is None:
        assert reply is not None
        try:
            score = _score_reply(reply, fixture, limits)
        except ValidationError as error:
            failure = WorkerFailure("invalid_reply", str(error))
        else:
            return EmailFixtureRun(fixture.sha256, limits, score, reply)
    if failure.category in {"timeout", "capacity", "invalid_reply"}:
        status = failure.category
    elif failure.detail == "isolated parser failed: normalized_output_exceeded_limit":
        status = "wire_failure"
    else:
        status = "failed"
    return EmailFixtureRun(fixture.sha256, limits, score_email(fixture, status), reply, failure)
