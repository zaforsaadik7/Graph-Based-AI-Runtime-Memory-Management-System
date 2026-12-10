from hashlib import sha256

from memory_service.core.contracts import ContentDigest, ProcessingState, Provenance, SourceItem
from memory_service.core.parsing.code_adapters import CodeAdapter
from memory_service.core.parsing.detection import detect_input
from memory_service.core.parsing.models import ParseContext


def _context(data: bytes, filename: str) -> ParseContext:
    source = SourceItem(
        source_id="source:code-fixture",
        scope_id="scope:fixture",
        payload_ref="filecas://fixture",
        declared_media_type="text/plain",
        recorded_at="2026-12-03T00:00:00Z",
        provenance=Provenance(kind="fixture"),
        content_digest=ContentDigest(algorithm="sha256", value=sha256(data).hexdigest()),
        source_metadata={"filename": filename},
    )
    detection = detect_input(
        data,
        declared_media_type=source.declared_media_type,
        source_metadata=source.source_metadata,
    )
    return ParseContext(
        source_id=source.source_id,
        scope_id=source.scope_id,
        digest=source.content_digest,
        run_id="run:fixture",
        parser_version="test-code.v1",
        source=source,
        detection=detection,
    )


def test_python_ast_adds_statement_spans_without_running_source(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    data = b"from pathlib import Path\nPath('must-not-exist').write_text('ran')\n"

    output = CodeAdapter().parse(data, _context(data, "example.py"))

    assert output.status == ProcessingState.COMPLETE
    assert len(output.blocks) == 3
    assert output.blocks[1].value["syntax_node"] == "ImportFrom"
    assert output.blocks[2].locator.coordinates["line_start"] == 2
    assert "write_text" in output.blocks[2].text
    assert not (tmp_path / "must-not-exist").exists()
    assert output.completeness[0].is_complete()


def test_python_syntax_error_preserves_source_and_marks_partial():
    data = b"def broken(:\n    pass\n"

    output = CodeAdapter().parse(data, _context(data, "broken.py"))

    assert output.status == ProcessingState.PARTIAL
    assert output.blocks[0].text == data.decode()
    assert output.completeness[0].failed == 1
    assert "python_syntax_error" in output.warnings


def test_other_language_source_is_preserved_without_claiming_syntax_parse():
    data = b"SELECT id FROM accounts;\n"

    output = CodeAdapter().parse(data, _context(data, "query.sql"))

    assert output.status == ProcessingState.PARTIAL
    assert output.blocks[0].text == data.decode()
    assert "syntax_not_interpreted" in output.warnings
