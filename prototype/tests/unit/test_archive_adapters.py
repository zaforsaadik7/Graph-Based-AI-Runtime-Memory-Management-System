import gzip
import stat
import tarfile
from hashlib import sha256
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import pytest

from memory_service.core.contracts import ContentDigest, ProcessingState, Provenance, SourceItem
from memory_service.core.parsing.archive_adapters import (
    TAR_INVENTORY_KIND,
    ZIP_CONTAINER_KIND,
    ZIP_INVENTORY_KIND,
    ArchiveAdapter,
    _unsafe_member_issue,
)
from memory_service.core.parsing.detection import detect_input
from memory_service.core.parsing.models import InputFamily, ParseContext, ParserLimits
from memory_service.core.parsing.output_budget import ParserOutputBudgetExceeded
from memory_service.core.parsing.registry import build_default_registry


def _context(data: bytes, filename: str) -> ParseContext:
    source = SourceItem(
        source_id="source:archive-fixture",
        scope_id="scope:fixture",
        payload_ref="filecas://fixture",
        declared_media_type="application/zip",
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
        parser_version="test-archive.v1",
        source=source,
        detection=detection,
    )


def _zip_file(files: list[tuple[str, bytes]]) -> bytes:
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        for name, content in files:
            archive.writestr(name, content)
    return buffer.getvalue()


def _tar_file(files: list[tuple[str, bytes]]) -> bytes:
    buffer = BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        for name, content in files:
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, BytesIO(content))
    return buffer.getvalue()


def _adapter(limits: ParserLimits | None = None) -> ArchiveAdapter:
    registry = build_default_registry(include_archives=False)
    return ArchiveAdapter(limits, registry=registry)


def test_zip_member_is_routed_with_full_member_and_inner_locator():
    data = _zip_file([("notes/today.txt", b"Met Raihan at the office.")])

    output = _adapter().parse(data, _context(data, "bundle.zip"))

    assert output.status == ProcessingState.COMPLETE
    assert output.completeness[0].is_complete()
    assert output.blocks[0].text == "Met Raihan at the office."
    assert output.blocks[0].locator.kind == "archive_member_child"
    assert output.blocks[0].locator.coordinates["member_path"] == "notes/today.txt"
    assert output.blocks[0].locator.coordinates["inner_locator"]["kind"] == "whole_source"


def test_nested_zip_routes_member_and_keeps_complete_path():
    inner = _zip_file([("message.txt", b"nested note")])
    outer = _zip_file([("inner.zip", inner)])

    output = _adapter().parse(outer, _context(outer, "outer.zip"))

    assert output.status == ProcessingState.COMPLETE
    assert output.blocks[0].text == "nested note"
    assert output.blocks[0].locator.coordinates["member_path"] == "inner.zip!/message.txt"


@pytest.mark.parametrize(("extension", "make_archive"), [("zip", _zip_file), ("tar", _tar_file)])
def test_zip_depth_limit_keeps_content_first_routing_for_renamed_office_package(
    extension, make_archive
):
    docx = pytest.importorskip("docx")
    document = docx.Document()
    document.add_paragraph("Read this Office document at the ZIP depth boundary.")
    payload = BytesIO()
    document.save(payload)
    data = make_archive([("report.bin", payload.getvalue()), ("report.zip", payload.getvalue())])

    output = _adapter(ParserLimits(max_archive_depth=1)).parse(
        data, _context(data, f"outer.{extension}")
    )

    assert output.blocks[0].text == "Read this Office document at the ZIP depth boundary."
    assert output.blocks[0].locator.coordinates["member_path"] == "report.bin"
    (scope,) = [block for block in output.blocks if block.kind == ZIP_CONTAINER_KIND]
    assert scope.value["state"] == "depth_limited"
    location = {"member_path": "report.zip", "member_index": 1}
    if extension == "tar":
        location["header_offset"] = 512 + ((len(payload.getvalue()) + 511) // 512) * 512
    assert scope.locator.coordinates["archive_ancestry"] == [location]


@pytest.mark.parametrize("unsafe_name", ["../escape.txt", "C:/escape.txt"])
def test_zip_rejects_unsafe_paths_without_extracting(unsafe_name):
    data = _zip_file([(unsafe_name, b"never extracted")])

    output = _adapter().parse(data, _context(data, "unsafe.zip"))

    assert output.status == ProcessingState.PARTIAL
    (row,) = output.blocks
    assert row.kind == ZIP_INVENTORY_KIND and row.text is None
    assert row.locator.coordinates["member_path"] == unsafe_name
    assert row.value["disposition"] == "rejected" and row.value["sha256"] is None
    assert output.completeness[0].failed == 1
    assert "unsafe_member_path" in output.warnings[0]


def test_member_path_validator_rejects_windows_separators():
    assert _unsafe_member_issue("folder\\escape.txt", 0, encrypted=False) == "unsafe_member_path"


def test_zip_only_skips_valid_directory_entries():
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("valid/", b"")
        entry = ZipInfo("rejected/")
        entry.filename = "rejected\\"
        archive.writestr(entry, b"")
        archive.writestr("note.txt", b"retained")
    data = buffer.getvalue()
    output = _adapter().parse(data, _context(data, "entries.zip"))
    assert output.completeness[0].attempted == output.completeness[0].expected == 2
    first, second = [block for block in output.blocks if block.kind == ZIP_INVENTORY_KIND]
    assert first.locator.coordinates == {"member_path": "rejected\\", "member_index": 1}
    assert first.value["reason"] == "unsafe_member_path" and first.value["sha256"] is None
    assert second.locator.coordinates["member_index"] == 2


def test_zip_rejects_symlink_and_duplicate_names():
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        link = ZipInfo("linked.txt")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(link, "target.txt")
        archive.writestr("same.txt", "one")
        archive.writestr("same.txt", "two")

    data = buffer.getvalue()
    output = _adapter().parse(data, _context(data, "unsafe.zip"))

    assert output.status == ProcessingState.PARTIAL
    assert output.completeness[0].failed == 2
    assert any("link_or_special_member_rejected" in warning for warning in output.warnings)
    assert any("duplicate_member_name" in warning for warning in output.warnings)


def test_zip_limits_member_count_and_expanded_bytes():
    data = _zip_file([("a.txt", b"12345"), ("b.txt", b"67890")])

    count_limited = _adapter(ParserLimits(max_archive_members=1)).parse(
        data, _context(data, "many.zip")
    )
    size_limited = _adapter(ParserLimits(max_expanded_bytes=7)).parse(
        data, _context(data, "large.zip")
    )

    assert count_limited.status == ProcessingState.PARTIAL
    assert "archive_member_limit_exceeded" in str(count_limited.warnings)
    assert size_limited.status == ProcessingState.PARTIAL
    assert "archive_expanded_size_limit_exceeded" in str(size_limited.warnings)


@pytest.mark.parametrize(
    ("extension", "make_archive", "kind"),
    [
        ("zip", _zip_file, ZIP_INVENTORY_KIND),
        ("tar", _tar_file, TAR_INVENTORY_KIND),
    ],
)
def test_archive_output_cap_drops_partial_child_buffer(monkeypatch, extension, make_archive, kind):
    data = make_archive([("notes/today.txt", b"buffered child block")])
    context = _context(data, f"bundle.{extension}")
    retained = []
    reserve = ParseContext.reserve_output_block
    retain = ParseContext.retain_output_block

    def observe_retention(self, block):
        retain(self, block)
        retained.append(block)

    def stop_at_inventory(self, payload):
        if payload["kind"] == kind:
            assert len(retained) == 1 and retained[0].locator.kind == "whole_source"
            raise ParserOutputBudgetExceeded("test limit after child output")
        reserve(self, payload)

    monkeypatch.setattr(ParseContext, "retain_output_block", observe_retention)
    monkeypatch.setattr(ParseContext, "reserve_output_block", stop_at_inventory)
    output = _adapter().parse(data, context)
    assert output.status == ProcessingState.PARTIAL and not output.blocks
    assert output.warnings == ("archive_output_byte_limit_reached",)
    assert not output.completeness[0].verifiable
    assert not context.partial_output_blocks()


@pytest.mark.parametrize(("extension", "make_archive"), [("zip", _zip_file), ("tar", _tar_file)])
def test_output_cap_in_child_propagates_to_archive(monkeypatch, extension, make_archive):
    data = make_archive([("readings.csv", b"place,value\nsouth," + b"Z" * 5000)])
    context = _context(data, f"bundle.{extension}")
    retained = []
    retain = ParseContext.retain_output_block

    def observe_retention(self, block):
        retain(self, block)
        retained.append(block)

    monkeypatch.setattr(ParseContext, "retain_output_block", observe_retention)
    output = _adapter(ParserLimits(max_output_bytes=1500)).parse(data, context)
    assert len(retained) == 1 and retained[0].locator.kind == "delimited_row"
    assert output.status == ProcessingState.PARTIAL and not output.blocks
    assert output.warnings == ("archive_output_byte_limit_reached",)
    assert not context.partial_output_blocks()


def test_tar_members_are_processed_without_filesystem_extraction():
    tar_buffer = BytesIO()
    with tarfile.open(fileobj=tar_buffer, mode="w") as archive:
        content = b"tar text"
        info = tarfile.TarInfo("folder/note.txt")
        info.size = len(content)
        archive.addfile(info, BytesIO(content))
    data = tar_buffer.getvalue()
    context = _context(data, "bundle.tar")
    context = context.model_copy(
        update={
            "detection": context.detection.model_copy(
                update={"family": InputFamily.ARCHIVE, "subtype": "tar"}
            )
        }
    )

    output = _adapter().parse(data, context)

    assert output.status == ProcessingState.COMPLETE
    assert output.blocks[0].text == "tar text"
    assert output.blocks[0].locator.coordinates["member_path"] == "folder/note.txt"


def test_ustar_padded_payload_offsets_and_empty_regular_member():
    first, second = b"A" * 512, b"B" * 513
    data = _tar_file([("note.txt", first), ("note.txt", second), ("empty.txt", b"")])
    output = _adapter(ParserLimits(max_archive_members=3)).parse(
        data, _context(data, "records.tar")
    )

    inventory = [block for block in output.blocks if block.kind == TAR_INVENTORY_KIND]
    assert [block.locator.coordinates["header_offset"] for block in inventory] == [0, 1024, 2560]
    assert [block.value["sha256"] for block in inventory] == [
        sha256(payload).hexdigest() for payload in (first, second, b"")
    ]
    assert output.completeness[0].expected == 3 and output.completeness[0].verifiable
    assert "archive_member_limit_exceeded" not in output.warnings


@pytest.mark.parametrize("record", ["pax", "contiguous"])
def test_extended_tar_retains_content_without_plain_ustar_evidence(record):
    buffer = BytesIO()
    archive_format = tarfile.PAX_FORMAT if record == "pax" else tarfile.USTAR_FORMAT
    with tarfile.open(fileobj=buffer, mode="w", format=archive_format) as archive:
        path = "long-name-" + "x" * 120 + ".txt" if record == "pax" else "contiguous.txt"
        info = tarfile.TarInfo(path)
        if record == "contiguous":
            info.type = tarfile.CONTTYPE
        info.size = 4
        archive.addfile(info, BytesIO(b"text"))
    data = buffer.getvalue()
    output = _adapter().parse(data, _context(data, "extended.tar"))
    (content,) = output.blocks
    assert content.locator.coordinates["member_path"] == path
    assert content.text == "text" and "header_offset" not in content.locator.coordinates


def test_nonregular_tar_size_cannot_be_mistaken_for_end_padding():
    buffer = BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        info = tarfile.TarInfo("notes")
        info.type = tarfile.DIRTYPE
        info.size = tarfile.BLOCKSIZE
        archive.addfile(info, BytesIO(bytes(info.size)))
    data = buffer.getvalue()
    output = _adapter().parse(data, _context(data, "directory.tar"))
    assert output.status == ProcessingState.PARTIAL and not output.blocks
    assert output.warnings == ("archive_container_error:ReadError",)


def test_gzip_uses_original_name_and_routes_decoded_text():
    data = gzip.compress(b"compressed note")
    context = _context(data, "note.txt.gz")
    context = context.model_copy(
        update={
            "detection": context.detection.model_copy(
                update={"family": InputFamily.ARCHIVE, "subtype": "gzip"}
            )
        }
    )

    output = _adapter().parse(data, context)

    assert output.status == ProcessingState.COMPLETE
    assert output.blocks[0].text == "compressed note"
    assert output.blocks[0].locator.coordinates["member_path"] == "note.txt"
