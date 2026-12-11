import json
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

import pytest

from memory_service.core.contracts import (
    ContentDigest,
    Locator,
    Operation,
    ProcessingState,
    Provenance,
)
from memory_service.core.extraction.evidence import (
    EvidenceIntegrityError,
    EvidenceVerificationService,
)
from memory_service.core.parsing.models import InputFamily
from memory_service.core.parsing.registry import build_default_registry
from memory_service.core.parsing.service import ParserService
from memory_service.core.source_intake import IntakeDeniedError, SourceIntakeService, SourceRead
from memory_service.core.source_store import ContentAddressedFileStore

from .test_m6_source_intake_integration import _caller, _MemoryRepository

_SCOPE = "scope:m6"
_READ = _caller(Operation.RECORD_READ)
_WRITE = _caller(Operation.MEMORY_WRITE)


@pytest.fixture
def pipeline(tmp_path):
    intake = SourceIntakeService(
        ContentAddressedFileStore(
            tmp_path / "source-store",
            repository_root=Path(__file__).parents[3],
        ),
        _MemoryRepository(),
    )

    def parse(data, **kwargs):
        receipt = _accept(intake, data, **kwargs)
        parser = ParserService(
            intake,
            build_default_registry(),
            test_adapter_executor=lambda adapter, body, context: adapter.parse(body, context),
        )
        return parser.parse_accepted_source(caller=_READ, receipt=receipt, scope_id=_SCOPE)

    return intake, parse


def _accept(intake, data, *, filename="note.txt", media="text/plain", key=None):
    return intake.accept(
        caller=_WRITE,
        scope_id=_SCOPE,
        idempotency_key=key or filename,
        stream=BytesIO(data),
        declared_media_type=media,
        provenance=Provenance(kind="m7_test"),
        source_metadata={"filename": filename} if filename else {},
    )


def _service(intake, **kwargs):
    return EvidenceVerificationService(
        intake, ParserService(intake, build_default_registry()), **kwargs
    )


def _verify(intake, parsed, **kwargs):
    return _service(intake)._verify_parser_result(
        **{
            "caller": _READ,
            "source_id": parsed.source_id,
            "scope_id": _SCOPE,
            "parsed": parsed,
            **kwargs,
        }
    )


def _turn(text, **metadata):
    return json.dumps({**metadata, "text": text}, ensure_ascii=False).encode("utf-8")


def _jsonl(parse, data, **kwargs):
    return parse(data, filename="turns.jsonl", media="application/jsonl", **kwargs)


def _with_blocks(parsed, blocks):
    return parsed.model_copy(
        update={
            "blocks": tuple(blocks),
            "processing_run": parsed.processing_run.model_copy(
                update={
                    "output_ids": tuple(block.block_id for block in blocks),
                }
            ),
        }
    )


def _assert_exact(data, outcome, expected):
    assert outcome.reason is None
    evidence = outcome.evidence
    assert evidence is not None and evidence.text == expected
    assert evidence.selector_version == "m7-utf8-evidence.v1"
    coordinates = evidence.locator.coordinates
    assert data[coordinates["byte_start"] : coordinates["byte_end"]] == expected.encode("utf-8")
    return coordinates


@pytest.mark.parametrize("filename", ["note.txt", ""])
def test_plain_and_pasted_text_preserve_multilingual_bytes_and_line_endings(pipeline, filename):
    intake, _ = pipeline
    text = "পরীক্ষা 🙂 / e\u0301\r\nপরীক্ষা 🙂\n"
    data = text.encode("utf-8")
    receipt = _accept(intake, data, filename=filename, key="plain-test")
    verifier = _service(intake)
    inputs = {"caller": _READ, "intake_id": receipt.intake_id, "scope_id": _SCOPE}
    result = verifier.verify_accepted_source(**inputs)
    assert result.status == "verified" and result.source_bytes_verified
    assert result.source_id == receipt.source_id
    assert result.parser_run.run_id == receipt.processing_run_id
    (outcome,) = result.blocks
    assert outcome.evidence.locator.kind == "source_byte_range"
    assert _assert_exact(data, outcome, text) == {"byte_start": 0, "byte_end": len(data)}
    assert result.blocks == verifier.verify_accepted_source(**inputs).blocks
    retried = verifier.verify_accepted_source(**inputs, attempt_number=2)
    assert retried.status == "verified" and retried.parser_run.run_id != result.parser_run.run_id
    assert retried.blocks[0].unit_id != outcome.unit_id
    assert text not in repr(result)


def test_real_conversation_worker_distinguishes_repeated_text_by_raw_field_position(pipeline):
    intake, _ = pipeline
    text = "বাংলা 🙂"
    first = _turn(text, source_id="turn-1", speaker="মায়া", recorded_at="2026-01-08T09:00+06:00")
    second = _turn(text, source_id="turn-2", speaker=text)
    data = b"\r\n" + first + b"\r\n\r\n" + second
    receipt = _accept(intake, data, filename="turns.jsonl", media="application/jsonl")
    result = _service(intake).verify_accepted_source(
        caller=_READ,
        intake_id=receipt.intake_id,
        scope_id=_SCOPE,
    )
    assert result.status == "verified"
    first_outcome, second_outcome = result.blocks
    first_fields = _assert_exact(data, first_outcome, text)
    second_fields = _assert_exact(data, second_outcome, text)
    assert first_fields["record_index"] == 1 and second_fields["record_index"] == 3
    assert first_fields["byte_start"] < second_fields["byte_start"]
    assert second_fields["byte_start"] == data.rfind(text.encode("utf-8"))
    assert first_outcome.unit_id != second_outcome.unit_id
    assert first_outcome.evidence.authored_speaker == "মায়া"
    assert first_outcome.evidence.authored_recorded_at == "2026-01-08T09:00+06:00"
    assert second_outcome.evidence.authored_source_id == "turn-2"
    assert second_outcome.evidence.authored_recorded_at is None
    assert result.source_id != "turn-1"


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16", "utf-16-be"])
def test_bom_and_utf16_positions_do_not_become_exact_evidence(pipeline, encoding):
    intake, parse = pipeline
    data = '{"text":"বাংলা"}\n'.encode(encoding)
    if encoding == "utf-16-be":
        data = b"\xfe\xff" + data
    parsed = _jsonl(parse, data)
    result = _verify(intake, parsed)
    assert result.source_bytes_verified and not result.blocks
    if encoding == "utf-16":
        # The current M6 detector reads the little-endian BOM as an MP3 prefix.
        assert parsed.detection.subtype == "mp3"
        assert result.status == "source_only" and result.reasons == ("parser_unsupported",)
    else:
        assert parsed.processing_run.status == ProcessingState.COMPLETE
        assert result.status == "pending" and result.reasons == ("unsupported_source_encoding",)


def test_non_utf8_result_cannot_be_made_eligible_by_a_text_route_label(pipeline):
    intake, parse = pipeline
    parsed = parse(b"hello\xff")
    template = parse(b"hello UTF-8", key="valid-source")
    fabricated = parsed.model_copy(
        update={
            "detection": template.detection,
            "processing_run": template.processing_run.model_copy(
                update={
                    "source_id": parsed.source_id,
                    "output_ids": (),
                }
            ),
        }
    )
    result = _verify(intake, fabricated)
    assert result.reasons == ("invalid_utf8_source",) and not result.blocks


@pytest.mark.parametrize(
    "unmapped",
    [
        b'{"text":"line\\nbreak"}',
        b'{"text":"\\u09ac"}',
        b'{"text":"a\\"b"}',
        b'{"text":"contains \\\\"}',
    ],
)
def test_escaped_text_field_does_not_invent_exact_offsets(pipeline, unmapped):
    intake, parse = pipeline
    data = unmapped + b"\n" + _turn("literal sibling")
    result = _verify(intake, _jsonl(parse, data))
    assert result.status == "partial"
    first, sibling = result.blocks
    assert first.evidence is None and first.reason == "escaped_text_field_requires_mapping"
    _assert_exact(data, sibling, "literal sibling")


@pytest.mark.parametrize(
    "unsafe_line",
    [
        b'{"text":"first","text":"second"}',
        b'{"text":"present","speaker":null}',
        b'{"text":"present","unrecognized":"field"}',
        b'{"text":"present","speak\\u0065r":"a","speaker":"b"}',
        b'{"text":"present","source_id":"  "}',
    ],
)
def test_duplicate_keys_and_unsupported_turn_fields_are_pending(pipeline, unsafe_line):
    intake, parse = pipeline
    result = _verify(intake, _jsonl(parse, unsafe_line))
    assert result.status == "pending"
    (outcome,) = result.blocks
    assert outcome.evidence is None and outcome.reason == "unverified_conversation_record"


def test_unpaired_surrogate_never_escapes_as_evidence(pipeline):
    intake, parse = pipeline
    data = b'{"text":"\\ud800"}\n{"text":"sibling"}'
    parsed = _jsonl(parse, data)
    assert parsed.processing_run.status == ProcessingState.FAILED
    result = _verify(intake, parsed)
    assert result.reasons == ("parser_failed",) and not result.blocks

    # A future parser might retain the safe sibling without serializing the malformed line.
    safe = _jsonl(parse, b'\n{"text":"sibling"}', key="same-sibling")
    (block,) = safe.blocks
    shifted = block.model_copy(
        update={
            "source_digest": parsed.source_digest,
            "run_id": parsed.processing_run.run_id,
            "locator": Locator(
                kind="jsonl_record",
                coordinates={
                    "record_index": 1,
                    "byte_start": data.index(b"\n") + 1,
                    "byte_end": len(data),
                },
            ),
        }
    )
    run = safe.processing_run.model_copy(
        update={
            "status": ProcessingState.PARTIAL,
            "run_id": parsed.processing_run.run_id,
            "source_id": parsed.source_id,
            "output_ids": (shifted.block_id,),
        }
    )
    partial = parsed.model_copy(
        update={
            "detection": safe.detection,
            "processing_run": run,
            "blocks": (shifted,),
        }
    )
    result = _verify(intake, partial)
    assert result.status == "partial"
    _assert_exact(data, result.blocks[0], "sibling")


def test_duplicate_authored_ids_remain_ambiguous_even_if_parser_omits_one(pipeline):
    intake, parse = pipeline
    data = b"\n".join(
        [
            _turn("first", source_id="same"),
            _turn("second", source_id="same"),
            _turn("third", source_id="distinct"),
        ]
    )
    parsed = _jsonl(parse, data)
    first, _, third = parsed.blocks
    result = _verify(intake, _with_blocks(parsed, (first, third)))
    assert result.status == "partial"
    blocked, sibling = result.blocks
    assert blocked.evidence is None and blocked.reason == "duplicate_authored_turn_id"
    _assert_exact(data, sibling, "third")


def test_reordered_blocks_cannot_be_reported_as_source_order(pipeline):
    intake, parse = pipeline
    parsed = _jsonl(parse, _turn("repeated") + b"\n" + _turn("repeated"))
    reordered = _with_blocks(parsed, tuple(reversed(parsed.blocks)))
    result = _verify(intake, reordered)
    assert result.status == "pending" and not result.blocks
    assert result.reasons == ("jsonl_blocks_out_of_source_order",)


def test_unicode_line_separator_cannot_be_used_as_physical_jsonl_delimiter(pipeline):
    intake, parse = pipeline
    data = b"\n".join([_turn("first"), _turn("contains\u2028separator"), _turn("last")])
    result = _verify(intake, _jsonl(parse, data))
    assert result.status == "partial"
    _assert_exact(data, result.blocks[0], "first")
    assert all(outcome.evidence is None for outcome in result.blocks[1:])


def test_partial_and_missing_parser_blocks_do_not_claim_complete_coverage(pipeline):
    intake, parse = pipeline
    partial = b'{"text":"first"}\n{"text":broken}\n{"text":"third"}'
    parsed = _jsonl(parse, partial, key="partial-parser")
    assert parsed.processing_run.status == ProcessingState.PARTIAL
    result = _verify(intake, parsed)
    assert result.status == "partial" and "parser_coverage_incomplete" in result.reasons
    assert result.parser_completeness[0].failed == 1
    _assert_exact(partial, result.blocks[1], "third")

    successful = b'{"text":"first"}\n{"text":"late fact"}'
    parsed = _jsonl(parse, successful, key="complete-parser")
    ledger = parsed.completeness[0].model_copy(
        update={
            "expected": 1,
            "attempted": 1,
            "completed": 1,
        }
    )
    incomplete = _with_blocks(parsed, parsed.blocks[:1]).model_copy(
        update={"completeness": (ledger,)}
    )
    assert incomplete.is_complete()
    result = _verify(intake, incomplete)
    assert result.status == "partial" and "source_units_not_fully_verified" in result.reasons
    _assert_exact(successful, result.blocks[0], "first")


@pytest.mark.parametrize(
    "fault", ["byte_start", "byte_end", "record_index", "selector", "text", "value"]
)
def test_forged_jsonl_block_does_not_affect_verified_sibling(pipeline, fault):
    intake, parse = pipeline
    data = _turn("বাংলা") + b"\n" + _turn("different")
    parsed = _jsonl(parse, data)
    first, sibling = parsed.blocks
    if fault in {"byte_start", "byte_end", "record_index"}:
        coordinates = dict(first.locator.coordinates)
        coordinates[fault] = True if fault == "record_index" else 1
        change = {"locator": Locator(kind=first.locator.kind, coordinates=coordinates)}
    else:
        change = {
            "selector": {"selector_version": "new-unknown-selector"},
            "text": {"text": '{"text":"different"}'},
            "value": {"value": {"text": "different"}},
        }[fault]
    result = _verify(intake, _with_blocks(parsed, (first.model_copy(update=change), sibling)))
    assert result.status == "partial" and result.blocks[0].evidence is None
    _assert_exact(data, result.blocks[1], "different")


@pytest.mark.parametrize(
    "fault",
    [
        "wrong_source",
        "wrong_scope",
        "digest",
        "run_source",
        "block_run",
        "block_digest",
        "missing_manifest",
        "duplicate_manifest",
    ],
)
def test_scope_digest_run_and_manifest_mismatches_fail_closed(pipeline, fault):
    intake, parse = pipeline
    parsed = parse(b"same bytes", key="first")
    other = parse(b"same bytes", key="second")
    (block,) = parsed.blocks
    run = parsed.processing_run
    fake_digest = ContentDigest(algorithm="sha256", value="a" * 64)
    mutated = {
        "wrong_source": other,
        "wrong_scope": parsed.model_copy(update={"scope_id": "scope:other"}),
        "digest": parsed.model_copy(update={"source_digest": fake_digest}),
        "run_source": parsed.model_copy(
            update={
                "processing_run": run.model_copy(update={"source_id": other.source_id}),
            }
        ),
        "block_run": _with_blocks(parsed, (block.model_copy(update={"run_id": "wrong-run"}),)),
        "block_digest": _with_blocks(
            parsed, (block.model_copy(update={"source_digest": fake_digest}),)
        ),
        "missing_manifest": parsed.model_copy(
            update={
                "processing_run": run.model_copy(update={"output_ids": ()}),
            }
        ),
        "duplicate_manifest": _with_blocks(parsed, (block, block)),
    }[fault]
    with pytest.raises(EvidenceIntegrityError):
        _verify(intake, mutated, source_id=parsed.source_id)


def test_m5_checks_authorization_before_repository_or_untrusted_result_is_used(
    pipeline, monkeypatch
):
    intake, parse = pipeline
    parsed = parse(b"private note")

    def unexpected_lookup(*args):
        pytest.fail("unauthorized read reached the repository")

    monkeypatch.setattr(intake.repository, "get_source", unexpected_lookup)
    with pytest.raises(IntakeDeniedError):
        _verify(intake, parsed, caller=_WRITE)
    with pytest.raises(IntakeDeniedError):
        _verify(intake, parsed, scope_id="scope:other")


def test_public_entry_point_requires_an_authorized_saved_receipt_before_parsing(
    pipeline, monkeypatch
):
    intake, _ = pipeline
    receipt = _accept(intake, b"private note")
    verifier = _service(intake)

    def unexpected_parse(**kwargs):
        pytest.fail("an unauthorized or unknown receipt reached the parser")

    monkeypatch.setattr(
        ParserService, "parse_accepted_source", lambda self, **kw: unexpected_parse()
    )
    with pytest.raises(IntakeDeniedError):
        verifier.verify_accepted_source(caller=_WRITE, intake_id=receipt.intake_id, scope_id=_SCOPE)
    with pytest.raises(LookupError):
        verifier.verify_accepted_source(caller=_READ, intake_id="fabricated", scope_id=_SCOPE)
    other_scope_reader = _READ.model_copy(
        update={
            "access": _READ.access.model_copy(
                update={
                    "allowed_scope_ids": frozenset({_SCOPE, "scope:other"}),
                }
            )
        }
    )
    with pytest.raises(LookupError):
        verifier.verify_accepted_source(
            caller=other_scope_reader,
            intake_id=receipt.intake_id,
            scope_id="scope:other",
        )
    with pytest.raises(TypeError):
        verifier.verify_accepted_source(
            caller=_READ,
            intake_id=receipt.intake_id,
            scope_id=_SCOPE,
            parsed={},
        )


def test_m7_rechecks_bytes_after_m5_opens_the_stream(pipeline, monkeypatch):
    intake, parse = pipeline
    parsed = parse(b"original byte sequence")
    item = intake.repository.get_source(parsed.source_id, _SCOPE)
    stream = BytesIO(b"changed after open")
    monkeypatch.setattr(intake, "read_source", lambda **_: SourceRead(item, stream))
    with pytest.raises(EvidenceIntegrityError, match="readback"):
        _verify(intake, parsed)
    assert stream.closed


def test_byte_and_unit_limits_are_visible_without_evidence(pipeline):
    intake, parse = pipeline
    parsed = _jsonl(parse, _turn("one") + b"\n" + _turn("two"))
    inputs = {"caller": _READ, "source_id": parsed.source_id, "scope_id": _SCOPE, "parsed": parsed}
    size_limited = _service(intake, max_source_bytes=1)._verify_parser_result(**inputs)
    assert size_limited.reasons == ("source_byte_limit",) and not size_limited.source_bytes_verified
    unit_limited = _service(intake, max_units=1)._verify_parser_result(**inputs)
    assert unit_limited.reasons == ("parser_unit_limit",) and not unit_limited.blocks
    inputs["parsed"] = _with_blocks(parsed, parsed.blocks[:1])
    source_limited = _service(intake, max_units=1)._verify_parser_result(**inputs)
    assert source_limited.reasons == ("source_unit_limit",) and not source_limited.blocks


@pytest.mark.parametrize(
    "family,subtype",
    [
        (InputFamily.CONVERSATION, "markdown"),
        (InputFamily.STRUCTURED, "json"),
        (InputFamily.TABLE, "xlsx"),
        (InputFamily.DOCUMENT, "docx"),
        (InputFamily.PDF, "pdf"),
        (InputFamily.IMAGE, "png"),
        (InputFamily.AUDIO, "wav"),
        (InputFamily.VIDEO, "mp4"),
        (InputFamily.CODE, "python"),
        (InputFamily.ARCHIVE, "zip"),
        (InputFamily.WEB_EMAIL, "email"),
        (InputFamily.UNKNOWN, "binary"),
    ],
)
def test_unverified_routes_remain_source_only(pipeline, family, subtype):
    intake, parse = pipeline
    parsed = parse(b"generic source preserved exactly")
    modeled = parsed.model_copy(
        update={
            "detection": parsed.detection.model_copy(
                update={
                    "family": family,
                    "subtype": subtype,
                }
            )
        }
    )
    result = _verify(intake, modeled)
    assert result.status == "source_only" and result.source_bytes_verified
    assert result.reasons == ("route_has_no_verified_selector",) and not result.blocks


@pytest.mark.parametrize(
    "status,expected",
    [
        (ProcessingState.FAILED, "pending"),
        (ProcessingState.RUNNING, "pending"),
        (ProcessingState.UNSUPPORTED, "source_only"),
    ],
)
def test_parser_status_is_retained_and_does_not_promote_any_text(pipeline, status, expected):
    intake, parse = pipeline
    parsed = parse(b"source stays readable")
    run = parsed.processing_run.model_copy(
        update={
            "status": status,
            "finished_at": None if status == ProcessingState.RUNNING else datetime.now(UTC),
        }
    )
    result = _verify(intake, parsed.model_copy(update={"processing_run": run}))
    assert result.status == expected and result.source_bytes_verified
    assert result.reasons == (f"parser_{status.value}",) and not result.blocks


def test_unknown_schema_or_parser_version_does_not_reuse_a_selector(pipeline):
    intake, parse = pipeline
    parsed = parse(b"source stays readable")
    for changed, reason in [
        ({"result_schema_version": "future-schema"}, "unverified_parser_result_schema"),
        (
            {"processing_run": parsed.processing_run.model_copy(update={"tool_version": "2.0"})},
            "unverified_parser_route",
        ),
    ]:
        result = _verify(intake, parsed.model_copy(update=changed))
        assert result.status == "pending" and result.reasons == (reason,) and not result.blocks


@pytest.mark.parametrize(
    ("data", "filename", "media", "status"),
    [
        (
            b"<svg xmlns='http://www.w3.org/2000/svg'/>",
            "source.svg",
            "image/svg+xml",
            "source_only",
        ),
        (b"%PDF-1.7\ntruncated file", "source.pdf", "application/pdf", "pending"),
        (b"\x00\xfe\x03", "source.bin", "application/octet-stream", "source_only"),
    ],
)
def test_windows_worker_fallback_preserves_original_without_exact_text(
    pipeline,
    data,
    filename,
    media,
    status,
):
    intake, _ = pipeline
    receipt = _accept(intake, data, filename=filename, media=media)
    result = _service(intake).verify_accepted_source(
        caller=_READ,
        intake_id=receipt.intake_id,
        scope_id=_SCOPE,
    )
    assert result.status == status and result.source_bytes_verified and not result.blocks
    saved = intake.read_source(caller=_READ, source_id=receipt.source_id, scope_id=_SCOPE)
    assert saved.item.declared_media_type == media
    assert saved.item.source_metadata["filename"] == filename
    with saved.stream as original:
        assert original.read() == data
