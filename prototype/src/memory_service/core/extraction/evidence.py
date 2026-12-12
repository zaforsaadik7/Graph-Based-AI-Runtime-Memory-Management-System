"""Verify the original-source evidence that may enter M7 extraction."""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from hashlib import sha256
from io import BytesIO
from typing import Literal

from memory_service.core.contracts import (
    CallerContext,
    ContentDigest,
    IntakeReceipt,
    Locator,
    ProcessingRun,
    ProcessingState,
)
from memory_service.core.neo4j_storage import canonical_json, stable_application_id
from memory_service.core.parsing.models import (
    CompletenessLedger,
    InputFamily,
    ParseBlock,
    ParseResult,
    ParserLimits,
)
from memory_service.core.parsing.service import ParserService
from memory_service.core.source_intake import SourceIntakeService

_RESULT_SCHEMA = "m6.parse-result.v1"
_PARSER_SELECTOR = "m6-locator.v1"
EVIDENCE_SELECTOR_VERSION = "m7-utf8-evidence.v1"
_PARSER = ("stdlib-safe-structured-parser", "1.0.0")
_BOMS = (b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff", b"\x00\x00\xfe\xff")
_TURN_FIELDS = frozenset({"text", "source_id", "speaker", "recorded_at"})
_NONBLANK_JSON_WHITESPACE = re.compile(r"[^ \t\r\n]")
_JSON_DECODER = json.JSONDecoder()


class EvidenceIntegrityError(RuntimeError):
    """The source and parse result cannot safely be treated as the same attempt."""


@dataclass(frozen=True)
class VerifiedText:
    locator: Locator
    text: str = field(repr=False)
    # These fields are claims written in the log, not authenticated caller metadata.
    authored_source_id: str | None = field(default=None, repr=False)
    authored_speaker: str | None = field(default=None, repr=False)
    authored_recorded_at: str | None = field(default=None, repr=False)
    selector_version: str = EVIDENCE_SELECTOR_VERSION


@dataclass(frozen=True)
class BlockVerification:
    unit_id: str
    block_id: str
    evidence: VerifiedText | None = None
    reason: str | None = None


@dataclass(frozen=True)
class EvidenceVerification:
    source_id: str
    scope_id: str
    source_digest: ContentDigest
    parser_run: ProcessingRun = field(repr=False)
    parser_completeness: tuple[CompletenessLedger, ...] = field(repr=False)
    status: Literal["verified", "partial", "pending", "source_only"]
    source_bytes_verified: bool
    blocks: tuple[BlockVerification, ...] = ()
    reasons: tuple[str, ...] = ()


class EvidenceVerificationService:
    """Read an authorized M5 receipt and verify the output of the configured M6 parser."""

    def __init__(
        self,
        intake: SourceIntakeService,
        parser: ParserService,
        *,
        max_source_bytes: int = ParserLimits().max_input_bytes,
        max_units: int = 10_000,
    ) -> None:
        if max_source_bytes < 1 or max_units < 1:
            raise ValueError("evidence verification limits must be positive")
        self._intake = intake
        self._parser = parser
        self._max_source_bytes = max_source_bytes
        self._max_units = max_units

    def verify_accepted_source(
        self,
        *,
        caller: CallerContext,
        intake_id: str,
        scope_id: str,
        attempt_number: int = 1,
    ) -> EvidenceVerification:
        receipt = self._intake.read_receipt(caller=caller, intake_id=intake_id, scope_id=scope_id)
        return self.verify_receipt(caller=caller, receipt=receipt, attempt_number=attempt_number)

    def verify_receipt(
        self, *, caller: CallerContext, receipt: IntakeReceipt, attempt_number: int = 1
    ) -> EvidenceVerification:
        parsed = self._parser.parse_accepted_source(
            caller=caller,
            receipt=receipt,
            scope_id=receipt.scope_id,
            attempt_number=attempt_number,
        )
        return self._verify_parser_result(
            caller=caller,
            source_id=receipt.source_id,
            scope_id=receipt.scope_id,
            parsed=parsed,
        )

    def _verify_parser_result(
        self,
        *,
        caller: CallerContext,
        source_id: str,
        scope_id: str,
        parsed: ParseResult,
    ) -> EvidenceVerification:
        source = self._intake.read_source(caller=caller, source_id=source_id, scope_id=scope_id)
        with source.stream as stream:
            digest = source.item.content_digest
            if (
                digest is None
                or (source.item.source_id, source.item.scope_id) != (source_id, scope_id)
                or (parsed.source_id, parsed.scope_id, parsed.source_digest)
                != (source_id, scope_id, digest)
                or parsed.processing_run.source_id != source_id
            ):
                raise EvidenceIntegrityError("parse result does not match the authorized source")
            if len(parsed.blocks) > self._max_units:
                return _report(parsed, "pending", False, reasons=("parser_unit_limit",))
            _verify_manifest(parsed)
            # Both M5 storage adapters return a buffered, verified original-source stream.
            data = stream.read(self._max_source_bytes + 1)
        if len(data) > self._max_source_bytes:
            return _report(parsed, "pending", False, reasons=("source_byte_limit",))
        if sha256(data).hexdigest() != digest.value:
            raise EvidenceIntegrityError("readback does not match the authorized source digest")

        run = parsed.processing_run
        if run.status == ProcessingState.UNSUPPORTED:
            return _report(parsed, "source_only", True, reasons=("parser_unsupported",))
        if run.status in (ProcessingState.FAILED, ProcessingState.RUNNING):
            return _report(parsed, "pending", True, reasons=(f"parser_{run.status.value}",))
        if parsed.result_schema_version != _RESULT_SCHEMA:
            return _report(parsed, "pending", True, reasons=("unverified_parser_result_schema",))

        route = (parsed.detection.family, parsed.detection.subtype)
        is_plain_text = route in {
            (InputFamily.CONVERSATION, "plain_text"),
            (InputFamily.CONVERSATION, "txt"),
        }
        is_jsonl = route == (InputFamily.STRUCTURED, "jsonl")
        if not (is_plain_text or is_jsonl):
            return _report(parsed, "source_only", True, reasons=("route_has_no_verified_selector",))
        if (run.tool_name, run.tool_version) != _PARSER or not parsed.detection.supported:
            return _report(parsed, "pending", True, reasons=("unverified_parser_route",))
        if data.startswith(_BOMS):
            return _report(parsed, "pending", True, reasons=("unsupported_source_encoding",))
        try:
            text = data.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            return _report(parsed, "pending", True, reasons=("invalid_utf8_source",))
        if is_plain_text:
            return _verify_plain_text(parsed, data, text)
        return _verify_jsonl(parsed, data, max_units=self._max_units)


def _verify_manifest(parsed: ParseResult) -> None:
    run = parsed.processing_run
    block_ids = tuple(block.block_id for block in parsed.blocks)
    if block_ids != run.output_ids or len(set(block_ids)) != len(block_ids):
        raise EvidenceIntegrityError("parser output manifest does not match the returned blocks")
    if any(
        block.source_digest != parsed.source_digest or block.run_id != run.run_id
        for block in parsed.blocks
    ):
        raise EvidenceIntegrityError("parser block belongs to a different source or run")


def _report(
    parsed: ParseResult,
    status: Literal["verified", "partial", "pending", "source_only"],
    source_bytes_verified: bool,
    *,
    blocks: tuple[BlockVerification, ...] = (),
    reasons: tuple[str, ...] = (),
) -> EvidenceVerification:
    return EvidenceVerification(
        source_id=parsed.source_id,
        scope_id=parsed.scope_id,
        source_digest=parsed.source_digest,
        parser_run=parsed.processing_run,
        parser_completeness=parsed.completeness,
        status=status,
        source_bytes_verified=source_bytes_verified,
        blocks=blocks,
        reasons=reasons,
    )


def _block_outcome(
    parsed: ParseResult,
    block: ParseBlock,
    *,
    evidence: VerifiedText | None = None,
    reason: str | None = None,
) -> BlockVerification:
    run = parsed.processing_run
    return BlockVerification(
        unit_id=stable_application_id(
            "m7-evidence",
            parsed.scope_id,
            parsed.source_id,
            parsed.source_digest.value,
            run.run_id,
            run.tool_name,
            run.tool_version,
            run.configuration_version,
            parsed.result_schema_version,
            block.block_id,
            block.selector_version,
            block.locator.kind,
            canonical_json(block.locator.coordinates),
            EVIDENCE_SELECTOR_VERSION,
        ),
        block_id=block.block_id,
        evidence=evidence,
        reason=reason,
    )


def _finish(
    parsed: ParseResult,
    blocks: tuple[BlockVerification, ...],
    *,
    expected: int,
    ledger_unit: str,
) -> EvidenceVerification:
    reasons = []
    if (
        not parsed.is_complete()
        or len(parsed.completeness) != 1
        or parsed.completeness[0].unit_name != ledger_unit
        or parsed.completeness[0].expected != expected
    ):
        reasons.append("parser_coverage_incomplete")
    verified = sum(outcome.evidence is not None for outcome in blocks)
    if verified != expected or verified != len(blocks):
        reasons.append("source_units_not_fully_verified")
    if not verified:
        reasons.append("no_verified_text")
        return _report(parsed, "pending", True, blocks=blocks, reasons=tuple(reasons))
    return _report(
        parsed, "partial" if reasons else "verified", True, blocks=blocks, reasons=tuple(reasons)
    )


def _locator_int(block: ParseBlock, name: str) -> int | None:
    value = block.locator.coordinates.get(name)
    return value if type(value) is int else None


def _verify_plain_text(parsed: ParseResult, data: bytes, text: str) -> EvidenceVerification:
    outcomes = []
    for block in parsed.blocks:
        if (
            len(parsed.blocks) != 1
            or block.kind != "text"
            or block.selector_version != _PARSER_SELECTOR
            or block.locator.kind != "whole_source"
            or _locator_int(block, "byte_start") != 0
            or _locator_int(block, "byte_end") != len(data)
            or block.text != text
            or block.value is not None
        ):
            outcomes.append(_block_outcome(parsed, block, reason="unverified_plain_text_block"))
        elif not text.strip():
            outcomes.append(_block_outcome(parsed, block, reason="empty_source_text"))
        else:
            locator = Locator(
                kind="source_byte_range", coordinates={"byte_start": 0, "byte_end": len(data)}
            )
            evidence = VerifiedText(locator=locator, text=text)
            outcomes.append(_block_outcome(parsed, block, evidence=evidence))
    return _finish(parsed, tuple(outcomes), expected=1, ledger_unit="source_bytes")


@dataclass(frozen=True)
class _SourceLine:
    index: int
    start: int
    raw: bytes
    fields: dict[str, str] | None
    text_span: tuple[int, int] | None


def _skip_json_space(text: str, start: int) -> int:
    match = _NONBLANK_JSON_WHITESPACE.search(text, start)
    return match.start() if match else len(text)


def _turn_fields(raw: bytes) -> tuple[dict[str, str], tuple[int, int] | None]:
    """Decode a flat string object and locate the literal text between its quotes."""
    text = raw.decode("utf-8")
    opening = _skip_json_space(text, 0)
    if text[opening : opening + 1] != "{":
        raise ValueError("not a conversation object")
    position = _skip_json_space(text, opening + 1)
    fields: dict[str, str] = {}
    text_span = None
    while text[position : position + 1] == '"':
        key, end = _JSON_DECODER.raw_decode(text, position)
        colon = _skip_json_space(text, end)
        start = _skip_json_space(text, colon + 1)
        if (
            text[colon : colon + 1] != ":"
            or text[start : start + 1] != '"'
            or key not in _TURN_FIELDS
            or key in fields
        ):
            raise ValueError("unsupported or duplicate conversation field")
        value, end = _JSON_DECODER.raw_decode(text, start)
        encoded = value.encode("utf-8", errors="strict")
        fields[key] = value
        if key == "text" and "\\" not in text[start + 1 : end - 1]:
            byte_start = len(text[: start + 1].encode("utf-8"))
            text_span = byte_start, byte_start + len(encoded)
        position = _skip_json_space(text, end)
        if text[position : position + 1] == "}":
            break
        if text[position : position + 1] != ",":
            raise ValueError("missing conversation field separator")
        position = _skip_json_space(text, position + 1)
        if text[position : position + 1] != '"':
            raise ValueError("missing conversation field after separator")
    if (
        "text" not in fields
        or text[position : position + 1] != "}"
        or _skip_json_space(text, position + 1) != len(text)
        or ("source_id" in fields and not fields["source_id"].strip())
    ):
        raise ValueError("invalid conversation turn")
    return fields, text_span


def _verify_jsonl(parsed: ParseResult, data: bytes, *, max_units: int) -> EvidenceVerification:
    lines: dict[int, _SourceLine] = {}
    authored_ids: Counter[str] = Counter()
    position = 0
    for index, line in enumerate(BytesIO(data)):
        start = position
        position += len(line)
        raw = line.removesuffix(b"\n").removesuffix(b"\r")
        if not raw.strip(b" \t\r\n"):
            continue
        if len(lines) >= max_units:
            return _report(parsed, "pending", True, reasons=("source_unit_limit",))
        try:
            fields, text_span = _turn_fields(raw)
        except ValueError:
            # JSON decoding and strict Unicode encoding both report invalid input as ValueError.
            fields, text_span = None, None
        if fields is not None and "source_id" in fields:
            authored_ids[fields["source_id"]] += 1
        lines[index] = _SourceLine(index, start, raw, fields, text_span)

    indices = [_locator_int(block, "record_index") for block in parsed.blocks]
    reported_order = [index for index in indices if index is not None]
    if reported_order != sorted(reported_order):
        return _report(parsed, "pending", True, reasons=("jsonl_blocks_out_of_source_order",))
    occurrences = Counter(indices)
    outcomes = []
    for block, index in zip(parsed.blocks, indices, strict=True):
        source_line = lines.get(index) if index is not None and occurrences[index] == 1 else None
        outcomes.append(_verify_turn(parsed, block, source_line, authored_ids))
    return _finish(parsed, tuple(outcomes), expected=len(lines), ledger_unit="jsonl_records")


def _verify_turn(
    parsed: ParseResult,
    block: ParseBlock,
    line: _SourceLine | None,
    authored_ids: Counter[str],
) -> BlockVerification:
    if (
        line is None
        or block.kind != "json_record"
        or block.locator.kind != "jsonl_record"
        or block.selector_version != _PARSER_SELECTOR
        or _locator_int(block, "byte_start") != line.start
        or _locator_int(block, "byte_end") != line.start + len(line.raw)
        or block.text != line.raw.decode("utf-8")
    ):
        return _block_outcome(parsed, block, reason="unverified_jsonl_record_location")
    if line.fields is None or block.value != line.fields:
        return _block_outcome(parsed, block, reason="unverified_conversation_record")
    identifier = line.fields.get("source_id")
    if identifier is not None and authored_ids[identifier] != 1:
        return _block_outcome(parsed, block, reason="duplicate_authored_turn_id")
    if line.text_span is None:
        return _block_outcome(parsed, block, reason="escaped_text_field_requires_mapping")
    text = line.fields["text"]
    start, end = line.text_span
    if not text.strip() or line.raw[start:end] != text.encode("utf-8"):
        return _block_outcome(parsed, block, reason="unverified_conversation_text")
    locator = Locator(
        kind="jsonl_text_byte_range",
        coordinates={
            "record_index": line.index,
            "field": "text",
            "byte_start": line.start + start,
            "byte_end": line.start + end,
        },
    )
    return _block_outcome(
        parsed,
        block,
        evidence=VerifiedText(
            locator=locator,
            text=text,
            authored_source_id=identifier,
            authored_speaker=line.fields.get("speaker"),
            authored_recorded_at=line.fields.get("recorded_at"),
        ),
    )
