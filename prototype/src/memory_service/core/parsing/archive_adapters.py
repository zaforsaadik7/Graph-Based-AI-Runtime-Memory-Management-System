"""Safe in-memory archive inspection and member routing without filesystem extraction."""

from __future__ import annotations

import gzip
import io
import stat
import tarfile
import zipfile
from hashlib import sha256
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Literal, NamedTuple
from zlib import error as ZlibError

from memory_service.core.contracts import Locator, ProcessingState
from memory_service.core.parsing.detection import detect_input
from memory_service.core.parsing.models import (
    AdapterOutput,
    CompletenessLedger,
    InputFamily,
    ParseBlock,
    ParseContext,
    ParserLimits,
)
from memory_service.core.parsing.output_budget import ParserOutputBudgetExceeded

if TYPE_CHECKING:
    from memory_service.core.parsing.registry import AdapterRegistry


ZIP_INVENTORY_KIND = "zip_member_inventory"
TAR_INVENTORY_KIND = "tar_member_inventory"
ZIP_CONTAINER_KIND = "zip_container_status"
_INVENTORY_KINDS = {ZIP_INVENTORY_KIND, ZIP_CONTAINER_KIND, TAR_INVENTORY_KIND}
PLAIN_USTAR_MEMBER_TYPES = frozenset(
    {
        tarfile.REGTYPE,
        tarfile.AREGTYPE,
        tarfile.DIRTYPE,
        tarfile.LNKTYPE,
        tarfile.SYMTYPE,
        tarfile.FIFOTYPE,
        tarfile.CHRTYPE,
        tarfile.BLKTYPE,
    }
)
_BOUNDED_ARCHIVE_OUTPUT = {"zip", "tar"}
ArchiveDisposition = Literal["complete", "partial", "unsupported", "failed", "rejected"]


class _ArchiveMember(NamedTuple):
    index: int
    name: str
    data: bytes
    issue: str | None
    declared_size: int | None = None
    header_offset: int | None = None


class _ArchiveOccurrence(NamedTuple):
    name: str
    index: int
    header_offset: int | None = None


def _ancestry_coordinates(ancestry: tuple[_ArchiveOccurrence, ...]) -> list[dict]:
    coordinates = []
    for part in ancestry:
        location = {"member_path": part.name, "member_index": part.index}
        if part.header_offset is not None:
            location["header_offset"] = part.header_offset
        coordinates.append(location)
    return coordinates


def _scope_id(ancestry: tuple[_ArchiveOccurrence, ...]) -> str:
    return "-".join(
        f"tar-{part.header_offset}" if part.header_offset is not None else str(part.index)
        for part in ancestry
    )


class ArchiveAdapter:
    name = "safe-archive-member-router"
    version = "1.4.0"
    requires_isolation = True
    supported_routes = frozenset(
        {
            (InputFamily.ARCHIVE, "zip"),
            (InputFamily.ARCHIVE, "tar"),
            (InputFamily.ARCHIVE, "gzip"),
        }
    )

    def __init__(self, limits: ParserLimits | None = None, registry: AdapterRegistry | None = None):
        self.limits = limits or ParserLimits()
        self.registry = registry or AdapterRegistry()

    @property
    def requires_pyav_media(self) -> bool:
        return self.registry.requires_pyav_media

    def parse(self, data: bytes, context: ParseContext) -> AdapterOutput:
        try:
            return self._parse(data, context)
        except ParserOutputBudgetExceeded:
            if context.detection.subtype not in _BOUNDED_ARCHIVE_OUTPUT:
                raise
            warning = "archive_output_byte_limit_reached"
            return AdapterOutput(
                completeness=(
                    CompletenessLedger(
                        unit_name="archive_members",
                        expected=None,
                        attempted=0,
                        completed=0,
                        skipped=0,
                        failed=0,
                        reasons=(warning,),
                        verifiable=False,
                    ),
                ),
                warnings=(warning,),
                status=ProcessingState.PARTIAL,
            )

    def _parse(self, data: bytes, context: ParseContext) -> AdapterOutput:
        state = {"members": 0, "expanded": 0}
        warnings: list[str] = []
        try:
            expected, members = self._members(data, context.detection.subtype, state, warnings)
        except (
            OSError,
            EOFError,
            tarfile.TarError,
            zipfile.BadZipFile,
            zipfile.LargeZipFile,
            ZlibError,
            ValueError,
        ) as exc:
            warning = f"archive_container_error:{type(exc).__name__}"
            ledger = CompletenessLedger(
                unit_name="archive_container",
                expected=1,
                attempted=1,
                completed=0,
                skipped=0,
                failed=1,
                reasons=(warning,),
                verifiable=True,
            )
            return AdapterOutput(
                completeness=(ledger,),
                warnings=(warning,),
                status=ProcessingState.PARTIAL,
            )
        if context.detection.subtype == "gzip" and members:
            original_name = str(context.source.source_metadata.get("filename", "gzip-member"))
            output_name = (
                original_name[:-3] if original_name.lower().endswith(".gz") else original_name
            )
            members = [member._replace(name=output_name) for member in members]
        return self._process_members(expected, members, context, state, warnings)

    def _process_members(
        self,
        expected: int | None,
        members: list[_ArchiveMember],
        context: ParseContext,
        state: dict[str, int],
        warnings: list[str],
        *,
        ancestry: tuple[_ArchiveOccurrence, ...] = (),
        container_sha256: str | None = None,
    ) -> AdapterOutput:
        blocks: list[ParseBlock] = []
        inventory: list[ParseBlock] = []
        descendant_evidence: list[ParseBlock] = []
        ledgers: list[CompletenessLedger] = []
        counts = {"completed": 0, "skipped": 0, "failed": 0}
        child_partial = False
        for member in members:
            member_ancestry = ()
            if ancestry or context.detection.subtype == "zip" or member.header_offset is not None:
                member_ancestry = (
                    *ancestry,
                    _ArchiveOccurrence(member.name, member.index, member.header_offset),
                )
            if member.issue:
                counts["failed"] += 1
                warnings.append(f"archive_member_rejected:{_safe_name(member.name)}:{member.issue}")
                if member.declared_size is not None:
                    inventory.append(
                        _member_inventory(
                            context,
                            member,
                            "rejected",
                            member.issue,
                            member_ancestry,
                            container_sha256,
                        )
                    )
                continue
            display_name = (
                "!/".join(part.name for part in member_ancestry) if ancestry else member.name
            )
            result = self._route_member(
                member.data,
                display_name,
                context,
                depth=len(ancestry) + 1,
                state=state,
                member_index=member.index,
                header_offset=member.header_offset,
                zip_ancestry=member_ancestry,
                containing_sha256=container_sha256,
            )
            member_content = [
                block for block in result.blocks if block.kind not in _INVENTORY_KINDS
            ]
            blocks.extend(member_content)
            evidence = [block for block in result.blocks if block.kind in _INVENTORY_KINDS]
            descendant_evidence.extend(evidence)
            ledgers.extend(result.completeness)
            warnings.extend(
                f"archive_member:{_safe_name(member.name)}:{warning}" for warning in result.warnings
            )
            child_partial |= result.status != ProcessingState.COMPLETE
            scope_status = next(
                (block for block in evidence if block.kind == ZIP_CONTAINER_KIND), None
            )
            if scope_status is not None:
                outcome = scope_status.value["state"]
                reason = scope_status.value["reason"]
                if outcome == "corrupt":
                    counts["failed"] += 1
                    disposition = "failed"
                elif outcome == "unsupported":
                    counts["skipped"] += 1
                    disposition = "unsupported"
                elif outcome == "complete" or member_content:
                    counts["completed"] += 1
                    disposition = "complete" if outcome == "complete" else "partial"
                else:
                    counts["skipped"] += 1
                    disposition = "partial"
            elif (
                result.status in {ProcessingState.COMPLETE, ProcessingState.PARTIAL}
                and member_content
            ):
                counts["completed"] += 1
                disposition = "complete" if result.status == ProcessingState.COMPLETE else "partial"
                reason = None if disposition == "complete" else "member_parse_partial"
            elif result.status == ProcessingState.UNSUPPORTED:
                counts["skipped"] += 1
                warnings.append(f"archive_member_unsupported:{_safe_name(member.name)}")
                disposition, reason = "unsupported", "no_member_output_adapter"
            else:
                counts["failed"] += 1
                warnings.append(f"archive_member_parse_failed:{_safe_name(member.name)}")
                disposition, reason = "failed", "member_parse_failed"
            if member.declared_size is not None:
                inventory.append(
                    _member_inventory(
                        context, member, disposition, reason, member_ancestry, container_sha256
                    )
                )
        if expected is None or expected > len(members):
            warnings.append("archive_member_limit_exceeded")
        member_ledger = CompletenessLedger(
            unit_name=f"nested_zip:{_scope_id(ancestry)}" if ancestry else "archive_members",
            expected=expected,
            attempted=len(members),
            completed=counts["completed"],
            skipped=(expected - len(members) if expected is not None else 0) + counts["skipped"],
            failed=counts["failed"],
            reasons=tuple(warnings),
            verifiable=expected is not None,
        )
        ledgers.insert(0, member_ledger)
        status = (
            ProcessingState.COMPLETE
            if member_ledger.is_complete() and not child_partial
            else ProcessingState.PARTIAL
        )
        return AdapterOutput(
            blocks=(*blocks, *inventory, *descendant_evidence),
            completeness=tuple(ledgers),
            warnings=tuple(warnings),
            status=status,
        )

    def _members(
        self,
        data: bytes,
        subtype: str,
        state: dict[str, int],
        warnings: list[str],
    ) -> tuple[int | None, list[_ArchiveMember]]:
        if subtype == "zip":
            return self._zip_members(data, state)
        if subtype == "tar":
            return self._tar_members(data, state)
        if subtype == "gzip":
            name, expanded, issue = _decompress_gzip(data, self._remaining_expansion(state))
            state["members"] += 1
            if state["members"] > self.limits.max_archive_members:
                return 1, [_ArchiveMember(0, name, b"", "archive_member_limit_exceeded")]
            if issue:
                return 1, [_ArchiveMember(0, name, b"", issue)]
            state["expanded"] += len(expanded)
            detected = detect_input(
                expanded,
                declared_media_type="unknown",
                source_metadata={"filename": name},
            )
            if detected.family == InputFamily.ARCHIVE:
                warning = "gzip_decoded_to_nested_archive"
                warnings.append(warning)
            return 1, [_ArchiveMember(0, name, expanded, None)]
        return 0, []

    def _zip_members(self, data: bytes, state: dict[str, int]) -> tuple[int, list[_ArchiveMember]]:
        parsed: list[_ArchiveMember] = []
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            infos = archive.infolist()
            expected = sum(not _zip_is_directory(info) for info in infos)
            names: set[str] = set()
            for index, info in enumerate(infos):
                if _zip_is_directory(info):
                    continue
                if state["members"] >= self.limits.max_archive_members:
                    break
                state["members"] += 1
                path = info.orig_filename
                issue = _unsafe_member_issue(
                    path,
                    info.external_attr >> 16,
                    encrypted=bool(info.flag_bits & 0x1),
                )
                if path in names and not issue:
                    issue = "duplicate_member_name"
                names.add(path)
                if not issue and info.file_size > self._remaining_expansion(state):
                    issue = "archive_expanded_size_limit_exceeded"
                if not issue and info.file_size and not info.compress_size:
                    issue = "invalid_compression_size"
                if (
                    not issue
                    and info.compress_size
                    and info.file_size / info.compress_size > self.limits.max_compression_ratio
                ):
                    issue = "archive_compression_ratio_limit_exceeded"
                member_data = b""
                if not issue:
                    # Reserve before reading so a failed checksum cannot restore shared capacity.
                    state["expanded"] += info.file_size
                    with archive.open(info) as stream:
                        member_data = stream.read(info.file_size + 1)
                    if len(member_data) != info.file_size:
                        issue = "archive_member_size_mismatch"
                parsed.append(_ArchiveMember(index, path, member_data, issue, info.file_size))
        return expected, parsed

    def _tar_members(
        self, data: bytes, state: dict[str, int]
    ) -> tuple[int | None, list[_ArchiveMember]]:
        parsed: list[_ArchiveMember] = []
        complete_scan = True
        plain_ustar = True
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
            for index, member in enumerate(archive):
                offset = member.offset
                # Extended TAR records can consume several headers for one logical member.
                plain_ustar &= (
                    member.offset_data == offset + tarfile.BLOCKSIZE
                    and data[offset + 257 : offset + 265] == tarfile.POSIX_MAGIC
                    and member.type in PLAIN_USTAR_MEMBER_TYPES
                    and not member.issparse()
                    and not member.pax_headers
                )
                if member.size < 0 or (not member.isfile() and member.size != 0):
                    raise tarfile.ReadError("Invalid TAR member size")
                path_issue = _unsafe_member_issue(member.name, member.mode, encrypted=False)
                if member.isdir() and path_issue is None:
                    continue
                if state["members"] >= self.limits.max_archive_members:
                    complete_scan = False
                    break
                state["members"] += 1
                issue = path_issue
                if not issue and not member.isfile():
                    issue = "link_or_special_member_rejected"
                if not issue and member.size > self._remaining_expansion(state):
                    issue = "archive_expanded_size_limit_exceeded"
                member_data = b""
                if not issue:
                    stream = archive.extractfile(member)
                    if stream is None:
                        issue = "tar_member_not_readable"
                    else:
                        with stream:
                            member_data = stream.read(member.size + 1)
                        if len(member_data) != member.size:
                            raise tarfile.ReadError("TAR member size does not match its header")
                        else:
                            state["expanded"] += len(member_data)
                parsed.append(
                    _ArchiveMember(index, member.name, member_data, issue, member.size, offset)
                )
            if complete_scan and not _has_tar_end(data, archive.offset):
                raise tarfile.ReadError("TAR end markers are missing or invalid")
        if not plain_ustar:
            # Preserve legacy content routing for extended TAR without plain USTAR evidence.
            parsed = [member._replace(declared_size=None, header_offset=None) for member in parsed]
        return (len(parsed) if complete_scan else None), parsed

    def _route_member(
        self,
        data: bytes,
        member_name: str,
        parent_context: ParseContext,
        *,
        depth: int,
        state: dict[str, int],
        member_index: int,
        header_offset: int | None = None,
        zip_ancestry: tuple[_ArchiveOccurrence, ...] = (),
        containing_sha256: str | None = None,
    ) -> AdapterOutput:
        if (
            zip_ancestry
            and depth >= self.limits.max_archive_depth
            and data.startswith(b"PK\x03\x04")
            and zip_ancestry[-1].name.lower().endswith(".zip")
        ):
            return _unavailable_zip_scope(
                parent_context,
                zip_ancestry,
                sha256(data).hexdigest(),
                "depth_limited",
                "nested_archive_depth_limit_reached",
            )
        try:
            detected = detect_input(
                data,
                declared_media_type="unknown",
                source_metadata={"filename": member_name},
            )
        except (UnicodeError, NotImplementedError) as exc:
            if zip_ancestry and data.startswith(b"PK\x03\x04"):
                return self._route_nested_zip(
                    data,
                    "zip_feature_unsupported"
                    if isinstance(exc, NotImplementedError)
                    else "zip_malformed",
                    parent_context,
                    state,
                    zip_ancestry,
                )
            raise
        if zip_ancestry and detected.subtype in {"zip", "zip_malformed"}:
            return self._route_nested_zip(
                data, detected.subtype, parent_context, state, zip_ancestry
            )
        if detected.family == InputFamily.ARCHIVE:
            if depth >= self.limits.max_archive_depth:
                return AdapterOutput(
                    status=ProcessingState.PARTIAL,
                    warnings=("nested_archive_depth_limit_reached",),
                )
            expected, children = self._members(data, detected.subtype, state, [])
            blocks = []
            ledgers = []
            warnings = []
            completed = skipped = failed = 0
            for member in children:
                if member.issue:
                    failed += 1
                    warnings.append(
                        f"nested_member_rejected:{_safe_name(member.name)}:{member.issue}"
                    )
                    continue
                child = self._route_member(
                    member.data,
                    f"{member_name}!/{member.name}",
                    parent_context,
                    depth=depth + 1,
                    state=state,
                    member_index=member.index,
                )
                blocks.extend(child.blocks)
                ledgers.extend(child.completeness)
                warnings.extend(child.warnings)
                if child.status != ProcessingState.COMPLETE:
                    warnings.append(f"nested_member_partial:{_safe_name(member.name)}")
                if (
                    child.status in {ProcessingState.COMPLETE, ProcessingState.PARTIAL}
                    and child.blocks
                ):
                    completed += 1
                else:
                    skipped += 1
            ledger = CompletenessLedger(
                unit_name=f"nested_archive:{_safe_name(member_name)}",
                expected=expected,
                attempted=len(children),
                completed=completed,
                skipped=(expected - len(children) if expected is not None else 0) + skipped,
                failed=failed,
                reasons=tuple(warnings),
                verifiable=expected is not None,
            )
            return AdapterOutput(
                blocks=tuple(blocks),
                completeness=(ledger, *ledgers),
                warnings=tuple(warnings),
                status=ProcessingState.COMPLETE
                if ledger.is_complete()
                else ProcessingState.PARTIAL,
            )

        adapter = self.registry.resolve(detected.family, detected.subtype)
        if adapter is None:
            return AdapterOutput(
                status=ProcessingState.UNSUPPORTED,
                warnings=(f"no_member_parser_for:{detected.family.value}/{detected.subtype}",),
            )
        member_context = parent_context.model_copy(update={"detection": detected})
        bounded_output = parent_context.detection.subtype in _BOUNDED_ARCHIVE_OUTPUT
        if bounded_output:
            # Children retain unwrapped blocks. Keep those out of the outer worker buffer.
            member_context.configure_output_budget(self.limits.max_output_bytes)
        try:
            output = adapter.parse(data, member_context)
        except ParserOutputBudgetExceeded:
            if bounded_output:
                raise
            return _member_failure("ParserOutputBudgetExceeded")
        except Exception as exc:
            return _member_failure(type(exc).__name__)
        wrapped_blocks = tuple(
            _wrap_member_block(
                block,
                member_name,
                parent_context,
                member_index,
                depth,
                header_offset,
                zip_ancestry,
                containing_sha256,
            )
            for block in output.blocks
        )
        if bounded_output:
            for block in wrapped_blocks:
                parent_context.reserve_output_block(block.model_dump(mode="python"))
        return output.model_copy(update={"blocks": wrapped_blocks})

    def _route_nested_zip(
        self,
        data: bytes,
        subtype: str,
        context: ParseContext,
        state: dict[str, int],
        ancestry: tuple[_ArchiveOccurrence, ...],
    ) -> AdapterOutput:
        digest = sha256(data).hexdigest()
        if len(ancestry) >= self.limits.max_archive_depth:
            return _unavailable_zip_scope(
                context, ancestry, digest, "depth_limited", "nested_archive_depth_limit_reached"
            )
        if subtype == "zip_malformed":
            return _unavailable_zip_scope(
                context, ancestry, digest, "corrupt", "nested_zip_corrupt"
            )
        if subtype == "zip_feature_unsupported":
            return _unavailable_zip_scope(
                context, ancestry, digest, "unsupported", "nested_zip_feature_unsupported"
            )
        try:
            expected, members = self._zip_members(data, state)
        except NotImplementedError:
            return _unavailable_zip_scope(
                context, ancestry, digest, "unsupported", "nested_zip_feature_unsupported"
            )
        except (OSError, EOFError, zipfile.BadZipFile, zipfile.LargeZipFile, ZlibError, ValueError):
            return _unavailable_zip_scope(
                context, ancestry, digest, "corrupt", "nested_zip_corrupt"
            )
        result = self._process_members(
            expected, members, context, state, [], ancestry=ancestry, container_sha256=digest
        )
        complete = result.status == ProcessingState.COMPLETE
        status = _zip_scope_block(
            context,
            ancestry,
            digest,
            "complete" if complete else "partial",
            None if complete else "nested_zip_partial",
        )
        return result.model_copy(update={"blocks": (status, *result.blocks)})

    def _remaining_expansion(self, state: dict[str, int]) -> int:
        return max(0, self.limits.max_expanded_bytes - state["expanded"])


def _unsafe_member_issue(
    name: str,
    mode: int,
    *,
    encrypted: bool,
    is_regular: bool = True,
) -> str | None:
    path = PurePosixPath(name)
    if (
        not name
        or len(name) > 1024
        or "\x00" in name
        or path.is_absolute()
        or "\\" in name
        or any(part in {"", ".", ".."} for part in path.parts)
        or (path.parts and ":" in path.parts[0])
    ):
        return "unsafe_member_path"
    if stat.S_ISLNK(mode) or not is_regular:
        return "link_or_special_member_rejected"
    if encrypted:
        return "encrypted_member_rejected"
    return None


def _zip_is_directory(info: zipfile.ZipInfo) -> bool:
    # On Windows ZipInfo normalizes separators in filename, but the evidence is the original name.
    return (
        info.orig_filename.endswith("/")
        and _unsafe_member_issue(
            info.orig_filename, info.external_attr >> 16, encrypted=bool(info.flag_bits & 0x1)
        )
        is None
    )


def _has_tar_end(data: bytes, offset: int) -> bool:
    remaining = len(data) - offset
    return (
        offset % tarfile.BLOCKSIZE == 0
        and remaining >= 2 * tarfile.BLOCKSIZE
        and remaining % tarfile.BLOCKSIZE == 0
        and data.count(b"\x00", offset) == remaining
    )


def _decompress_gzip(data: bytes, output_limit: int) -> tuple[str, bytes, str | None]:
    if output_limit <= 0:
        return "gzip-member", b"", "archive_expanded_size_limit_exceeded"
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(data), mode="rb") as stream:
            expanded = stream.read(output_limit + 1)
            name = PurePosixPath(getattr(stream, "name", "gzip-member")).name or "gzip-member"
    except (OSError, EOFError) as exc:
        return "gzip-member", b"", f"invalid_gzip:{type(exc).__name__}"
    if len(expanded) > output_limit:
        return name, b"", "archive_expanded_size_limit_exceeded"
    return name, expanded, None


def _wrap_member_block(
    block: ParseBlock,
    member_path: str,
    context: ParseContext,
    member_index: int,
    depth: int,
    header_offset: int | None,
    zip_ancestry: tuple[_ArchiveOccurrence, ...],
    containing_sha256: str | None,
) -> ParseBlock:
    inner = block.locator.model_dump(mode="json")
    coordinates = {
        "member_path": member_path,
        "member_index": member_index,
        "archive_depth": depth,
        "inner_locator": inner,
    }
    if header_offset is not None:
        coordinates["header_offset"] = header_offset
    if containing_sha256 is not None:
        coordinates["archive_ancestry"] = _ancestry_coordinates(zip_ancestry)
        coordinates["container_sha256"] = containing_sha256
    return block.model_copy(
        update={
            "source_digest": context.digest,
            "run_id": context.run_id,
            "locator": Locator(
                kind="archive_member_child",
                coordinates=coordinates,
                original_label=(
                    "member path within preserved archive, followed by parser-relative locator"
                ),
            ),
        }
    )


def _safe_name(name: str) -> str:
    return name[:160].replace("\r", "_").replace("\n", "_")


def _member_failure(error_name: str) -> AdapterOutput:
    return AdapterOutput(
        status=ProcessingState.FAILED,
        warnings=(f"member_adapter_error:{error_name}",),
    )


def _member_inventory(
    context: ParseContext,
    member: _ArchiveMember,
    disposition: ArchiveDisposition,
    reason: str | None,
    zip_ancestry: tuple[_ArchiveOccurrence, ...],
    containing_sha256: str | None,
) -> ParseBlock:
    coordinates = {"member_path": member.name, "member_index": member.index}
    if member.header_offset is None:
        kind, block_id = ZIP_INVENTORY_KIND, f"zip-inventory-{member.index}"
        if containing_sha256 is not None:
            block_id = f"zip-inventory-{_scope_id(zip_ancestry)}"
            coordinates["archive_ancestry"] = _ancestry_coordinates(zip_ancestry)
            coordinates["container_sha256"] = containing_sha256
    else:
        kind, block_id = TAR_INVENTORY_KIND, f"tar-inventory-{member.header_offset}"
        coordinates["header_offset"] = member.header_offset
    return _archive_metadata(
        context,
        kind,
        block_id,
        coordinates,
        {
            "declared_size": member.declared_size,
            "sha256": None if member.issue else sha256(member.data).hexdigest(),
            "disposition": disposition,
            "reason": reason,
        },
    )


def _zip_scope_block(
    context: ParseContext,
    ancestry: tuple[_ArchiveOccurrence, ...],
    digest: str,
    state: str,
    reason: str | None,
) -> ParseBlock:
    return _archive_metadata(
        context,
        ZIP_CONTAINER_KIND,
        f"zip-container-{_scope_id(ancestry)}",
        {"archive_ancestry": _ancestry_coordinates(ancestry)},
        {"sha256": digest, "state": state, "reason": reason},
    )


def _unavailable_zip_scope(
    context: ParseContext,
    ancestry: tuple[_ArchiveOccurrence, ...],
    digest: str,
    state: str,
    reason: str,
) -> AdapterOutput:
    return AdapterOutput(
        blocks=(_zip_scope_block(context, ancestry, digest, state, reason),),
        completeness=(
            CompletenessLedger(
                unit_name=f"nested_zip:{_scope_id(ancestry)}",
                expected=None,
                attempted=0,
                completed=0,
                skipped=0,
                failed=0,
                reasons=(reason,),
                verifiable=False,
            ),
        ),
        warnings=(reason,),
        status={
            "corrupt": ProcessingState.FAILED,
            "unsupported": ProcessingState.UNSUPPORTED,
            "depth_limited": ProcessingState.PARTIAL,
        }[state],
    )


def _archive_metadata(
    context: ParseContext, kind: str, block_id: str, coordinates: dict, value: dict
) -> ParseBlock:
    payload = {
        "block_id": block_id,
        "kind": kind,
        "value": value,
        "locator": Locator(kind=kind, coordinates=coordinates),
        "source_digest": context.digest,
        "run_id": context.run_id,
        "selector_version": "m6-locator.v1",
    }
    context.reserve_output_block({**payload, "text": None, "warnings": ()})
    return ParseBlock(**payload)
