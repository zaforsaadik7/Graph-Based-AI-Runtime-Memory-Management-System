import importlib.util
import json
import os
import struct
import wave
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

import pytest

from memory_service.core.contracts import (
    AuthorizationOutcome,
    CallerContext,
    ContentDigest,
    EffectiveAccess,
    IntakeReceipt,
    Locator,
    Operation,
    PrincipalContext,
    ProcessingState,
    Provenance,
    SourceItem,
)
from memory_service.core.parsing import isolated
from memory_service.core.parsing.archive_adapters import ArchiveAdapter
from memory_service.core.parsing.detection import detect_input
from memory_service.core.parsing.deterministic import DeterministicAdapter
from memory_service.core.parsing.document_adapters import DocumentAdapter
from memory_service.core.parsing.isolated import (
    ParserCapacityError,
    ParserWorkerError,
    parse_isolated,
    parser_capacity_slot,
)
from memory_service.core.parsing.models import (
    AdapterOutput,
    CompletenessLedger,
    InputFamily,
    ParseBlock,
    ParseContext,
    ParserLimits,
)
from memory_service.core.parsing.output_budget import ParserOutputBudgetExceeded
from memory_service.core.parsing.registry import AdapterRegistry, build_default_registry
from memory_service.core.parsing.service import ParserService
from memory_service.core.parsing.windows_launcher import AppContainerProfile
from memory_service.core.parsing.worker import _encode_json_bounded, _OutputLimitExceeded
from memory_service.core.source_intake import SourceRead

NOW = datetime(2026, 12, 3, tzinfo=UTC)


def _caller(operation: Operation = Operation.RECORD_READ) -> CallerContext:
    principal = PrincipalContext(
        principal_id="user:1",
        client_id="assistant",
        issuer="https://identity.example.test",
    )
    access = EffectiveAccess(
        outcome=AuthorizationOutcome.ALLOW,
        principal=principal,
        operation=operation,
        allowed_scope_ids=frozenset({"scope:test"}),
        policy_version="policy:v1",
        grant_epoch="epoch:v1",
        evaluated_at=NOW,
        reason_code="test_allow",
    )
    return CallerContext(request_id="request:test", principal=principal, access=access)


def _source(data: bytes, *, filename: str = "note.txt") -> SourceItem:
    return SourceItem(
        source_id="source:test",
        scope_id="scope:test",
        payload_ref="filecas://scope-test/digest",
        declared_media_type="text/plain",
        recorded_at=NOW,
        provenance=Provenance(kind="test"),
        content_digest=ContentDigest(algorithm="sha256", value=sha256(data).hexdigest()),
        source_metadata={"filename": filename},
    )


def _receipt() -> IntakeReceipt:
    return IntakeReceipt(
        intake_id="intake:test",
        source_id="source:test",
        processing_run_id="processing-run:reserved",
        scope_id="scope:test",
        request_fingerprint="a" * 64,
        received_at=NOW,
        status_updated_at=NOW,
    )


class _SourceIntake:
    def __init__(self, data: bytes, item: SourceItem | None = None):
        self.data = data
        self.item = item or _source(data)
        self.calls: list[tuple[str, str]] = []

    def read_source(self, *, caller: CallerContext, source_id: str, scope_id: str):
        self.calls.append((source_id, scope_id))
        assert caller.access.operation == Operation.RECORD_READ
        if source_id != self.item.source_id:
            raise LookupError("source not found in the authorized scope")
        assert scope_id == self.item.scope_id
        return SourceRead(item=self.item, stream=BytesIO(self.data))


class _TextAdapter:
    name = "test-text"
    version = "1.0"
    supported_routes = frozenset({(InputFamily.CONVERSATION, "txt")})

    def parse(self, data: bytes, context: ParseContext) -> AdapterOutput:
        block = ParseBlock(
            block_id="untrusted-adapter-id",
            kind="text",
            text=data.decode(),
            locator=Locator(kind="whole_source"),
            source_digest=context.digest,
            run_id=context.run_id,
            selector_version="text.v1",
        )
        return AdapterOutput(
            blocks=(block,),
            completeness=(
                CompletenessLedger(
                    unit_name="source",
                    expected=1,
                    attempted=1,
                    completed=1,
                    skipped=0,
                    failed=0,
                    verifiable=True,
                ),
            ),
            status=ProcessingState.COMPLETE,
        )


def _test_adapter_executor(adapter, data, context):
    """Explicit in-process hook for adapter contract unit tests only."""
    return adapter.parse(data, context)


def test_detects_content_type_even_when_extension_and_mime_are_wrong():
    result = detect_input(
        b"%PDF-1.7\nfixture",
        declared_media_type="image/png",
        source_metadata={"filename": "misleading.png"},
    )

    assert result.family == InputFamily.PDF
    assert result.subtype == "pdf"
    assert set(result.warnings) == {
        "filename_extension_conflicts_with_detected_content",
        "declared_media_type_conflicts_with_detected_content",
    }


@pytest.mark.parametrize(
    ("data", "filename", "family", "subtype"),
    [
        (b'{"x": 1}', "data.bin", InputFamily.STRUCTURED, "json"),
        (b"<root><x>1</x></root>", "data.txt", InputFamily.STRUCTURED, "xml"),
        (b"<html><body>hello</body></html>", "page.txt", InputFamily.WEB_EMAIL, "html"),
        (b"a,b\n1,2\n", "table.csv", InputFamily.TABLE, "csv"),
        (b"plain conversation", "note.txt", InputFamily.CONVERSATION, "txt"),
        (b"\x89PNG\r\n\x1a\n", "image.bin", InputFamily.IMAGE, "png"),
        (b"BM" + struct.pack("<IHHI", 14, 0, 0, 14), "image.bin", InputFamily.IMAGE, "bmp"),
        (b"RIFF\x00\x00\x00\x00WEBP", "image.bin", InputFamily.IMAGE, "webp"),
        (b"RIFF\x00\x00\x00\x00WAVE", "audio.bin", InputFamily.AUDIO, "wav"),
        (b"ID3\x04\x00", "voice.bin", InputFamily.AUDIO, "mp3"),
        (b"fLaC\x00", "voice.bin", InputFamily.AUDIO, "flac"),
        (b"OggS\x00", "voice.bin", InputFamily.AUDIO, "ogg"),
        (b"\x00\x00\x00\x18ftypM4A ", "voice.bin", InputFamily.AUDIO, "m4a"),
        (b"\x00\x00\x00\x18ftypmp42", "movie.bin", InputFamily.VIDEO, "mp4"),
        (b"\x1a\x45\xdf\xa3", "movie.webm", InputFamily.VIDEO, "webm"),
        (b"PK\x03\x04", "archive.zip", InputFamily.UNKNOWN, "zip_malformed"),
        (b"\x00\xff\x00", "unknown.bin", InputFamily.UNKNOWN, "binary"),
    ],
)
def test_detects_representative_signatures(data, filename, family, subtype):
    result = detect_input(
        data,
        declared_media_type="unknown",
        source_metadata={"filename": filename},
    )
    assert result.family == family
    assert result.subtype == subtype


def test_bmp_prefix_without_valid_size_and_pixel_offset_is_not_trusted():
    result = detect_input(
        b"BM garbage", declared_media_type="application/octet-stream", source_metadata={}
    )

    assert result.family == InputFamily.CONVERSATION
    assert result.subtype == "plain_text"


def test_router_uses_reserved_run_id_and_binds_output_to_source():
    data = b"remember this"
    intake = _SourceIntake(data)
    service = ParserService(
        intake,
        AdapterRegistry((_TextAdapter(),)),
        test_adapter_executor=_test_adapter_executor,
    )

    result = service.parse_accepted_source(
        caller=_caller(), receipt=_receipt(), scope_id="scope:test"
    )

    assert intake.calls == [("source:test", "scope:test")]
    assert result.processing_run.run_id == "processing-run:reserved"
    assert result.processing_run.status == ProcessingState.COMPLETE, result.processing_run.warnings
    assert result.blocks[0].source_digest == _source(data).content_digest
    assert result.blocks[0].run_id == result.processing_run.run_id
    assert result.blocks[0].block_id != "untrusted-adapter-id"
    assert result.is_complete()


def test_reprocessing_uses_a_fresh_deterministic_run_id():
    data = b"second attempt"
    service = ParserService(
        _SourceIntake(data),
        AdapterRegistry((_TextAdapter(),)),
        test_adapter_executor=_test_adapter_executor,
    )

    first = service.parse_accepted_source(
        caller=_caller(), receipt=_receipt(), scope_id="scope:test"
    )
    retry_a = service.parse_accepted_source(
        caller=_caller(), receipt=_receipt(), scope_id="scope:test", attempt_number=2
    )
    retry_b = service.parse_accepted_source(
        caller=_caller(), receipt=_receipt(), scope_id="scope:test", attempt_number=2
    )

    assert first.processing_run.run_id == "processing-run:reserved"
    assert retry_a.processing_run.run_id != first.processing_run.run_id
    assert retry_a.processing_run.run_id == retry_b.processing_run.run_id


def test_malformed_or_missing_completeness_cannot_be_reported_complete():
    class IncompleteAdapter(_TextAdapter):
        def parse(self, data: bytes, context: ParseContext) -> AdapterOutput:
            output = super().parse(data, context)
            return output.model_copy(update={"completeness": ()})

    service = ParserService(
        _SourceIntake(b"text"),
        AdapterRegistry((IncompleteAdapter(),)),
        test_adapter_executor=_test_adapter_executor,
    )
    result = service.parse_accepted_source(
        caller=_caller(), receipt=_receipt(), scope_id="scope:test"
    )

    assert result.processing_run.status == ProcessingState.PARTIAL
    assert not result.is_complete()


def test_over_limit_input_fails_without_calling_parser():
    class NeverCalled(_TextAdapter):
        def parse(self, data: bytes, context: ParseContext) -> AdapterOutput:
            raise AssertionError("adapter must not run on an over-limit source")

    data = b"0123456789"
    service = ParserService(
        _SourceIntake(data),
        AdapterRegistry((NeverCalled(),)),
        limits=ParserLimits(max_input_bytes=9),
        test_adapter_executor=_test_adapter_executor,
    )
    result = service.parse_accepted_source(
        caller=_caller(), receipt=_receipt(), scope_id="scope:test"
    )

    assert result.processing_run.status == ProcessingState.FAILED
    assert result.detection.subtype == "input_over_limit"
    assert result.blocks == ()


def test_adapter_output_budget_rejects_oversized_block_before_model_creation():
    data = b"x" * 2048
    source = _source(data)
    context = ParseContext(
        source_id=source.source_id,
        scope_id=source.scope_id,
        digest=source.content_digest,
        run_id="run:bounded-output",
        parser_version="1.0.0",
        source=source,
        detection=detect_input(data, declared_media_type="text/plain", source_metadata={}),
    )
    context.configure_output_budget(1024)

    with pytest.raises(ParserOutputBudgetExceeded, match="byte budget"):
        DeterministicAdapter(ParserLimits(max_output_bytes=1024)).parse(data, context)

    assert context.partial_output_blocks() == ()


def test_adapter_output_budget_retains_only_blocks_that_fit():
    record = b'{"text":"' + b"x" * 150 + b'"}\n'
    data = record * 8
    source = _source(data, filename="records.jsonl")
    context = ParseContext(
        source_id=source.source_id,
        scope_id=source.scope_id,
        digest=source.content_digest,
        run_id="run:bounded-jsonl-output",
        parser_version="1.0.0",
        source=source,
        detection=detect_input(
            data,
            declared_media_type="application/x-ndjson",
            source_metadata={"filename": "records.jsonl"},
        ),
    )
    context.configure_output_budget(1800)

    with pytest.raises(ParserOutputBudgetExceeded, match="byte budget"):
        DeterministicAdapter(ParserLimits(max_output_bytes=1800)).parse(data, context)

    retained_blocks = context.partial_output_blocks()
    assert 1 <= len(retained_blocks) < 8
    assert all(block.run_id == context.run_id for block in retained_blocks)


def test_wrong_source_digest_is_rejected_before_adapter_output_is_accepted():
    class WrongDigestAdapter(_TextAdapter):
        def parse(self, data: bytes, context: ParseContext) -> AdapterOutput:
            output = super().parse(data, context)
            wrong = ContentDigest(algorithm="sha256", value="0" * 64)
            return output.model_copy(
                update={"blocks": (output.blocks[0].model_copy(update={"source_digest": wrong}),)}
            )

    service = ParserService(
        _SourceIntake(b"text"),
        AdapterRegistry((WrongDigestAdapter(),)),
        test_adapter_executor=_test_adapter_executor,
    )
    result = service.parse_accepted_source(
        caller=_caller(), receipt=_receipt(), scope_id="scope:test"
    )

    assert result.processing_run.status == ProcessingState.FAILED
    assert result.blocks == ()
    assert "adapter_error:ParserSourceIntegrityError" in result.processing_run.warnings


def test_receipt_mismatch_is_rejected_before_source_read():
    intake = _SourceIntake(b"text")
    service = ParserService(
        intake,
        AdapterRegistry((_TextAdapter(),)),
        test_adapter_executor=_test_adapter_executor,
    )
    mismatched = _receipt().model_copy(update={"source_id": "source:other"})

    with pytest.raises(LookupError):
        service.parse_accepted_source(caller=_caller(), receipt=mismatched, scope_id="scope:test")
    assert intake.calls == [("source:other", "scope:test")]


def test_adapter_registry_rejects_duplicate_family_routes():
    class OtherTextAdapter(_TextAdapter):
        name = "other-text"

    with pytest.raises(ValueError, match="duplicate parser route"):
        AdapterRegistry((_TextAdapter(), OtherTextAdapter()))


def test_default_registry_contains_deterministic_and_installed_document_routes():
    routes = build_default_registry().routes()

    assert routes["structured/json"] == "stdlib-safe-structured-parser"
    assert routes["conversation/*"] == "stdlib-safe-structured-parser"
    assert routes["pdf/pdf"] == "local-document-parsers"
    assert routes["document/docx"] == "local-document-parsers"
    assert routes["table/xlsx"] == "local-document-parsers"


def test_service_isolates_docx_and_returns_authoritative_result():
    docx = pytest.importorskip("docx")
    document = docx.Document()
    document.add_paragraph("isolated document text")
    buffer = BytesIO()
    document.save(buffer)
    data = buffer.getvalue()
    service = ParserService(
        _SourceIntake(data, _source(data, filename="fixture.docx")),
        AdapterRegistry((DocumentAdapter(),)),
        limits=ParserLimits(max_parser_seconds=10),
    )

    result = service.parse_accepted_source(
        caller=_caller(), receipt=_receipt(), scope_id="scope:test"
    )

    assert result.processing_run.status == ProcessingState.COMPLETE, result.processing_run.warnings
    assert result.blocks[0].text == "isolated document text"


def test_service_isolates_archive_and_routes_member_through_safe_adapter():
    archive = BytesIO()
    with ZipFile(archive, "w", ZIP_DEFLATED) as zip_file:
        zip_file.writestr("messages/note.txt", "inside archive")
    data = archive.getvalue()
    member_registry = build_default_registry(include_archives=False)
    service = ParserService(
        _SourceIntake(data, _source(data, filename="bundle.zip")),
        AdapterRegistry((ArchiveAdapter(registry=member_registry),)),
        limits=ParserLimits(max_parser_seconds=10),
    )

    result = service.parse_accepted_source(
        caller=_caller(), receipt=_receipt(), scope_id="scope:test"
    )

    assert result.processing_run.status == ProcessingState.COMPLETE, result.processing_run.warnings
    assert result.blocks[0].text == "inside archive"
    assert result.blocks[0].locator.coordinates["member_path"] == "messages/note.txt"


def test_archive_worker_preserves_explicit_pyav_opt_in_for_media_members():
    pytest.importorskip("av")
    audio = BytesIO()
    with wave.open(audio, "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(8000)
        stream.writeframes(b"\x00\x00" * 8000)
    archive = BytesIO()
    with ZipFile(archive, "w", ZIP_STORED) as zip_file:
        zip_file.writestr("voice.wav", audio.getvalue())
    data = archive.getvalue()
    member_registry = build_default_registry(include_archives=False, include_pyav_media=True)
    adapter = ArchiveAdapter(registry=member_registry)
    service = ParserService(
        _SourceIntake(data, _source(data, filename="bundle.zip")),
        AdapterRegistry((adapter,)),
    )

    result = service.parse_accepted_source(
        caller=_caller(), receipt=_receipt(), scope_id="scope:test"
    )

    assert result.processing_run.status == ProcessingState.PARTIAL
    assert any(block.kind == "audio_stream_metadata" for block in result.blocks), (
        result.processing_run.warnings,
        tuple(block.kind for block in result.blocks),
    )


def test_isolated_worker_rejects_unregistered_adapter():
    data = b"x"
    source = _source(data)
    context = ParseContext(
        source_id=source.source_id,
        scope_id=source.scope_id,
        digest=source.content_digest,
        run_id="run:test",
        parser_version="1",
        source=source,
        detection=detect_input(data, declared_media_type="text/plain", source_metadata={}),
    )

    with pytest.raises(ParserWorkerError, match="no registered isolated worker"):
        parse_isolated(_TextAdapter(), data, context, ParserLimits())


def test_parser_worker_fails_closed_without_windows_isolation(monkeypatch):
    data = b"hello"
    source = _source(data)
    context = ParseContext(
        source_id=source.source_id,
        scope_id=source.scope_id,
        digest=source.content_digest,
        run_id="run:test",
        parser_version="1",
        source=source,
        detection=detect_input(data, declared_media_type="text/plain", source_metadata={}),
    )
    monkeypatch.setattr(isolated.os, "name", "posix")

    with pytest.raises(ParserWorkerError, match="no validated parser isolation provider"):
        parse_isolated(DocumentAdapter(), data, context, ParserLimits())


@pytest.mark.skipif(os.name != "nt", reason="requires Windows parser runtime selection")
@pytest.mark.parametrize(
    ("invalid_runtime", "reason"),
    (
        ("unknown ID", "runtime is not approved"),
        ("missing executable", "no valid windowless executable"),
        ("missing packages", "no valid package directory"),
        ("missing worker module", "no valid source entry point"),
        ("different environment", "must run from the approved prototype environment"),
    ),
)
def test_invalid_parser_runtime_stops_before_worker_setup(
    monkeypatch, tmp_path, invalid_runtime, reason
):
    runtime_id = isolated._BASELINE_RUNTIME_ID
    source = tmp_path / "src" / "memory_service" / "core" / "parsing" / "isolated.py"
    source.parent.mkdir(parents=True)
    if invalid_runtime != "missing worker module":
        source.with_name("worker.py").touch()
    environment = tmp_path / ".venv"
    if invalid_runtime != "missing packages":
        (environment / "Lib" / "site-packages").mkdir(parents=True)
    monkeypatch.setattr(isolated, "__file__", str(source))
    monkeypatch.setattr(isolated.sys, "prefix", str(environment))
    if invalid_runtime == "unknown ID":
        runtime_id = "unapproved-internal-test"
    elif invalid_runtime == "missing executable":
        monkeypatch.setattr(isolated.sys, "base_prefix", str(tmp_path))
    elif invalid_runtime == "different environment":
        other_environment = tmp_path / "other-environment"
        (other_environment / "Lib" / "site-packages").mkdir(parents=True)
        monkeypatch.setattr(isolated.sys, "prefix", str(other_environment))

    def unexpected_setup(*args, **kwargs):
        pytest.fail("invalid runtime reached profile, IPC, or worker setup")

    cached_profile = AppContainerProfile("test-sid", tmp_path, ())
    profiles = {} if invalid_runtime == "different environment" else {runtime_id: cached_profile}
    monkeypatch.setattr(isolated, "_PROFILES", profiles)
    monkeypatch.setattr(isolated, "_get_profile", unexpected_setup)
    monkeypatch.setattr(isolated, "WindowsNamedPipeServer", unexpected_setup)
    monkeypatch.setattr(isolated, "create_worker_process", unexpected_setup)
    with pytest.raises(ParserWorkerError, match=reason):
        isolated.parse_source_isolated(
            b"runtime validation",
            declared_media_type="text/plain",
            source_metadata={},
            limits=ParserLimits(),
            runtime_id=runtime_id,
        )


@pytest.mark.skipif(os.name != "nt", reason="requires Windows parser runtime selection")
def test_cached_profile_must_match_approved_runtime_roots(monkeypatch, tmp_path):
    wrong_profile = AppContainerProfile("test-sid", tmp_path, (tmp_path,))
    monkeypatch.setattr(isolated, "_PROFILES", {isolated._BASELINE_RUNTIME_ID: wrong_profile})

    def unexpected_launch(*args, **kwargs):
        pytest.fail("mismatched AppContainer profile reached IPC or worker setup")

    monkeypatch.setattr(isolated, "WindowsNamedPipeServer", unexpected_launch)
    monkeypatch.setattr(isolated, "create_worker_process", unexpected_launch)
    with pytest.raises(ParserWorkerError, match="profile does not match"):
        isolated.parse_source_isolated(
            b"cached profile validation",
            declared_media_type="text/plain",
            source_metadata={},
            limits=ParserLimits(),
        )


@pytest.mark.skipif(os.name != "nt", reason="requires Windows parser runtime selection")
def test_service_reports_failed_run_when_approved_runtime_is_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(isolated.sys, "base_prefix", str(tmp_path))
    text = b"readable source with unavailable worker"
    service = ParserService(_SourceIntake(text), build_default_registry())

    result = service.parse_accepted_source(
        caller=_caller(), receipt=_receipt(), scope_id="scope:test"
    )

    assert result.processing_run.status == ProcessingState.FAILED
    assert result.detection.subtype == "worker_failed"
    assert "parser_worker_error:ParserWorkerError" in result.processing_run.warnings
    assert result.blocks == ()


def test_parser_capacity_has_two_slots_and_rejects_without_queueing():
    with parser_capacity_slot(), parser_capacity_slot():
        with pytest.raises(ParserCapacityError, match="capacity is full"):
            with parser_capacity_slot():
                pytest.fail("third parser must not wait or start")

    with parser_capacity_slot():
        pass


def test_worker_response_frame_rejects_truncation_oversize_and_duplicate_keys():
    valid = b'{"protocol":"m6.parser.worker.v1"}'
    framed = struct.pack(">I", len(valid)) + valid
    assert isolated._decode_response(framed, 128)["protocol"] == "m6.parser.worker.v1"

    with pytest.raises(ParserWorkerError, match="frame is invalid or oversized"):
        isolated._decode_response(struct.pack(">I", 129) + valid, 128)
    with pytest.raises(ParserWorkerError, match="invalid JSON"):
        duplicated = b'{"protocol":"one","protocol":"two"}'
        isolated._decode_response(struct.pack(">I", len(duplicated)) + duplicated, 128)


def test_worker_json_encoder_bounds_output_and_preserves_unicode():
    payload = {"text": 'quote: "; slash: \\; newline:\n; snowman: ☃', "items": [1, True, None]}
    expected = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    assert _encode_json_bounded(payload, len(expected)) == expected
    with pytest.raises(_OutputLimitExceeded):
        _encode_json_bounded({"text": "x" * 100_000}, 64)


def test_default_registry_requires_explicit_pyav_opt_in():
    default_routes = build_default_registry().routes()
    assert "audio/wav" not in default_routes
    assert "video/mp4" not in default_routes

    if importlib.util.find_spec("av") is not None:
        opted_in_routes = build_default_registry(include_pyav_media=True).routes()
        assert opted_in_routes["audio/wav"] == "bounded-pyav-media-inspector"
