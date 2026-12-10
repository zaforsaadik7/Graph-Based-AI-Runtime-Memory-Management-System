import os
import sys
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from threading import Lock

import pytest

from memory_service.core.contracts import (
    AuthorizationOutcome,
    CallerContext,
    ContentDigest,
    EffectiveAccess,
    IntakeReceipt,
    Operation,
    PrincipalContext,
    ProcessingState,
    Provenance,
    SourceItem,
)
from memory_service.core.parsing import isolated
from memory_service.core.parsing.models import InputFamily, ParserLimits
from memory_service.core.parsing.registry import build_default_registry
from memory_service.core.parsing.service import ParserService
from memory_service.core.parsing.windows_launcher import (
    DOCLING_RUNTIME_ID,
    DOCVORTEX_RUNTIME_ID,
    PPOCR_RUNTIME_ID,
    SILERO_RUNTIME_ID,
    TREE_SITTER_RUNTIME_ID,
    UNSTRUCTURED_RUNTIME_ID,
)
from memory_service.core.source_intake import SourceIntakeService
from memory_service.core.source_store import ContentAddressedFileStore

NOW = datetime(2026, 12, 3, tzinfo=UTC)
REPOSITORY_ROOT = Path(__file__).parents[3]
CORPUS_SOURCES = REPOSITORY_ROOT / "data" / "prototype_corpus" / "sources"


class _MemoryRepository:
    def __init__(self):
        self.receipts: dict[str, IntakeReceipt] = {}
        self.sources: dict[str, SourceItem] = {}
        self.lock = Lock()

    def get_receipt(self, intake_id):
        return self.receipts.get(intake_id)

    def save_receipt_and_source(self, receipt, source):
        with self.lock:
            self.receipts[receipt.intake_id] = receipt
            self.sources[source.source_id] = source
            return receipt

    def get_source(self, source_id, scope_id):
        source = self.sources.get(source_id)
        return source if source and source.scope_id == scope_id else None

    def has_payload_reference(self, payload_ref):
        return any(item.payload_ref == payload_ref for item in self.sources.values())


class _StaticIntake:
    def __init__(self, data, item):
        self.data = data
        self.item = item

    def read_source(self, *, caller, source_id, scope_id):
        assert caller.access.operation == Operation.RECORD_READ
        assert source_id == self.item.source_id and scope_id == self.item.scope_id
        return type("AuthorizedSourceRead", (), {"item": self.item, "stream": BytesIO(self.data)})()


def _caller(operation: Operation) -> CallerContext:
    principal = PrincipalContext(
        principal_id="user:m6-test",
        client_id="assistant",
        issuer="https://identity.example.test",
    )
    return CallerContext(
        request_id=f"request:{operation.value}",
        principal=principal,
        access=EffectiveAccess(
            outcome=AuthorizationOutcome.ALLOW,
            principal=principal,
            operation=operation,
            allowed_scope_ids=frozenset({"scope:m6"}),
            policy_version="test:v1",
            grant_epoch="test:v1",
            evaluated_at=NOW,
            reason_code="integration_allow",
        ),
    )


@pytest.mark.parametrize(
    ("filename", "media_type", "runtime_hint"),
    (
        ("record.json", "application/json", TREE_SITTER_RUNTIME_ID),
        (
            "fieldnote_brief.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            TREE_SITTER_RUNTIME_ID,
        ),
        ("opaque.bin", "application/octet-stream", TREE_SITTER_RUNTIME_ID),
        ("ordinary.py", "application/octet-stream", TREE_SITTER_RUNTIME_ID),
        ("alpha.png", "image/png", PPOCR_RUNTIME_ID),
        ("plain.svg", "image/svg+xml", PPOCR_RUNTIME_ID),
        ("http-error.json", "application/json", TREE_SITTER_RUNTIME_ID),
        ("tool-success.json", "application/json", TREE_SITTER_RUNTIME_ID),
        ("saved-snippet.html", "text/html", TREE_SITTER_RUNTIME_ID),
        ("reply.eml", "message/rfc822", TREE_SITTER_RUNTIME_ID),
        ("fieldnote_release.pdf", "application/pdf", DOCLING_RUNTIME_ID),
        ("fieldnote_release.pdf", "application/pdf", DOCVORTEX_RUNTIME_ID),
        ("fieldnote_release.pdf", "application/pdf", PPOCR_RUNTIME_ID),
        ("fieldnote_release.pdf", "application/pdf", SILERO_RUNTIME_ID),
        ("fieldnote_release.pdf", "application/pdf", UNSTRUCTURED_RUNTIME_ID),
    ),
)
def test_m5_accept_authorize_read_and_m6_parse_preserve_source_digest(
    tmp_path, monkeypatch, filename, media_type, runtime_hint
):
    repository = _MemoryRepository()
    store = ContentAddressedFileStore(
        tmp_path / "source-store",
        repository_root=REPOSITORY_ROOT,
        max_source_bytes=1024 * 1024,
    )
    intake = SourceIntakeService(store, repository)
    if filename.endswith((".docx", ".pdf")):
        original = (CORPUS_SOURCES / "documents" / filename).read_bytes()
    elif filename in {"alpha.png", "plain.svg"}:
        original = (
            REPOSITORY_ROOT / "prototype" / "tests" / "fixtures" / "m6_image_metadata" / filename
        ).read_bytes()
    elif filename in {"http-error.json", "tool-success.json"}:
        original = (
            REPOSITORY_ROOT / "prototype" / "tests" / "fixtures" / "m6_api_tool" / filename
        ).read_bytes()
    elif filename == "saved-snippet.html":
        original = (
            REPOSITORY_ROOT / "prototype" / "tests" / "fixtures" / "m6_html_snapshots" / filename
        ).read_bytes()
    elif filename == "reply.eml":
        original = (
            REPOSITORY_ROOT / "prototype" / "tests" / "fixtures" / "m6_static_email" / filename
        ).read_bytes()
    else:
        original = {
            "record.json": b'{"project":"Fieldnote","status":"active"}',
            "opaque.bin": b"\x00\xff\x91\x04",
            "ordinary.py": b"def normal():\n    return 1\n",
        }[filename]
    approved_executable = (Path(sys.base_prefix) / "pythonw.exe").resolve()
    approved_environment = (REPOSITORY_ROOT / "prototype" / ".venv").resolve()
    approved_packages = (approved_environment / "Lib" / "site-packages").resolve()
    launches = []
    launch_worker = isolated.create_worker_process

    def record_worker(**kwargs):
        launches.append(kwargs)
        return launch_worker(**kwargs)

    monkeypatch.setattr(isolated, "create_worker_process", record_worker)
    receipt = intake.accept(
        caller=_caller(Operation.MEMORY_WRITE),
        scope_id="scope:m6",
        idempotency_key="m6-integration-001",
        stream=BytesIO(original),
        declared_media_type=media_type,
        provenance=Provenance(kind="integration_test"),
        source_metadata={
            "filename": filename,
            "runtime_id": runtime_hint,
            "executable": str(tmp_path / "unapproved.exe"),
            "site_packages": str(tmp_path / "unapproved-packages"),
        },
    )

    registry = build_default_registry()
    result = ParserService(intake, registry).parse_accepted_source(
        caller=_caller(Operation.RECORD_READ),
        receipt=receipt,
        scope_id="scope:m6",
    )

    assert result.processing_run.run_id == receipt.processing_run_id
    (launch,) = launches
    assert launch["executable"] == approved_executable
    assert launch["sandbox_level"] == "appcontainer"
    assert launch["arguments"][:2] == ("-I", "-c")
    assert repr(str(approved_packages)) in launch["arguments"][2]
    assert launch["environment"]["PATH"].split(os.pathsep)[:2] == [
        str(approved_environment),
        str(approved_executable.parent),
    ]
    assert result.source_digest == repository.sources[receipt.source_id].content_digest
    if filename == "record.json":
        assert result.processing_run.status == ProcessingState.COMPLETE
        assert result.blocks[0].value == {"project": "Fieldnote", "status": "active"}
    elif filename in {"http-error.json", "tool-success.json"}:
        assert result.processing_run.status == ProcessingState.COMPLETE
        (envelope,) = result.blocks
        assert envelope.kind == "json_value" and envelope.source_digest == result.source_digest
        if filename == "http-error.json":
            assert envelope.value["response"]["http_status"] == 429
            assert envelope.value["response"]["status"] == "error"
            assert "items" not in envelope.value["response"]["body"]
        else:
            assert envelope.value["status"] == "success"
            assert envelope.value["source"]["request_id"] == "REQ-F02"
            assert len(envelope.value["result"]["items"]) == 1
    elif filename == "saved-snippet.html":
        assert result.processing_run.status == ProcessingState.COMPLETE
        (snapshot,) = result.blocks
        assert snapshot.kind == "html_visible_text"
        assert snapshot.source_digest == result.source_digest
        assert snapshot.value["title"] is None and "Open full notice" in snapshot.text
        assert "example.invalid" not in snapshot.text
        assert snapshot.locator.coordinates == {"byte_start": 0, "byte_end": len(original)}
    elif filename == "reply.eml":
        assert result.processing_run.status == ProcessingState.PARTIAL
        headers, body, attachment = result.blocks
        assert headers.value["message_id"] == "<desk-02@desk.example.invalid>"
        assert "pending verification" in body.text and "> Desk D-07 was marked ready." in body.text
        assert attachment.kind == "email_attachment_inventory"
        assert attachment.value["parsed"] is False
        assert all(block.source_digest == result.source_digest for block in result.blocks)
    elif filename == "ordinary.py":
        assert result.processing_run.status == ProcessingState.COMPLETE
        assert result.processing_run.tool_name == "non-executing-code-parser"
        assert result.blocks[1].kind == "python_statement"
        assert result.blocks[1].locator.kind == "source_line_range"
    elif filename == "alpha.png" and registry.resolve(InputFamily.IMAGE, "png"):
        assert result.processing_run.status == ProcessingState.PARTIAL
        (metadata,) = result.blocks
        assert metadata.kind == "image_metadata" and metadata.text is None
        assert (metadata.value["width"], metadata.value["height"]) == (12, 8)
        assert metadata.source_digest == result.source_digest
    elif filename == "plain.svg" and registry.resolve(InputFamily.IMAGE, "svg"):
        assert result.processing_run.status == ProcessingState.PARTIAL and not result.blocks
        assert "svg_vector_content_preserved_but_not_rendered_or_ocr_parsed" in (
            result.processing_run.warnings
        )
    elif filename.endswith(".pdf") and registry.resolve(InputFamily.PDF, "pdf"):
        assert result.processing_run.status == ProcessingState.COMPLETE
        assert result.processing_run.tool_name == "local-document-parsers"
        first_word = next(block for block in result.blocks if block.kind == "pdf_word")
        assert first_word.locator.coordinates["coordinate_frame"].startswith("pdfplumber ")
        assert first_word.source_digest == result.source_digest
    elif filename == "fieldnote_brief.docx" and registry.resolve(InputFamily.DOCUMENT, "docx"):
        assert result.processing_run.status == ProcessingState.COMPLETE, (
            result.processing_run.warnings
        )
        paragraph = result.blocks[1]
        assert paragraph.text == "Project proj-41 uses FastAPI and PostgreSQL in production."
        assert paragraph.locator.kind == "docx_paragraph"
        assert paragraph.locator.coordinates == {"paragraph_index": 1, "body_order_index": 1}
        assert paragraph.source_digest == result.source_digest
    else:
        assert result.processing_run.status == ProcessingState.UNSUPPORTED
        if filename == "opaque.bin":
            assert not result.detection.supported
        assert result.blocks == ()
    source_read = intake.read_source(
        caller=_caller(Operation.RECORD_READ),
        source_id=receipt.source_id,
        scope_id="scope:m6",
    )
    try:
        assert source_read.stream.read() == original
    finally:
        source_read.stream.close()


@pytest.mark.skipif(os.name != "nt", reason="requires the Windows AppContainer parser worker")
def test_m6_worker_stops_before_materializing_output_over_budget():
    data = b"oversized parser output probe\n" * 4096
    digest = ContentDigest(algorithm="sha256", value=sha256(data).hexdigest())
    source = SourceItem(
        source_id="source:m6-output-budget",
        scope_id="scope:m6",
        payload_ref=f"filecas://m6-output-budget/{digest.value}",
        declared_media_type="text/plain",
        recorded_at=NOW,
        provenance=Provenance(kind="m6-output-budget-test"),
        content_digest=digest,
        source_metadata={"filename": "large.txt"},
    )
    receipt = IntakeReceipt(
        intake_id="intake:m6-output-budget",
        source_id=source.source_id,
        processing_run_id="processing-run:m6-output-budget",
        scope_id=source.scope_id,
        request_fingerprint="b" * 64,
        received_at=NOW,
        status_updated_at=NOW,
    )
    service = ParserService(
        _StaticIntake(data, source),
        build_default_registry(),
        limits=ParserLimits(max_output_bytes=4096),
    )

    result = service.parse_accepted_source(
        caller=_caller(Operation.RECORD_READ), receipt=receipt, scope_id=source.scope_id
    )

    assert result.processing_run.status == ProcessingState.PARTIAL
    assert result.blocks == ()
    assert "adapter_output_byte_limit_reached" in result.processing_run.warnings


@pytest.mark.parametrize(
    "path",
    sorted(path for path in CORPUS_SOURCES.rglob("*") if path.is_file()),
    ids=lambda path: path.relative_to(CORPUS_SOURCES).as_posix(),
)
def test_approved_corpus_source_has_bound_routing_result(path):
    data = path.read_bytes()
    digest = ContentDigest(algorithm="sha256", value=sha256(data).hexdigest())
    source_id = f"source:corpus:{path.relative_to(CORPUS_SOURCES).as_posix()}"
    source = SourceItem(
        source_id=source_id,
        scope_id="scope:corpus",
        payload_ref=f"filecas://corpus/{digest.value}",
        declared_media_type="application/octet-stream",
        recorded_at=NOW,
        provenance=Provenance(kind="approved_corpus_fixture"),
        content_digest=digest,
        source_metadata={"filename": path.name},
    )
    receipt = IntakeReceipt(
        intake_id=f"intake:{path.name}",
        source_id=source_id,
        processing_run_id=f"processing-run:{digest.value}",
        scope_id=source.scope_id,
        request_fingerprint="a" * 64,
        received_at=NOW,
        status_updated_at=NOW,
    )
    result = ParserService(
        _StaticIntake(data, source), build_default_registry()
    ).parse_accepted_source(
        caller=_caller(Operation.RECORD_READ),
        receipt=receipt,
        scope_id=source.scope_id,
    )

    assert result.source_digest == digest
    assert result.processing_run.source_id == source_id
    assert result.processing_run.run_id == receipt.processing_run_id
    assert all(block.source_digest == digest for block in result.blocks)
    assert all(block.run_id == receipt.processing_run_id for block in result.blocks)
    assert result.processing_run.status in set(ProcessingState)
    if result.processing_run.status == ProcessingState.COMPLETE:
        assert result.is_complete()
