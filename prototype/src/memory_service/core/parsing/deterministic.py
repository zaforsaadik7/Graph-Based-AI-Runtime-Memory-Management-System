"""Dependency-light text, structured-data, table, HTML, and email adapters."""

from __future__ import annotations

import csv
import io
import json
import re
from email import policy
from email.parser import BytesParser
from html.parser import HTMLParser
from typing import Any

import yaml
from defusedxml import ElementTree
from yaml.constructor import ConstructorError
from yaml.events import AliasEvent
from yaml.nodes import MappingNode

from memory_service.core.contracts import Locator, ProcessingState
from memory_service.core.parsing.models import (
    AdapterOutput,
    CompletenessLedger,
    InputFamily,
    ParseBlock,
    ParseContext,
    ParserLimits,
)


class _VisibleHTML(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._ignored_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in {"script", "style", "template", "noscript"}:
            self._ignored_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"script", "style", "template", "noscript"} and self._ignored_depth:
            self._ignored_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._ignored_depth == 0 and data.strip():
            self.parts.append(data.strip())


class _LimitedSafeLoader(yaml.SafeLoader):
    def __init__(self, stream: str, *, max_aliases: int, max_depth: int):
        super().__init__(stream)
        self._m6_max_aliases = max_aliases
        self._m6_max_depth = max_depth
        self._m6_aliases = 0
        self._m6_depth = 0

    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(AliasEvent):
            self._m6_aliases += 1
            if self._m6_aliases > self._m6_max_aliases:
                raise yaml.YAMLError("YAML alias limit exceeded")
        self._m6_depth += 1
        if self._m6_depth > self._m6_max_depth:
            self._m6_depth -= 1
            raise yaml.YAMLError("YAML nesting limit exceeded")
        try:
            return super().compose_node(parent, index)
        finally:
            self._m6_depth -= 1

    def construct_mapping(self, node: MappingNode, deep: bool = False) -> dict[Any, Any]:
        if not isinstance(node, MappingNode):
            raise ConstructorError(None, None, "expected a mapping node", node.start_mark)
        self.flatten_mapping(node)
        seen: set[Any] = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            try:
                duplicate = key in seen
                seen.add(key)
            except TypeError as exc:
                raise ConstructorError(
                    "while constructing a mapping",
                    node.start_mark,
                    "unhashable YAML mapping key",
                    key_node.start_mark,
                ) from exc
            if duplicate:
                raise ConstructorError(
                    "while constructing a mapping",
                    node.start_mark,
                    f"duplicate YAML key {key!r}",
                    key_node.start_mark,
                )
        return super().construct_mapping(node, deep=deep)


_LimitedSafeLoader.add_constructor(
    "tag:yaml.org,2002:timestamp", lambda loader, node: loader.construct_scalar(node)
)


def _reject_yaml_binary(loader: _LimitedSafeLoader, node: Any) -> Any:
    raise ConstructorError(
        "while constructing YAML binary value",
        None,
        "binary YAML values are unsupported; original source remains preserved",
        node.start_mark,
    )


_LimitedSafeLoader.add_constructor("tag:yaml.org,2002:binary", _reject_yaml_binary)


class DeterministicAdapter:
    name = "stdlib-safe-structured-parser"
    version = "1.0.0"
    supported_routes = frozenset(
        {
            (InputFamily.CONVERSATION, "*"),
            (InputFamily.STRUCTURED, "json"),
            (InputFamily.STRUCTURED, "jsonl"),
            (InputFamily.STRUCTURED, "xml"),
            (InputFamily.STRUCTURED, "yaml"),
            (InputFamily.TABLE, "csv"),
            (InputFamily.TABLE, "tsv"),
            (InputFamily.WEB_EMAIL, "html"),
            (InputFamily.WEB_EMAIL, "email"),
        }
    )

    def __init__(self, limits: ParserLimits | None = None):
        self.limits = limits or ParserLimits()

    def parse(self, data: bytes, context: ParseContext) -> AdapterOutput:
        if context.detection.family in {
            InputFamily.CONVERSATION,
            InputFamily.STRUCTURED,
            InputFamily.TABLE,
            InputFamily.WEB_EMAIL,
        }:
            decoded = _decode_text(data)
            if len(decoded) > self.limits.max_text_characters:
                raise ValueError("text exceeds the configured character limit")
        subtype = context.detection.subtype
        if subtype in {"json", "jsonl"}:
            return self._json(data, context, json_lines=subtype == "jsonl")
        if subtype in {"xml"}:
            return self._xml(data, context)
        if subtype in {"yaml", "yml"}:
            return self._yaml(data, context)
        if subtype in {"csv", "tsv"}:
            return self._csv(data, context, delimiter="\t" if subtype == "tsv" else None)
        if subtype == "html":
            return self._html(data, context)
        if subtype == "email":
            return self._email(data, context)
        if context.detection.family == InputFamily.CONVERSATION:
            return self._plain_text(data, context)
        return AdapterOutput(
            status=ProcessingState.UNSUPPORTED,
            warnings=(f"unsupported_text_subtype:{subtype}",),
        )

    def _plain_text(self, data: bytes, context: ParseContext) -> AdapterOutput:
        text = _decode_text(data)
        block = _block(
            context,
            index=0,
            kind="text",
            text=text,
            locator=Locator(
                kind="whole_source",
                coordinates={"byte_start": 0, "byte_end": len(data)},
                original_label="original text bytes",
            ),
        )
        return _complete((block,), "source_bytes")

    def _json(self, data: bytes, context: ParseContext, *, json_lines: bool) -> AdapterOutput:
        text = _decode_text(data)
        blocks: list[ParseBlock] = []
        errors: list[str] = []
        offset = 0
        lines = text.splitlines(keepends=True) if json_lines else [text]
        for index, line in enumerate(lines):
            raw = line.rstrip("\r\n")
            if json_lines and not raw.strip():
                offset += len(line.encode("utf-8"))
                continue
            try:
                value = json.loads(raw, parse_constant=_reject_json_constant)
            except (json.JSONDecodeError, RecursionError) as exc:
                errors.append(f"json_record_{index + 1}:{type(exc).__name__}")
                offset += len(line.encode("utf-8"))
                continue
            byte_length = len(raw.encode("utf-8"))
            locator = Locator(
                kind="jsonl_record" if json_lines else "json_document",
                coordinates={
                    "byte_start": offset,
                    "byte_end": offset + byte_length,
                    "record_index": index if json_lines else 0,
                },
                original_label="UTF-8 source byte range",
            )
            blocks.append(
                _block(
                    context,
                    index=index,
                    kind="json_record" if json_lines else "json_value",
                    text=raw,
                    value=value,
                    locator=locator,
                )
            )
            offset += len(line.encode("utf-8"))
        expected = sum(1 for line in lines if not json_lines or line.strip())
        attempted = expected
        completed = len(blocks)
        ledger = CompletenessLedger(
            unit_name="jsonl_records" if json_lines else "json_document",
            expected=expected,
            attempted=attempted,
            completed=completed,
            skipped=max(0, expected - attempted),
            failed=len(errors),
            reasons=tuple(errors),
            verifiable=True,
        )
        status = ProcessingState.COMPLETE if not errors else ProcessingState.PARTIAL
        return AdapterOutput(
            blocks=tuple(blocks),
            completeness=(ledger,),
            warnings=tuple(errors),
            status=status,
        )

    def _xml(self, data: bytes, context: ParseContext) -> AdapterOutput:
        text = _decode_text(data)
        root = ElementTree.fromstring(data)
        value = _xml_node(root)
        block = _block(
            context,
            index=0,
            kind="xml_document",
            text=text,
            value=value,
            locator=Locator(
                kind="whole_source",
                coordinates={"byte_start": 0, "byte_end": len(data)},
                original_label="complete XML source; element offsets are not exposed by parser",
            ),
            warnings=("locator_coarse:whole_xml_document",),
        )
        return _complete((block,), "xml_document")

    def _yaml(self, data: bytes, context: ParseContext) -> AdapterOutput:
        text = _decode_text(data)
        values = list(
            yaml.load_all(
                text,
                Loader=lambda stream: _LimitedSafeLoader(
                    stream,
                    max_aliases=self.limits.max_yaml_aliases,
                    max_depth=100,
                ),
            )
        )
        _ensure_json_compatible(values)
        blocks = tuple(
            _block(
                context,
                index=index,
                kind="yaml_document",
                text="",
                value=value,
                locator=Locator(
                    kind="yaml_document",
                    coordinates={"document_index": index},
                    original_label="YAML document index; parser does not expose exact source span",
                ),
                warnings=("locator_coarse:yaml_document",),
            )
            for index, value in enumerate(values)
        )
        return _complete(blocks, "yaml_documents", expected=len(values))

    def _csv(self, data: bytes, context: ParseContext, *, delimiter: str | None) -> AdapterOutput:
        text = _decode_text(data)
        selected_delimiter = delimiter
        if selected_delimiter is None:
            try:
                selected_delimiter = csv.Sniffer().sniff(text[:8192], delimiters=",;\t|").delimiter
            except csv.Error:
                selected_delimiter = ","
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=selected_delimiter)
        rows: list[list[str]] = []
        line_ranges: list[tuple[int, int]] = []
        previous_line = 0
        for row in reader:
            rows.append(row)
            line_ranges.append((previous_line + 1, reader.line_num))
            previous_line = reader.line_num
        blocks: list[ParseBlock] = []
        errors: list[str] = []
        expected_columns = len(rows[0]) if rows else 0
        for row_index, row in enumerate(rows):
            line_start, line_end = line_ranges[row_index]
            if row and len(row) != expected_columns:
                errors.append(f"row_{row_index + 1}_column_count_mismatch")
            blocks.append(
                _block(
                    context,
                    index=row_index,
                    kind="table_row",
                    text=selected_delimiter.join(row),
                    value={
                        "row_index": row_index,
                        "values": row,
                        "candidate_header": row_index == 0,
                    },
                    locator=Locator(
                        kind="delimited_row",
                        coordinates={
                            "row_index": row_index,
                            "physical_line_start": line_start,
                            "physical_line_end": line_end,
                            "delimiter": selected_delimiter,
                        },
                        original_label="0-based row index; first row is only a header candidate",
                    ),
                )
            )
        ledger = CompletenessLedger(
            unit_name="table_rows",
            expected=len(rows),
            attempted=len(rows),
            completed=len(rows),
            skipped=0,
            failed=len(errors),
            reasons=tuple(errors),
            verifiable=True,
        )
        status = ProcessingState.PARTIAL if errors else ProcessingState.COMPLETE
        return AdapterOutput(
            blocks=tuple(blocks),
            completeness=(ledger,),
            warnings=tuple(errors),
            status=status,
        )

    def _html(self, data: bytes, context: ParseContext) -> AdapterOutput:
        text = _decode_text(data)
        parser = _VisibleHTML()
        parser.feed(text)
        parser.close()
        visible_text = "\n".join(parser.parts)
        block = _block(
            context,
            index=0,
            kind="html_visible_text",
            text=visible_text,
            value={"title": _html_title(text), "visible_text": visible_text},
            locator=Locator(
                kind="whole_source",
                coordinates={"byte_start": 0, "byte_end": len(data)},
                original_label="whole HTML source; transformed text maps to document only",
            ),
            warnings=("locator_coarse:html_text_transform",),
        )
        return _complete((block,), "html_document")

    def _email(self, data: bytes, context: ParseContext) -> AdapterOutput:
        message = BytesParser(policy=policy.default).parsebytes(data)
        blocks: list[ParseBlock] = []
        blocks.append(
            _block(
                context,
                index=0,
                kind="email_headers",
                value={
                    "from": str(message.get("From", "")),
                    "to": str(message.get("To", "")),
                    "cc": str(message.get("Cc", "")),
                    "date": str(message.get("Date", "")),
                    "subject": str(message.get("Subject", "")),
                    "message_id": str(message.get("Message-ID", "")),
                },
                locator=Locator(kind="whole_source", original_label="complete email source"),
                warnings=("locator_coarse:email_header_fields",),
            )
        )
        warnings: list[str] = ["locator_coarse:email_mime_parts"]
        attachment_count = 0
        processed_count = 0
        failed_count = 0
        part_count = 0
        for part_index, part in enumerate(message.walk()):
            if part.is_multipart():
                continue
            part_count += 1
            filename = part.get_filename()
            if filename or part.get_content_disposition() == "attachment":
                attachment_count += 1
                payload = part.get_payload(decode=True) or b""
                blocks.append(
                    _block(
                        context,
                        index=len(blocks),
                        kind="email_attachment_inventory",
                        value={
                            "filename": filename,
                            "content_type": part.get_content_type(),
                            "byte_length": len(payload),
                            "part_index": part_index,
                            "parsed": False,
                        },
                        locator=Locator(
                            kind="email_mime_part",
                            coordinates={"part_index": part_index},
                            original_label="MIME part index; attachment bytes remain in source",
                        ),
                    )
                )
                continue
            if part.get_content_type() in {"text/plain", "text/html"}:
                try:
                    body = part.get_content()
                except (LookupError, UnicodeError, ValueError):
                    warnings.append(f"email_part_decode_failed:{part_index}")
                    failed_count += 1
                    continue
                if isinstance(body, str):
                    if part.get_content_type() == "text/html":
                        html = _VisibleHTML()
                        html.feed(body)
                        html.close()
                        body = "\n".join(html.parts)
                    blocks.append(
                        _block(
                            context,
                            index=len(blocks),
                            kind="email_body_part",
                            text=body,
                            value={
                                "part_index": part_index,
                                "content_type": part.get_content_type(),
                            },
                            locator=Locator(
                                kind="email_mime_part",
                                coordinates={"part_index": part_index},
                                original_label="MIME part index; no byte-span mapping",
                            ),
                        )
                    )
                    processed_count += 1
            else:
                warnings.append(f"email_nontext_part_not_parsed:{part_index}")
                attachment_count += 1
        ledger = CompletenessLedger(
            unit_name="email_mime_parts",
            expected=part_count,
            attempted=part_count,
            completed=processed_count,
            skipped=attachment_count,
            failed=failed_count,
            reasons=("attachments_or_binary_parts_listed_but_not_independently_parsed",)
            if attachment_count
            else (),
            verifiable=True,
        )
        return AdapterOutput(
            blocks=tuple(blocks),
            completeness=(ledger,),
            warnings=tuple(warnings),
            status=(
                ProcessingState.PARTIAL
                if attachment_count or failed_count
                else ProcessingState.COMPLETE
            ),
        )


def _decode_text(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="strict")
    return data.decode("utf-8-sig", errors="strict")


def _reject_json_constant(value: str) -> Any:
    raise ValueError(f"non-standard JSON numeric constant is not permitted: {value}")


def _ensure_json_compatible(value: Any) -> None:
    if value is None or isinstance(value, (str, int, bool)):
        return
    if isinstance(value, float):
        if not (-float("inf") < value < float("inf")):
            raise ValueError("non-finite numeric value is not supported")
        return
    if isinstance(value, list):
        for item in value:
            _ensure_json_compatible(item)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("non-string YAML mapping keys are unsupported")
            _ensure_json_compatible(item)
        return
    raise ValueError(f"non-JSON YAML value type is unsupported: {type(value).__name__}")


def _block(
    context: ParseContext,
    *,
    index: int,
    kind: str,
    locator: Locator,
    text: str | None = None,
    value: Any = None,
    warnings: tuple[str, ...] = (),
) -> ParseBlock:
    payload = {
        "block_id": f"adapter-block-{index}",
        "kind": kind,
        "text": text,
        "value": value,
        "locator": locator,
        "source_digest": context.digest,
        "run_id": context.run_id,
        "selector_version": "m6-locator.v1",
        "warnings": warnings,
    }
    context.reserve_output_block(payload)
    block = ParseBlock(
        **payload,
    )
    context.retain_output_block(block)
    return block


def _complete(
    blocks: tuple[ParseBlock, ...], unit_name: str, *, expected: int = 1
) -> AdapterOutput:
    ledger = CompletenessLedger(
        unit_name=unit_name,
        expected=expected,
        attempted=expected,
        completed=expected,
        skipped=0,
        failed=0,
        verifiable=True,
    )
    return AdapterOutput(
        blocks=blocks,
        completeness=(ledger,),
        status=ProcessingState.COMPLETE,
    )


def _xml_node(element: ElementTree.Element) -> dict[str, Any]:
    return {
        "tag": element.tag,
        "attributes": dict(element.attrib),
        "text": element.text,
        "tail": element.tail,
        "children": [_xml_node(child) for child in list(element)],
    }


def _html_title(source: str) -> str | None:
    match = re.search(r"<title(?:\s[^>]*)?>(.*?)</title\s*>", source, re.IGNORECASE | re.DOTALL)
    if match is None:
        return None
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", match.group(1))).strip()
