from hashlib import sha256
from pathlib import Path

import pytest
import yaml
from defusedxml.common import DefusedXmlException, EntitiesForbidden
from defusedxml.ElementTree import ParseError

from memory_service.core.contracts import (
    ContentDigest,
    ProcessingState,
    Provenance,
    SourceItem,
)
from memory_service.core.parsing.detection import detect_input
from memory_service.core.parsing.deterministic import DeterministicAdapter
from memory_service.core.parsing.models import InputFamily, ParseContext, ParserLimits


def context(data: bytes, family: InputFamily, subtype: str, *, name: str = "fixture"):
    source = SourceItem(
        source_id="source:fixture",
        scope_id="scope:fixture",
        payload_ref="filecas://fixture",
        declared_media_type="unknown",
        recorded_at="2026-12-03T00:00:00Z",
        provenance=Provenance(kind="fixture"),
        content_digest=ContentDigest(algorithm="sha256", value=sha256(data).hexdigest()),
        source_metadata={"filename": name},
    )
    return ParseContext(
        source_id=source.source_id,
        scope_id=source.scope_id,
        digest=source.content_digest,
        run_id="run:fixture",
        parser_version="test-adapter.v1",
        source=source,
        detection=detect_input(
            data,
            declared_media_type=source.declared_media_type,
            source_metadata=source.source_metadata,
        ).model_copy(update={"family": family, "subtype": subtype, "supported": True}),
    )


def test_jsonl_keeps_record_order_content_and_utf8_byte_offsets():
    data = '{"speaker":"রাইহান","text":"hello"}\n{"speaker":"user","text":"ok"}\n'.encode()
    output = DeterministicAdapter().parse(
        data, context(data, InputFamily.STRUCTURED, "jsonl", name="messages.jsonl")
    )

    assert output.status == ProcessingState.COMPLETE
    assert len(output.blocks) == 2
    assert output.blocks[0].value["speaker"] == "রাইহান"
    assert output.blocks[0].locator.coordinates["byte_start"] == 0
    assert output.blocks[1].locator.coordinates["byte_start"] == len(
        '{"speaker":"রাইহান","text":"hello"}\n'.encode()
    )
    assert output.blocks[1].value["text"] == "ok"


def test_json_rejects_nonstandard_nan_constant():
    data = b'{"value":NaN}'
    with pytest.raises(ValueError, match="non-standard JSON numeric constant"):
        DeterministicAdapter().parse(
            data, context(data, InputFamily.STRUCTURED, "json", name="record.json")
        )


def test_xml_preserves_attributes_repeated_children_and_source_locator():
    data = b"<record id='x'><value>1</value><value>2</value></record>"
    output = DeterministicAdapter().parse(
        data, context(data, InputFamily.STRUCTURED, "xml", name="record.xml")
    )

    assert output.status == ProcessingState.COMPLETE
    assert [child["text"] for child in output.blocks[0].value["children"]] == ["1", "2"]
    assert output.blocks[0].value["attributes"] == {"id": "x"}
    assert output.blocks[0].locator.kind == "whole_source"
    assert "locator_coarse:whole_xml_document" in output.blocks[0].warnings


def test_xml_rejects_external_entity_declarations():
    data = b'<!DOCTYPE foo [<!ENTITY x SYSTEM "file:///secret">]><foo>&x;</foo>'
    with pytest.raises(DefusedXmlException):
        DeterministicAdapter().parse(
            data, context(data, InputFamily.STRUCTURED, "xml", name="unsafe.xml")
        )


@pytest.mark.parametrize(
    ("markup", "error_class"),
    [
        (b"<r><part></r>", ParseError),
        (b'<!DOCTYPE r [<!ENTITY note "local fixture">]><r>&note;</r>', EntitiesForbidden),
    ],
)
def test_xml_adapter_exposes_specific_rejection_without_emitting_a_tree(markup, error_class):
    data = b'<?xml version="1.0" encoding="UTF-8"?>' + markup
    parse_context = context(data, InputFamily.STRUCTURED, "xml", name="record.xml")
    with pytest.raises(error_class):
        DeterministicAdapter().parse(data, parse_context)
    assert parse_context.partial_output_blocks() == ()


def test_yaml_safe_loader_preserves_unknown_fields_and_timestamp_as_text():
    data = b"version: 1\nunknown: keep\nwhen: 2026-12-03\n"
    output = DeterministicAdapter().parse(
        data, context(data, InputFamily.STRUCTURED, "yaml", name="record.yaml")
    )

    assert output.status == ProcessingState.COMPLETE
    assert output.blocks[0].value == {
        "version": 1,
        "unknown": "keep",
        "when": "2026-12-03",
    }


@pytest.mark.parametrize(
    "data",
    [
        b"x: 1\nx: 2\n",
        b"x: !!python/object/apply:os.system ['echo unsafe']\n",
        b"x: !!binary SGVsbG8=\n",
        b"a: &a [1]\nb: *a\nc: *a\n",
    ],
)
def test_yaml_rejects_duplicate_unsafe_binary_and_too_many_aliases(data):
    adapter = DeterministicAdapter(ParserLimits(max_yaml_aliases=1))
    with pytest.raises(yaml.YAMLError):
        adapter.parse(data, context(data, InputFamily.STRUCTURED, "yaml", name="record.yaml"))


@pytest.mark.parametrize(
    ("tail", "error_class", "message"),
    [
        (b"id: 1\nid: 2\n", yaml.constructor.ConstructorError, "duplicate YAML key"),
        (
            b"value: !unregistered sample\n",
            yaml.constructor.ConstructorError,
            "could not determine a constructor",
        ),
        (b"value: [1,\n", yaml.parser.ParserError, "while parsing a flow node"),
        (b"data: !!binary SGk=\n", yaml.constructor.ConstructorError, "binary YAML values"),
        (b"a: &a [1]\nb: *a\nc: *a\n", yaml.YAMLError, "YAML alias limit exceeded"),
    ],
)
def test_yaml_adapter_exposes_specific_late_document_errors(tail, error_class, message):
    data = b"status: ready\n---\n" + tail
    adapter = DeterministicAdapter(ParserLimits(max_yaml_aliases=1))
    parse_context = context(data, InputFamily.STRUCTURED, "yaml", name="record.yaml")
    with pytest.raises(error_class, match=message):
        adapter.parse(data, parse_context)
    assert parse_context.partial_output_blocks() == ()


def test_csv_retains_rows_and_multiline_physical_line_ranges():
    data = b'name,comment\n"Maya","first line\nsecond line"\nRaihan,ok\n'
    output = DeterministicAdapter().parse(
        data, context(data, InputFamily.TABLE, "csv", name="table.csv")
    )

    assert output.status == ProcessingState.COMPLETE
    assert output.blocks[1].value["values"] == ["Maya", "first line\nsecond line"]
    assert output.blocks[1].locator.coordinates["physical_line_start"] == 2
    assert output.blocks[1].locator.coordinates["physical_line_end"] == 3
    assert output.blocks[2].locator.coordinates["physical_line_start"] == 4


def test_csv_inconsistent_column_counts_are_partial():
    data = b"a,b\n1,2\n3\n"
    output = DeterministicAdapter().parse(
        data, context(data, InputFamily.TABLE, "csv", name="table.csv")
    )
    assert output.status == ProcessingState.PARTIAL
    assert output.completeness[0].failed == 1


def test_html_keeps_visible_text_and_does_not_execute_or_fetch_content():
    data = (
        b"<html><head><title>Notice</title><script>fetch('https://bad.test')</script>"
        b"</head><body><p>Visible text</p><img src='https://bad.test/x'></body></html>"
    )
    output = DeterministicAdapter().parse(
        data, context(data, InputFamily.WEB_EMAIL, "html", name="notice.html")
    )
    assert output.status == ProcessingState.COMPLETE
    assert output.blocks[0].value["title"] == "Notice"
    assert output.blocks[0].text == "Notice\nVisible text"
    assert "bad.test" not in output.blocks[0].text


def test_email_attachment_is_listed_and_makes_result_partial():
    data = (
        b"From: a@example.test\r\nSubject: note\r\nMIME-Version: 1.0\r\n"
        b"Content-Type: multipart/mixed; boundary=x\r\n\r\n"
        b"--x\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nHello\r\n"
        b"--x\r\nContent-Type: application/octet-stream\r\n"
        b"Content-Disposition: attachment; filename=blob.bin\r\n\r\nabc\r\n--x--\r\n"
    )
    output = DeterministicAdapter().parse(
        data, context(data, InputFamily.WEB_EMAIL, "email", name="note.eml")
    )
    assert output.status == ProcessingState.PARTIAL
    inventory = next(block for block in output.blocks if block.kind == "email_attachment_inventory")
    assert inventory.value["filename"] == "blob.bin"
    assert inventory.value["parsed"] is False
    assert any(block.text == "Hello" for block in output.blocks)


def test_text_character_limit_is_enforced_before_parsing():
    data = b"too long"
    adapter = DeterministicAdapter(ParserLimits(max_text_characters=3))
    with pytest.raises(ValueError, match="character limit"):
        adapter.parse(data, context(data, InputFamily.CONVERSATION, "txt", name="note.txt"))


def test_corpus_conversation_jsonl_parses_as_ordered_turns():
    path = (
        Path(__file__).parents[3]
        / "data"
        / "prototype_corpus"
        / "sources"
        / "conversation"
        / "messages.jsonl"
    )
    data = path.read_bytes()
    detected = detect_input(
        data, declared_media_type="application/jsonl", source_metadata={"filename": path.name}
    )
    assert detected.family == InputFamily.STRUCTURED
    assert detected.subtype == "jsonl"
    output = DeterministicAdapter().parse(
        data, context(data, detected.family, detected.subtype, name=path.name)
    )
    assert len(output.blocks) == 18
    assert output.status == ProcessingState.COMPLETE
