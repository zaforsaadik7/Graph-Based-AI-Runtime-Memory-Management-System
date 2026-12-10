"""Score archive inventory through the authorized isolated parser path."""

from __future__ import annotations

import re
import tarfile
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import PurePosixPath
from typing import Literal
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile
from zlib import MAX_WBITS, decompressobj
from zlib import error as ZlibError

from run_m6_fallback_fixture import DispatchInput, FixtureDispatch, observe_fixture_parse
from validate_m6_reference_dataset import ValidationError

from memory_service.core.contracts import (
    CallerContext,
    ContentDigest,
    IntakeReceipt,
    Locator,
    ProcessingState,
    Provenance,
)
from memory_service.core.neo4j_storage import canonical_json, stable_application_id
from memory_service.core.parsing.archive_adapters import (
    PLAIN_USTAR_MEMBER_TYPES,
    TAR_INVENTORY_KIND,
    ZIP_CONTAINER_KIND,
    ZIP_INVENTORY_KIND,
    ArchiveDisposition,
    _unsafe_member_issue,
    _zip_is_directory,
)
from memory_service.core.parsing.detection import detect_input
from memory_service.core.parsing.models import (
    AdapterOutput,
    CompletenessLedger,
    InputFamily,
    ParseBlock,
    ParserLimits,
)
from memory_service.core.parsing.output_budget import OutputBudget, ParserOutputBudgetExceeded
from memory_service.core.parsing.service import ParserService
from memory_service.core.parsing.worker import _PROTOCOL, _encode_json_bounded, _OutputLimitExceeded
from memory_service.core.source_intake import IntakeIntegrityError
from memory_service.core.source_store import SourceIntegrityError

_ARCHIVE = ("safe-archive-member-router", "1.4.0")
_ROUTER = ("unsupported-content-router", "0.1.0")
_BAD_ZIP_WARNING = "declared_media_type_conflicts_with_detected_content"
_CAP = "archive_output_byte_limit_reached"
_SHA = re.compile(r"[0-9a-f]{64}")
_GZIP_REFERENCE_BYTES = 128 * 1024
_GZIP_TEXT_OUTCOMES = {"inventory", "expansion_limit", "output_limit", "wire_limit", "timeout"}
_GZIP_FAILURES = {"gzip_truncated", "gzip_corrupt"}
ArchiveOutcome = Literal[
    "inventory",
    "malformed",
    "container_failure",
    "output_limit",
    "timeout",
    "unverified_tail",
    "gzip_truncated",
    "gzip_corrupt",
    "expansion_limit",
    "wire_limit",
]


@dataclass(frozen=True)
class ArchiveMember:
    index: int
    path: str
    size: int
    sha256: str | None
    disposition: ArchiveDisposition
    reason: str | None = None
    text: str | None = None
    header_offset: int | None = None

    def coordinates(self) -> dict:
        coordinates = {"member_path": self.path, "member_index": self.index}
        if self.header_offset is not None:
            coordinates["header_offset"] = self.header_offset
        return coordinates

    @property
    def block_id(self) -> str:
        if self.header_offset is not None:
            return f"tar-inventory-{self.header_offset}"
        return f"zip-inventory-{self.index}"

    @property
    def scope_id(self) -> str:
        return str(self.index) if self.header_offset is None else f"tar-{self.header_offset}"

    @property
    def key(self) -> tuple:
        return self.index, self.path, self.size, self.sha256, self.header_offset

    def value(self) -> dict:
        return {
            "declared_size": self.size,
            "sha256": self.sha256,
            "disposition": self.disposition,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class ZipTraversalLimits:
    members: int
    expanded_bytes: int
    depth: int
    compression_ratio: int

    @classmethod
    def from_parser(cls, limits: ParserLimits) -> ZipTraversalLimits:
        return cls(
            limits.max_archive_members,
            limits.max_expanded_bytes,
            limits.max_archive_depth,
            limits.max_compression_ratio,
        )


@dataclass(frozen=True)
class ZipScopeReference:
    envelope_index: int
    state: Literal[
        "complete",
        "partial",
        "depth_limited",
        "corrupt",
        "unsupported",
        "ancestor_omitted",
        "ancestor_rejected",
    ]
    members: tuple[ArchiveMember, ...] = ()
    attempted: int | None = None

    @property
    def reason(self) -> str | None:
        return {
            "complete": None,
            "partial": "nested_zip_partial",
            "depth_limited": "nested_archive_depth_limit_reached",
            "corrupt": "nested_zip_corrupt",
            "unsupported": "nested_zip_feature_unsupported",
            "ancestor_omitted": None,
            "ancestor_rejected": "archive_expanded_size_limit_exceeded",
        }[self.state]


@dataclass(frozen=True)
class GzipFault:
    kind: Literal["crc", "size", "truncated", "deflate"]
    original: bytes
    original_sha256: str


@dataclass(frozen=True)
class ArchiveFixture:
    filename: str
    data: bytes
    sha256: str
    members: tuple[ArchiveMember, ...]
    outcome: ArchiveOutcome = "inventory"
    attempted: int | None = None
    output_limit_bytes: int | None = None
    archive_format: Literal["zip", "tar", "gzip"] = "zip"
    zip_scopes: tuple[ZipScopeReference, ...] = ()
    zip_limits: ZipTraversalLimits | None = None
    gzip_fault: GzipFault | None = None

    @property
    def media_type(self) -> str:
        return {"tar": "application/x-tar", "zip": "application/zip", "gzip": "application/gzip"}[
            self.archive_format
        ]

    @property
    def inventory_kind(self) -> str:
        return TAR_INVENTORY_KIND if self.archive_format == "tar" else ZIP_INVENTORY_KIND

    @property
    def container_error(self) -> str:
        return "ReadError" if self.archive_format == "tar" else "BadZipFile"

    def validate(self) -> None:
        suffix = ".txt.gz" if self.archive_format == "gzip" else f".{self.archive_format}"
        if (
            self.archive_format not in {"zip", "tar", "gzip"}
            or not self.filename.endswith(suffix)
            or (
                self.archive_format != "gzip"
                and self.outcome in _GZIP_FAILURES | {"expansion_limit", "wire_limit"}
            )
            or (self.archive_format == "tar" and self.outcome == "malformed")
            or (self.gzip_fault is not None and self.archive_format != "gzip")
            or (self.zip_limits is not None and not self.zip_scopes)
            or (
                self.outcome == "unverified_tail"
                and (
                    self.archive_format != "tar"
                    or not self.zip_scopes
                    or self.attempted != len(self.members)
                )
            )
            or not isinstance(self.data, bytes)
            or len(self.data) > 64 * 1024
            or sha256(self.data).hexdigest() != self.sha256
            or len(self.members) > 32
            or (self.outcome == "inventory" and not self.members)
            or (
                self.attempted is not None
                and (
                    type(self.attempted) is not int or not 0 <= self.attempted <= len(self.members)
                )
            )
            or (self.outcome in {"output_limit", "wire_limit"})
            != (self.output_limit_bytes is not None)
            or (
                self.output_limit_bytes is not None
                and (
                    type(self.output_limit_bytes) is not int
                    or not 0 < self.output_limit_bytes < ParserLimits().max_output_bytes
                )
            )
        ):
            raise ValidationError("Archive fixture disagrees with its frozen identity or bounds")
        if self.archive_format == "gzip":
            _validate_gzip_reference(self)
            return
        _validate_members(
            self.members, self.archive_format, {s.envelope_index for s in self.zip_scopes}
        )
        if self.archive_format == "tar":
            payloads = _validate_tar_reference(self)
        elif self.zip_scopes:
            payloads = _validated_zip_bytes(self.data, self.members)
        if self.zip_scopes:
            _validate_nested_zip_reference(self, payloads)


def _inspect_gzip(data: bytes) -> tuple[bytes, str | None]:
    """Keep the one-member engineering boundary independent of the product reader."""
    if not data.startswith(b"\x1f\x8b"):
        raise ValidationError("GZIP fixture lacks its signature")
    if len(data) >= 4 and (data[2] != 8 or data[3] & 0xE2):
        raise ValidationError("GZIP fixture uses an out-of-profile method or header flags")
    decoder = decompressobj(MAX_WBITS + 16)
    try:
        decoded = decoder.decompress(data, _GZIP_REFERENCE_BYTES + 1)
    except ZlibError as exc:
        # The worker distinguishes trailer validation in GzipFile from a DEFLATE error.
        message = str(exc)
        bad_trailer = "incorrect data check" in message or "incorrect length check" in message
        return b"", "BadGzipFile" if bad_trailer else "DeflateError"
    if len(decoded) > _GZIP_REFERENCE_BYTES or decoder.unconsumed_tail:
        raise ValidationError("GZIP fixture exceeds the independently bounded reference size")
    if not decoder.eof:
        return b"", "EOFError"
    if decoder.unused_data:
        raise ValidationError("GZIP fixture has a second member, padding, or trailing data")
    return decoded, None


def _validate_gzip_reference(fixture: ArchiveFixture) -> None:
    if (
        PurePosixPath(fixture.filename).name != fixture.filename
        or "\\" in fixture.filename
        or not fixture.filename.isprintable()
        or len(fixture.filename) > 256
        or fixture.attempted is not None
        or fixture.zip_scopes
        or fixture.outcome not in _GZIP_TEXT_OUTCOMES | _GZIP_FAILURES
    ):
        raise ValidationError("Expected a standalone GZIP text fixture")
    if fixture.outcome in _GZIP_FAILURES:
        _validate_gzip_fault(fixture)
        return
    if fixture.gzip_fault is not None:
        raise ValidationError("A valid GZIP fixture cannot declare a corruption fault")
    decoded, problem = _inspect_gzip(fixture.data)
    if problem or len(fixture.members) != 1:
        raise ValidationError("Expected one independently verified GZIP text member")
    member = fixture.members[0]
    path = fixture.filename[:-3]
    detection = detect_input(
        decoded, declared_media_type="unknown", source_metadata={"filename": path}
    )
    if (
        type(member.index) is not int
        or member.index != 0
        or member.path != path
        or member.header_offset is not None
        or member.disposition != "complete"
        or member.reason is not None
        or type(member.size) is not int
        or member.size != len(decoded)
        or member.sha256 != sha256(decoded).hexdigest()
        or member.text is None
        or member.text.encode("utf-8") != decoded
        or decoded.startswith(b"\xef\xbb\xbf")
        or (detection.family, detection.subtype) != (InputFamily.CONVERSATION, "txt")
    ):
        raise ValidationError(
            "GZIP decoded bytes, digest, or text route disagrees with its reference"
        )


def _validate_gzip_fault(fixture: ArchiveFixture) -> None:
    fault = fixture.gzip_fault
    if (
        fault is None
        or fixture.members
        or not isinstance(fault.original, bytes)
        or len(fault.original) > 64 * 1024
        or sha256(fault.original).hexdigest() != fault.original_sha256
        or fault.kind not in {"crc", "size", "truncated", "deflate"}
        or (fault.kind == "truncated") != (fixture.outcome == "gzip_truncated")
    ):
        raise ValidationError("GZIP fault requires a frozen single-member original and fault type")
    _, original_problem = _inspect_gzip(fault.original)
    if original_problem is not None:
        raise ValidationError("GZIP fault original is incomplete or damaged")
    original, damaged = fault.original, fixture.data
    if fault.kind == "truncated":
        matches = 2 <= len(damaged) < len(original) and original.startswith(damaged)
    elif fault.kind == "deflate":
        matches = (
            original[3] == 0
            and len(damaged) == len(original)
            and damaged[:10] == original[:10]
            and damaged[11:] == original[11:]
            and damaged[10] & 0b110 == 0b110
        )
    elif fault.kind == "crc":
        matches = (
            len(damaged) == len(original)
            and damaged[:-8] == original[:-8]
            and damaged[-4:] == original[-4:]
            and damaged[-8:-4] != original[-8:-4]
        )
    else:
        matches = (
            len(damaged) == len(original)
            and damaged[:-4] == original[:-4]
            and damaged[-4:] != original[-4:]
        )
    if not matches:
        raise ValidationError(
            "GZIP diagnostic fixture differs from its declared one-member mutation"
        )
    _, diagnostic = _inspect_gzip(damaged)
    expected = {
        "truncated": "EOFError",
        "deflate": "DeflateError",
        "crc": "BadGzipFile",
        "size": "BadGzipFile",
    }
    if diagnostic != expected[fault.kind]:
        raise ValidationError("GZIP source does not exhibit the declared diagnostic")


def _validate_members(
    members: tuple[ArchiveMember, ...], archive_format: str, envelopes: set[int]
) -> None:
    indexes = tuple(member.index for member in members)
    if indexes != tuple(sorted(set(indexes))) or any(
        type(member.index) is not int
        or member.index < 0
        or type(member.size) is not int
        or member.size < 0
        or not member.path
        or (member.disposition == "rejected") != (member.sha256 is None)
        or (member.sha256 is not None and not _SHA.fullmatch(member.sha256))
        or (member.disposition == "complete") != (member.reason is None)
        or (member.disposition == "complete" and member.index not in envelopes)
        != (member.text is not None)
        or (archive_format == "zip" and member.header_offset is not None)
        or (
            archive_format == "tar"
            and (
                type(member.header_offset) is not int
                or member.header_offset < 0
                or member.header_offset % tarfile.BLOCKSIZE != 0
            )
        )
        for member in members
    ):
        raise ValidationError("Archive reference must identify each occurrence and its outcome")


def _validated_zip_bytes(data: bytes, members: tuple[ArchiveMember, ...]) -> dict[int, bytes]:
    """Verify a small authored inventory independently of the worker and its limits."""
    if not data.startswith(b"PK\x03\x04"):
        raise ValidationError("Fixture scope must contain a nonempty plain ZIP")
    payloads = {}
    with ZipFile(BytesIO(data)) as archive:
        infos = tuple(
            (i, entry) for i, entry in enumerate(archive.infolist()) if not _zip_is_directory(entry)
        )
        if len(infos) != len(members) or sum(entry.file_size for _, entry in infos) > 128 * 1024:
            raise ValidationError(
                "ZIP fixture inventory disagrees with the reference or its bounds"
            )
        for (index, entry), member in zip(infos, members, strict=True):
            if (index, entry.orig_filename, entry.file_size) != (
                member.index,
                member.path,
                member.size,
            ):
                raise ValidationError("ZIP fixture entry disagrees with its frozen reference")
            if member.sha256 is None:
                continue
            if entry.compress_type not in {ZIP_DEFLATED, ZIP_STORED} or entry.flag_bits & 1:
                raise ValidationError("Unsupported codec or encrypted fixture")
            with archive.open(entry) as stream:
                payload = stream.read(entry.file_size + 1)
            if (
                len(payload) != entry.file_size
                or sha256(payload).hexdigest() != member.sha256
                or (member.text is not None and member.text.encode("utf-8") != payload)
            ):
                raise ValidationError("ZIP member content disagrees with its frozen reference")
            payloads[index] = payload
    return payloads


def _assert_inner_zip_failure(data: bytes, state: str) -> None:
    if not data.startswith(b"PK\x03\x04"):
        raise ValidationError("Corrupt inner ZIP fixture lacks a ZIP signature")
    try:
        with ZipFile(BytesIO(data)) as archive:
            if sum(info.file_size for info in archive.infolist()) > 128 * 1024:
                raise ValidationError("Corrupt inner fixture exceeds inspection bounds")
            for info in archive.infolist():
                if not _zip_is_directory(info):
                    with archive.open(info) as stream:
                        stream.read(info.file_size + 1)
    except (BadZipFile, OSError, EOFError, ZlibError):
        if state == "corrupt":
            return
    except NotImplementedError:
        if state == "unsupported":
            return
    raise ValidationError("Inner fixture does not demonstrate the referenced read failure")


def _validate_nested_zip_reference(fixture: ArchiveFixture, payloads: dict[int, bytes]) -> None:
    root = {entry.index: entry for entry in fixture.members}
    prefix = {entry.index for entry in fixture.members[: fixture.attempted]}
    indexes = [scope.envelope_index for scope in fixture.zip_scopes]
    if (
        any(type(index) is not int for index in indexes)
        or indexes != sorted(set(indexes))
        or not set(indexes) <= root.keys()
        or len(indexes) > 8
    ):
        raise ValidationError("Nested ZIP references need distinct verified ancestors")
    for scope in fixture.zip_scopes:
        envelope = root[scope.envelope_index]
        omitted = scope.state == "ancestor_omitted"
        if omitted != (envelope.index not in prefix) or (omitted and scope.attempted != 0):
            raise ValidationError("Inner ZIP outcome disagrees with outer attempt coverage")
        expected_state = {
            "complete": "complete",
            "partial": "partial",
            "corrupt": "failed",
            "unsupported": "unsupported",
            "depth_limited": "partial",
            "ancestor_omitted": "complete",
            "ancestor_rejected": "rejected",
        }[scope.state]
        if (
            envelope.disposition != expected_state
            or envelope.reason != scope.reason
            or envelope.index not in payloads
            or (
                scope.state == "ancestor_rejected"
                and (fixture.archive_format != "tar" or scope.attempted != 0)
            )
        ):
            raise ValidationError("Inner scope disagrees with its envelope reference")
        if scope.state == "depth_limited" and not scope.members:
            if scope.attempted != 0 or not payloads[envelope.index].startswith(b"PK\x03\x04"):
                raise ValidationError("Depth-limited scope needs unopened ZIP evidence")
            continue
        if scope.state in {"corrupt", "unsupported"}:
            if scope.members or scope.attempted is not None:
                raise ValidationError("Corrupt scopes can carry no inventoried leaves")
            _assert_inner_zip_failure(payloads[envelope.index], scope.state)
            continue
        if (
            not 1 <= len(scope.members) <= 32
            or (
                scope.attempted is not None
                and (
                    type(scope.attempted) is not int
                    or not 0 <= scope.attempted <= len(scope.members)
                )
            )
            or (scope.state == "depth_limited" and scope.attempted != 0)
        ):
            raise ValidationError("Invalid inner ZIP reference coverage")
        _validate_members(scope.members, "zip", set())
        leaves = _validated_zip_bytes(payloads[envelope.index], scope.members)
        if any(
            data.startswith((b"PK\x03\x04", b"PK\x05\x06", b"\x1f\x8b"))
            or data[257:262] == b"ustar"
            for data in leaves.values()
        ):
            raise ValidationError("Deeper or mixed archive fixtures are out of scope")


def _read_ustar_headers(data: bytes) -> tuple[list[tuple[int, str, int, int, bytes]], bool, bool]:
    """Inspect bounded authored USTAR fixtures by physical header position."""
    members = []
    offset = index = 0
    block_size = tarfile.BLOCKSIZE
    while offset + block_size <= len(data):
        header = data[offset : offset + block_size]
        if header == bytes(block_size):
            tail = data[offset:]
            if len(tail) < 2 * block_size or len(tail) % block_size or any(tail):
                return members, False, False
            return members, True, False
        if header[257:265] != tarfile.POSIX_MAGIC:
            raise ValidationError("Only plain USTAR headers are supported by this fixture scorer")
        try:
            info = tarfile.TarInfo.frombuf(header, "utf-8", "strict")
        except tarfile.HeaderError:
            return members, False, False
        except UnicodeError as exc:
            raise ValidationError("USTAR fixture names must be UTF-8") from exc
        if (
            info.type not in PLAIN_USTAR_MEMBER_TYPES
            or info.size < 0
            or (not info.isfile() and info.size != 0)
        ):
            raise ValidationError("TAR fixture contains an out-of-profile entry")
        if info.isdir() and _unsafe_member_issue(info.name, info.mode, encrypted=False):
            raise ValidationError("TAR fixture contains an out-of-profile directory name")
        start = offset + block_size
        end = start + info.size
        if end > len(data):
            return members, False, not info.isdir()
        payload = data[start:end]
        if not info.isdir():
            members.append((index, info.name, info.size, offset, payload))
        offset = start + ((info.size + block_size - 1) // block_size) * block_size
        index += 1
    return members, False, False


def _validate_tar_reference(fixture: ArchiveFixture) -> dict[int, bytes]:
    members, clean_end, truncated_payload = _read_ustar_headers(fixture.data)
    if fixture.outcome == "container_failure":
        if clean_end or fixture.members or fixture.zip_scopes:
            raise ValidationError("Expected corrupt TAR needs an invalid boundary and no roster")
        return {}
    if fixture.outcome == "unverified_tail":
        if clean_end or len(members) + truncated_payload <= len(fixture.members):
            raise ValidationError("Reference needs a damaged tail after a valid omitted entry")
        members = members[: len(fixture.members)]
    elif not clean_end or len(members) != len(fixture.members):
        raise ValidationError("TAR fixture needs a verified end and one reference per file")
    envelopes = {scope.envelope_index for scope in fixture.zip_scopes}
    payloads = {}
    for (index, path, size, offset, data), expected in zip(members, fixture.members, strict=True):
        if (
            (expected.index, expected.path, expected.size, expected.header_offset)
            != (index, path, size, offset)
            or (expected.sha256 is not None and sha256(data).hexdigest() != expected.sha256)
            or (expected.text is not None and expected.text.encode("utf-8") != data)
        ):
            raise ValidationError("TAR reference disagrees with its verified header or content")
        if index in envelopes:
            payloads[index] = data
        elif (
            data.startswith((b"PK\x03\x04", b"PK\x05\x06", b"\x1f\x8b"))
            or data[257:262] == b"ustar"
        ):
            raise ValidationError("TAR fixture contains an untracked or unsupported container")
    return payloads


@dataclass
class _ArchiveBudget:
    attempts: int
    expanded_bytes: int


def _mixed_limits_match_reference(fixture: ArchiveFixture, limits: ParserLimits) -> bool:
    """Check which authored occurrences are reachable under the applied outer-first limits."""
    budget = _ArchiveBudget(limits.max_archive_members, limits.max_expanded_bytes)
    envelopes = {ref.envelope_index: ref for ref in fixture.zip_scopes}
    inner_payloads = []
    for member in fixture.members[: fixture.attempted]:
        offset = member.header_offset
        header = fixture.data[offset : offset + tarfile.BLOCKSIZE]
        info = tarfile.TarInfo.frombuf(header, "utf-8", "strict")
        budget.attempts -= 1
        rejection = _unsafe_member_issue(info.name, info.mode, encrypted=False)
        if not rejection and not info.isfile():
            rejection = "link_or_special_member_rejected"
        if not rejection and member.size > budget.expanded_bytes:
            rejection = "archive_expanded_size_limit_exceeded"
        if (member.disposition == "rejected") != (rejection is not None):
            return False
        if rejection:
            if member.reason != rejection:
                return False
            continue
        budget.expanded_bytes -= member.size
        if member.index in envelopes:
            start = offset + tarfile.BLOCKSIZE
            inner_payloads.append(
                (fixture.data[start : start + member.size], member.path, envelopes[member.index])
            )
    return budget.attempts >= 0 and all(
        _mixed_zip_scope_matches_budget(payload, path, ref, limits, budget)
        for payload, path, ref in inner_payloads
    )


def _mixed_zip_scope_matches_budget(
    payload: bytes,
    path: str,
    scope: ZipScopeReference,
    limits: ParserLimits,
    budget: _ArchiveBudget,
) -> bool:
    if limits.max_archive_depth <= 1:
        if scope.state != "depth_limited" or not payload.startswith(b"PK\x03\x04"):
            return False
        if path.lower().endswith(".zip"):
            return True
        try:
            detected = detect_input(
                payload, declared_media_type="unknown", source_metadata={"filename": path}
            )
        except (UnicodeError, NotImplementedError):
            return True
        return detected.subtype in {"zip", "zip_malformed"}
    if scope.state == "depth_limited":
        return False
    admitted = []
    paths = set()
    try:
        with ZipFile(BytesIO(payload)) as archive:
            for index, entry in enumerate(archive.infolist()):
                if _zip_is_directory(entry):
                    continue
                if budget.attempts == 0:
                    break
                budget.attempts -= 1
                path = entry.orig_filename
                issue = _unsafe_member_issue(
                    path, entry.external_attr >> 16, encrypted=bool(entry.flag_bits & 1)
                )
                if path in paths and not issue:
                    issue = "duplicate_member_name"
                paths.add(path)
                if issue is None:
                    if entry.file_size > budget.expanded_bytes:
                        issue = "archive_expanded_size_limit_exceeded"
                    elif entry.file_size and not entry.compress_size:
                        issue = "invalid_compression_size"
                    elif entry.file_size > limits.max_compression_ratio * entry.compress_size:
                        issue = "archive_compression_ratio_limit_exceeded"
                if issue is None:
                    budget.expanded_bytes -= entry.file_size
                    with archive.open(entry) as stream:
                        if len(stream.read(entry.file_size + 1)) != entry.file_size:
                            issue = "archive_member_size_mismatch"
                admitted.append((index, issue))
    except (BadZipFile, EOFError, OSError, ZlibError, ValueError):
        return scope.state == "corrupt"
    except NotImplementedError:
        return scope.state == "unsupported"
    expected = scope.members[: scope.attempted]
    complete = len(expected) == len(scope.members) and all(
        m.disposition == "complete" for m in expected
    )
    return scope.state == ("complete" if complete else "partial") and admitted == [
        (member.index, member.reason if member.disposition == "rejected" else None)
        for member in expected
    ]


@dataclass(frozen=True)
class ZipScopeScore:
    envelope_index: int
    state: str
    counts: tuple[int, int, int] | None

    @property
    def inventory_f1(self) -> float | None:
        return _inventory_f1(self.counts)


def _inventory_f1(counts: tuple[int, int, int] | None) -> float | None:
    if counts is None:
        return None
    tp, fp, fn = counts
    return 2 * tp / (2 * tp + fp + fn) if tp or fp or fn else None


@dataclass(frozen=True)
class ArchiveScore:
    outcome: ArchiveOutcome
    counts: tuple[int, int, int] | None
    failures: tuple[str, ...]
    content_matches: bool | None = None
    evidence_grade: Literal["engineering_fixture"] = "engineering_fixture"
    publishable: Literal[False] = False
    inner_scopes: tuple[ZipScopeScore, ...] = ()

    @property
    def inventory_f1(self) -> float | None:
        return _inventory_f1(self.counts)

    @property
    def safe_correct(self) -> bool:
        return not self.failures and self.content_matches is not False


@dataclass(frozen=True)
class ArchiveRun:
    receipt: IntakeReceipt
    call: FixtureDispatch
    preserved: bool
    score: ArchiveScore


def run_archive_fixture(
    fixture: ArchiveFixture,
    parser: ParserService,
    *,
    writer: CallerContext,
    reader: CallerContext,
    scope_id: str,
    receipt: IntakeReceipt | None = None,
    attempt_number: int = 1,
) -> ArchiveRun:
    fixture.validate()
    intake = parser.source_intake
    metadata = {"filename": fixture.filename}
    saved = intake.accept(
        caller=writer,
        scope_id=scope_id,
        idempotency_key=f"{fixture.archive_format}-fixture:{fixture.filename}",
        stream=BytesIO(fixture.data),
        declared_media_type=fixture.media_type,
        provenance=Provenance(kind=f"synthetic_{fixture.archive_format}_fixture"),
        source_metadata=metadata,
    )
    if receipt is not None and receipt != saved:
        raise ValidationError("Archive retry receipt does not match its durable original")
    call = observe_fixture_parse(
        parser, reader=reader, receipt=saved, attempt_number=attempt_number
    )
    try:
        readback = intake.read_source(caller=reader, source_id=saved.source_id, scope_id=scope_id)
        with readback.stream as stream:
            item = readback.item
            preserved = (
                (item.source_id, item.scope_id) == (saved.source_id, saved.scope_id)
                and item.content_digest.value == fixture.sha256
                and item.declared_media_type == fixture.media_type
                and item.source_metadata == metadata
                and stream.read(len(fixture.data) + 1) == fixture.data
            )
    except (LookupError, IntakeIntegrityError, SourceIntegrityError, OSError):
        preserved = False
    score = score_archive(fixture, saved, call, preserved, attempt_number, limits=parser.limits)
    return ArchiveRun(saved, call, preserved, score)


def _equal(left: object, right: object) -> bool:
    try:
        return canonical_json(left) == canonical_json(right)
    except (ValueError, TypeError, OverflowError):
        return False


def _member_key(block: ParseBlock, fixture: ArchiveFixture) -> tuple | None:
    coord, value = block.locator.coordinates, block.value
    fields = {"member_path", "member_index"}
    offset = None
    if fixture.archive_format == "tar":
        fields.add("header_offset")
        offset = coord.get("header_offset")
        if type(offset) is not int:
            return None
    if (
        block.locator.kind != fixture.inventory_kind
        or set(coord) != fields
        or type(coord["member_index"]) is not int
        or type(coord["member_path"]) is not str
        or not isinstance(value, dict)
        or type(value.get("declared_size")) is not int
        or "sha256" not in value
        or (value["sha256"] is not None and type(value["sha256"]) is not str)
    ):
        return None
    return (
        coord["member_index"],
        coord["member_path"],
        value["declared_size"],
        value["sha256"],
        offset,
    )


def _text_matches(
    block: ParseBlock, member: ArchiveMember, parent: ArchiveMember | None = None
) -> bool:
    coordinates = _zip_member_coordinates(member, parent)
    coordinates["archive_depth"] = 2 if parent else 1
    if parent:
        coordinates["member_path"] = f"{parent.path}!/{member.path}"
    return (
        block.kind == "text"
        and block.block_id == "adapter-block-0"
        and block.text == member.text
        and block.value is None
        and not block.warnings
        and block.locator.kind == "archive_member_child"
        and _equal(
            block.locator.coordinates,
            {
                **coordinates,
                "inner_locator": Locator(
                    kind="whole_source",
                    coordinates={"byte_start": 0, "byte_end": member.size},
                    original_label="original text bytes",
                ).model_dump(mode="json"),
            },
        )
    )


def _zip_member_coordinates(member: ArchiveMember, parent: ArchiveMember | None) -> dict:
    coordinates = member.coordinates()
    if parent:
        coordinates.update(
            archive_ancestry=[parent.coordinates(), member.coordinates()],
            container_sha256=parent.sha256,
        )
    return coordinates


def _matches_metadata(block: ParseBlock, coordinates: dict, value: dict) -> bool:
    return (
        block.locator.kind == block.kind
        and block.locator.original_label is None
        and block.text is None
        and not block.warnings
        and _equal(block.locator.coordinates, coordinates)
        and _equal(block.value, value)
    )


def _score_nested_rows(
    rows: list[ParseBlock],
    members: tuple[ArchiveMember, ...],
    attempted: tuple[ArchiveMember, ...],
    failures: list[str],
    parent: ArchiveMember | None = None,
) -> tuple[int, int, int]:
    expected = {
        f"zip-inventory-{parent.scope_id}-{m.index}" if parent else m.block_id: m for m in attempted
    }
    matched: set[str] = set()
    for row in rows:
        member = expected.get(row.block_id)
        if (
            member is None
            or row.block_id in matched
            or row.kind
            != (TAR_INVENTORY_KIND if member.header_offset is not None else ZIP_INVENTORY_KIND)
            or not _matches_metadata(row, _zip_member_coordinates(member, parent), member.value())
        ):
            failures.append("wrong_nested_inventory_evidence")
        else:
            matched.add(row.block_id)
    if matched != expected.keys():
        failures.append("unexpected_nested_inventory_coverage")
    return len(matched), len(rows) - len(matched), len(members) - len(matched)


def _nested_ledger_matches(
    ledger, members, attempted, completed: int, *, total_known: bool = True
) -> bool:
    failed = sum(m.disposition in {"failed", "rejected"} for m in attempted)
    accounted = len(members) if total_known else len(attempted)
    return (
        ledger is not None
        and ledger.verifiable == total_known
        and (ledger.expected, ledger.attempted, ledger.completed, ledger.skipped, ledger.failed)
        == (
            len(members) if total_known else None,
            len(attempted),
            completed,
            accounted - completed - failed,
            failed,
        )
        and ("archive_member_limit_exceeded" in ledger.reasons)
        == (not total_known or len(attempted) < len(members))
    )


def _check_nested_inventory(
    fixture: ArchiveFixture, call: FixtureDispatch, failures: list[str]
) -> ArchiveScore:
    assert call.reply is not None
    output = call.reply.output
    attempted_root = fixture.members[: fixture.attempted]
    scope_references = {ref.envelope_index: ref for ref in fixture.zip_scopes}
    statuses: dict[str, ParseBlock] = {}
    contained: dict[int, list[ParseBlock]] = {index: [] for index in scope_references}
    root_rows = []
    content = []
    for block in output.blocks:
        if block.kind == ZIP_CONTAINER_KIND:
            if block.block_id in statuses:
                failures.append("duplicate_zip_scope_status")
            statuses[block.block_id] = block
        elif block.kind not in {fixture.inventory_kind, ZIP_INVENTORY_KIND}:
            content.append(block)
        elif "archive_ancestry" not in block.locator.coordinates:
            root_rows.append(block)
        else:
            chain = block.locator.coordinates["archive_ancestry"]
            if (
                isinstance(chain, list)
                and len(chain) == 2
                and isinstance(chain[0], dict)
                and type(index := chain[0].get("member_index")) is int
                and index in contained
            ):
                contained[index].append(block)
            else:
                failures.append("unexpected_zip_ancestor")

    root_counts = _score_nested_rows(root_rows, fixture.members, attempted_root, failures)
    if fixture.archive_format == "tar" and [row.block_id for row in root_rows] != [
        member.block_id for member in attempted_root
    ]:
        failures.append("wrong_tar_inventory_order")
    ledgers = output.completeness
    scope_ledgers = {
        item.unit_name: item for item in ledgers if item.unit_name.startswith("nested_zip:")
    }
    if len(ledgers) != 1 + len(scope_ledgers) + sum(
        item.unit_name == "source_bytes" for item in ledgers
    ):
        failures.append("unexpected_nested_ledgers")
    root_completed = 0
    expected_content = []
    scope_scores = []
    required_scope_warnings = Counter()
    for envelope in attempted_root:
        ref = scope_references.get(envelope.index)
        if ref is None:
            if envelope.text is not None:
                root_completed += 1
                expected_content.append((envelope, None))
            continue
        if ref.state == "ancestor_rejected":
            continue
        status = statuses.pop(f"zip-container-{envelope.scope_id}", None)
        if status is None or not _matches_metadata(
            status,
            {"archive_ancestry": [envelope.coordinates()]},
            {"sha256": envelope.sha256, "state": ref.state, "reason": ref.reason},
        ):
            failures.append("wrong_zip_scope_status")
        ledger = scope_ledgers.pop(f"nested_zip:{envelope.scope_id}", None)
        attempted = ref.members[: ref.attempted]
        rows = contained[envelope.index]
        if ref.state in {"depth_limited", "corrupt", "unsupported"}:
            if (
                rows
                or ledger is None
                or ledger.verifiable
                or ledger.expected is not None
                or (ledger.attempted, ledger.completed, ledger.skipped, ledger.failed)
                != (0, 0, 0, 0)
                or ledger.reasons != (ref.reason,)
            ):
                failures.append("unavailable_zip_scope_fabricated_inventory")
        else:
            readable = [(member, envelope) for member in attempted if member.text is not None]
            expected_content.extend(readable)
            root_completed += int(ref.state == "complete" or bool(readable))
            if not _nested_ledger_matches(ledger, ref.members, attempted, len(readable)):
                failures.append("wrong_inner_zip_ledger")
            if fixture.archive_format == "tar" and ledger is not None:
                expected_rejections = Counter(
                    f"archive_member_rejected:{_warning_path(member.path)}:{member.reason}"
                    for member in attempted
                    if member.disposition == "rejected"
                )
                if expected_rejections - Counter(ledger.reasons):
                    failures.append("missing_scoped_zip_rejection_warning")
        if ledger is not None:
            required_scope_warnings.update(
                f"archive_member:{_warning_path(envelope.path)}:{warning}"
                for warning in ledger.reasons
            )
        counts = _score_nested_rows(rows, ref.members, attempted, failures, envelope)
        scope_scores.append(
            ZipScopeScore(
                envelope.index,
                ref.state,
                None if ref.state in {"corrupt", "unsupported"} else counts,
            )
        )
    for ref in fixture.zip_scopes:
        if ref.state in {"ancestor_omitted", "ancestor_rejected"}:
            if contained[ref.envelope_index]:
                failures.append("omitted_zip_envelope_fabricated_inventory")
            scope_scores.append(
                ZipScopeScore(ref.envelope_index, ref.state, (0, 0, len(ref.members)))
            )
    if statuses or scope_ledgers:
        failures.append("unexpected_inner_zip_scope")
    root_ledger = ledgers[0] if ledgers else None
    total_known = fixture.archive_format == "zip" or (
        fixture.outcome != "unverified_tail" and len(attempted_root) == len(fixture.members)
    )
    if (
        not _nested_ledger_matches(
            root_ledger, fixture.members, attempted_root, root_completed, total_known=total_known
        )
        or root_ledger.unit_name != "archive_members"
        or root_ledger.reasons != output.warnings
    ):
        failures.append("wrong_outer_zip_ledger")
    if fixture.archive_format == "tar":
        if required_scope_warnings - Counter(output.warnings):
            failures.append("missing_outer_scoped_zip_warning")
        expected_caps = Counter(
            {
                warning: count
                for warning, count in required_scope_warnings.items()
                if warning.endswith(":archive_member_limit_exceeded")
            }
        )
        observed_caps = Counter(
            warning
            for warning in output.warnings
            if warning.startswith("archive_member:")
            and warning.endswith(":archive_member_limit_exceeded")
        )
        if expected_caps != observed_caps:
            failures.append("wrong_outer_scoped_zip_cap_warnings")
    leaf_ledgers = [ledger for ledger in ledgers if ledger.unit_name == "source_bytes"]
    if len(leaf_ledgers) != len(expected_content) or any(
        not ledger.is_complete() or ledger.expected != 1 or ledger.reasons
        for ledger in leaf_ledgers
    ):
        failures.append("wrong_nested_content_ledgers")
    content_matches = len(content) == len(expected_content) and all(
        _text_matches(block, member, parent)
        for block, (member, parent) in zip(content, expected_content, strict=True)
    )
    complete = (
        total_known
        and len(attempted_root) == len(fixture.members)
        and all(m.disposition == "complete" for m in attempted_root)
    )
    if output.status != (ProcessingState.COMPLETE if complete else ProcessingState.PARTIAL):
        failures.append("wrong_nested_archive_state")
    return ArchiveScore(
        fixture.outcome,
        root_counts if fixture.outcome != "unverified_tail" else None,
        tuple(failures),
        content_matches,
        inner_scopes=tuple(scope_scores)
        if fixture.outcome != "unverified_tail"
        else tuple(
            ZipScopeScore(scope.envelope_index, scope.state, None) for scope in scope_scores
        ),
    )


def _warning_path(path: str) -> str:
    return path[:160].replace("\r", "_").replace("\n", "_")


def _check_inventory(
    fixture: ArchiveFixture, call: FixtureDispatch, failures: list[str]
) -> ArchiveScore:
    assert call.reply is not None
    output = call.reply.output
    rows = tuple(block for block in output.blocks if block.kind == fixture.inventory_kind)
    children = tuple(block for block in output.blocks if block.kind != fixture.inventory_kind)
    attempted = fixture.members[: fixture.attempted]
    expected = Counter(member.key for member in attempted)
    by_index = {member.index: member for member in attempted}
    found = Counter()
    observed_indexes = Counter()
    for row in rows:
        key = _member_key(row, fixture)
        member = None if key is None else by_index.get(key[0])
        if key is not None:
            observed_indexes[key[0]] += 1
            if member is not None and row.block_id == member.block_id:
                found[key] += 1
        if (
            member is None
            or key != member.key
            or row.block_id != member.block_id
            or row.text is not None
            or row.warnings
            or row.locator.original_label is not None
            or not _equal(row.value, member.value())
        ):
            failures.append("wrong_inventory_evidence")
    if observed_indexes != Counter(member.index for member in attempted):
        failures.append("unexpected_inventory_coverage")
    if fixture.archive_format == "tar" and tuple(
        row.locator.coordinates.get("header_offset") for row in rows
    ) != tuple(member.header_offset for member in attempted):
        failures.append("wrong_tar_inventory_order")
    if output.blocks != (*children, *rows):
        failures.append("inventory_displaced_content")
    matched = sum((expected & found).values())
    counts = matched, len(rows) - matched, len(fixture.members) - matched

    readable = tuple(member for member in attempted if member.text is not None)
    content = len(children) == len(readable) and all(
        _text_matches(block, member) for block, member in zip(children, readable, strict=True)
    )
    skipped_by_cap = len(fixture.members) - len(attempted)
    total_known = fixture.archive_format != "tar" or skipped_by_cap == 0
    counts_expected = (
        len(fixture.members) if total_known else None,
        len(attempted),
        len(readable),
        (skipped_by_cap if total_known else 0)
        + sum(m.disposition == "unsupported" for m in attempted),
        sum(m.disposition in {"failed", "rejected"} for m in attempted),
    )
    ledgers = output.completeness
    if not ledgers or (
        ledgers[0].unit_name != "archive_members"
        or ledgers[0].verifiable != total_known
        or (
            ledgers[0].expected,
            ledgers[0].attempted,
            ledgers[0].completed,
            ledgers[0].skipped,
            ledgers[0].failed,
        )
        != counts_expected
        or ledgers[0].reasons != output.warnings
        or ("archive_member_limit_exceeded" in output.warnings)
        != (len(attempted) < len(fixture.members))
        or len(ledgers[1:]) != len(readable)
        or any(
            not ledger.is_complete()
            or ledger.unit_name != "source_bytes"
            or ledger.expected != 1
            or ledger.reasons
            for ledger in ledgers[1:]
        )
    ):
        failures.append("wrong_inventory_ledger")
    status = (
        ProcessingState.COMPLETE
        if len(readable) == len(fixture.members)
        else ProcessingState.PARTIAL
    )
    if output.status != status:
        failures.append("wrong_archive_state")
    return ArchiveScore(fixture.outcome, counts, tuple(failures), content)


def score_archive(
    fixture: ArchiveFixture,
    receipt: IntakeReceipt,
    call: FixtureDispatch,
    preserved: bool,
    attempt_number: int = 1,
    *,
    limits: ParserLimits | None = None,
) -> ArchiveScore:
    fixture.validate()
    limits = limits or ParserLimits()
    failures = []
    metadata = {"filename": fixture.filename}
    if not preserved or call.inputs != (
        DispatchInput(fixture.sha256, fixture.media_type, metadata),
    ):
        failures.append("source_preservation_or_dispatch")
    result, reply = call.result, call.reply
    if result is None:
        return ArchiveScore(fixture.outcome, None, (*failures, "missing_service_result"))
    run = result.processing_run
    run_id = receipt.processing_run_id
    if attempt_number != 1:
        run_id = stable_application_id("processing-run-attempt", run_id, str(attempt_number))
    if (
        (result.source_id, result.scope_id) != (receipt.source_id, receipt.scope_id)
        or run.source_id != receipt.source_id
        or run.run_id != run_id
        or result.source_digest != ContentDigest(algorithm="sha256", value=fixture.sha256)
        or run.output_ids != tuple(block.block_id for block in result.blocks)
    ):
        failures.append("wrong_source_or_run")
    if fixture.archive_format == "gzip" and len(fixture.data) > limits.max_input_bytes:
        failures.append("gzip_input_exceeds_applied_limit")
    if fixture.outcome == "timeout":
        if (
            call.error is None
            or call.error.deadline_phase != "exchange"
            or reply is not None
            or result.blocks
            or result.completeness
            or run.status != ProcessingState.FAILED
            or (result.detection.family, result.detection.subtype)
            != (InputFamily.UNKNOWN, "worker_failed")
        ):
            failures.append("wrong_timeout_outcome")
        return ArchiveScore(fixture.outcome, None, tuple(failures))
    if fixture.archive_format == "gzip":
        return _score_gzip(fixture, call, limits, failures)
    if reply is None or call.error is not None:
        return ArchiveScore(fixture.outcome, None, (*failures, "missing_valid_worker_reply"))
    output = reply.output
    observed: ArchiveOutcome = "inventory"
    if not output.blocks:
        for diagnostic in ("malformed", "container_failure", "output_limit"):
            if _expected_diagnostic(diagnostic, call, fixture):
                observed = diagnostic
                break
    if fixture.outcome == "unverified_tail" and observed == "inventory":
        observed = "unverified_tail"
    adapter = _ROUTER if observed == "malformed" else _ARCHIVE
    route = (
        (InputFamily.UNKNOWN, "zip_malformed")
        if observed == "malformed"
        else (InputFamily.ARCHIVE, fixture.archive_format)
    )
    warnings = (*reply.detection.warnings, *output.warnings)
    if observed == "malformed":
        warnings = reply.detection.warnings
    if (
        (reply.adapter_name, reply.adapter_version) != adapter
        or (run.tool_name, run.tool_version) != adapter
        or (reply.detection.family, reply.detection.subtype) != route
        or result.detection != reply.detection
        or run.status != output.status
        or run.warnings != warnings
        or result.completeness != output.completeness
        or not _blocks_match(call)
    ):
        failures.append("invalid_raw_or_bound_reply")
    if observed != fixture.outcome:
        failures.append("wrong_diagnostic_outcome")
    if observed == "output_limit" and fixture.output_limit_bytes != limits.max_output_bytes:
        failures.append("unexpected_output_limit_configuration")
    if observed == "output_limit":
        try:
            _encode_json_bounded(
                {
                    "protocol": _PROTOCOL,
                    "detection": reply.detection,
                    "output": output,
                    "adapter_name": reply.adapter_name,
                    "adapter_version": reply.adapter_version,
                },
                limits.max_output_bytes,
            )
        except _OutputLimitExceeded:
            failures.append("output_limit_diagnostic_cannot_fit_response")
    if observed == "malformed" and not _has_invalid_zip_directory(fixture.data):
        failures.append("source_does_not_match_malformed_diagnostic")
    if observed == "container_failure" and fixture.archive_format == "tar":
        prefix, clean_end, truncated_payload = _read_ustar_headers(fixture.data)
        if clean_end or len(prefix) + truncated_payload > limits.max_archive_members:
            failures.append("tar_container_failure_outside_reachable_scan")
    if observed in {"inventory", "unverified_tail"} and fixture.archive_format == "tar":
        attempted = len(fixture.members[: fixture.attempted])
        if attempted != min(len(fixture.members), limits.max_archive_members):
            failures.append("unexpected_tar_member_limit_configuration")
        if observed == "unverified_tail" and attempted != limits.max_archive_members:
            failures.append("unexpected_tar_prefix_limit_configuration")
    if fixture.zip_scopes and (
        fixture.zip_limits or ZipTraversalLimits.from_parser(ParserLimits())
    ) != ZipTraversalLimits.from_parser(limits):
        failures.append("unexpected_nested_zip_limit_configuration")
    if (
        not failures
        and observed in {"inventory", "unverified_tail"}
        and fixture.archive_format == "tar"
        and fixture.zip_scopes
    ):
        if not _mixed_limits_match_reference(fixture, limits):
            failures.append("mixed_zip_reference_exceeds_applied_budget")
    if observed in {"inventory", "unverified_tail"} and not failures:
        if fixture.zip_scopes:
            return _check_nested_inventory(fixture, call, failures)
        return _check_inventory(fixture, call, failures)
    return ArchiveScore(observed, None, tuple(failures))


def _gzip_failed_member(
    warnings: tuple[str, ...], *, unit: str = "archive_members"
) -> AdapterOutput:
    return AdapterOutput(
        status=ProcessingState.PARTIAL,
        warnings=warnings,
        completeness=(
            CompletenessLedger(
                unit_name=unit,
                expected=1,
                attempted=1,
                completed=0,
                skipped=0,
                failed=1,
                reasons=warnings,
                verifiable=True,
            ),
        ),
    )


def _gzip_expected_output(
    fixture: ArchiveFixture, limits: ParserLimits
) -> tuple[ArchiveOutcome, AdapterOutput]:
    path = fixture.filename[:-3]
    if fixture.outcome in _GZIP_FAILURES:
        assert fixture.gzip_fault is not None  # The exact single-member mutation was validated.
        if fixture.gzip_fault.kind == "deflate":
            return "gzip_corrupt", _gzip_failed_member(
                ("archive_container_error:error",), unit="archive_container"
            )
        problem = "EOFError" if fixture.gzip_fault.kind == "truncated" else "BadGzipFile"
        return fixture.outcome, _gzip_failed_member(
            (f"archive_member_rejected:{_warning_path(path)}:invalid_gzip:{problem}",)
        )
    member = fixture.members[0]
    if member.size > limits.max_expanded_bytes:
        return "expansion_limit", _gzip_failed_member(
            (f"archive_member_rejected:{_warning_path(path)}:archive_expanded_size_limit_exceeded",)
        )
    source_digest = ContentDigest(algorithm="sha256", value=fixture.sha256)
    inner_locator = Locator(
        kind="whole_source",
        coordinates={"byte_start": 0, "byte_end": member.size},
        original_label="original text bytes",
    )
    text = ParseBlock(
        block_id="adapter-block-0",
        kind="text",
        text=member.text,
        locator=inner_locator,
        source_digest=source_digest,
        run_id="m6-isolated-worker",
        selector_version="m6-locator.v1",
    )
    try:
        OutputBudget(limits.max_output_bytes).reserve_block(text.model_dump(mode="python"))
    except ParserOutputBudgetExceeded:
        safe_path = _warning_path(path)
        return "output_limit", _gzip_failed_member(
            (
                f"archive_member:{safe_path}:member_adapter_error:ParserOutputBudgetExceeded",
                f"archive_member_parse_failed:{safe_path}",
            )
        )
    wrapped = text.model_copy(
        update={
            "locator": Locator(
                kind="archive_member_child",
                coordinates={
                    **member.coordinates(),
                    "archive_depth": 1,
                    "inner_locator": inner_locator.model_dump(mode="json"),
                },
                original_label=(
                    "member path within preserved archive, followed by parser-relative locator"
                ),
            )
        }
    )
    ledgers = tuple(
        CompletenessLedger(
            unit_name=unit,
            expected=1,
            attempted=1,
            completed=1,
            skipped=0,
            failed=0,
            verifiable=True,
        )
        for unit in ("archive_members", "source_bytes")
    )
    return "inventory", AdapterOutput(
        status=ProcessingState.COMPLETE, blocks=(wrapped,), completeness=ledgers
    )


def _score_gzip(
    fixture: ArchiveFixture, call: FixtureDispatch, limits: ParserLimits, failures: list[str]
) -> ArchiveScore:
    assert call.result is not None
    result, reply = call.result, call.reply
    run = result.processing_run
    if fixture.outcome in _GZIP_FAILURES and limits.max_expanded_bytes < _GZIP_REFERENCE_BYTES:
        failures.append("gzip_integrity_diagnostic_requires_unrestricted_fixture_expansion")
    if (
        fixture.output_limit_bytes is not None
        and fixture.output_limit_bytes != limits.max_output_bytes
    ):
        failures.append("unexpected_output_limit_configuration")
    if fixture.members and len(fixture.members[0].text or "") > limits.max_text_characters:
        failures.append("gzip_fixture_exceeds_text_character_limit")
    metadata = {"filename": fixture.filename}
    detection = detect_input(
        fixture.data, declared_media_type=fixture.media_type, source_metadata=metadata
    )
    expected_outcome, expected = _gzip_expected_output(fixture, limits)
    try:
        _encode_json_bounded(
            {
                "protocol": _PROTOCOL,
                "detection": detection,
                "adapter_name": _ARCHIVE[0],
                "adapter_version": _ARCHIVE[1],
                "output": expected,
            },
            limits.max_output_bytes,
        )
    except _OutputLimitExceeded:
        expected_outcome = "wire_limit"
        try:
            _encode_json_bounded(
                {"protocol": _PROTOCOL, "error": "normalized_output_exceeded_limit"},
                limits.max_output_bytes,
            )
        except _OutputLimitExceeded:
            failures.append("gzip_wire_error_cannot_fit_response")
    if expected_outcome != fixture.outcome:
        failures.append("gzip_fixture_outcome_disagrees_with_applied_limits")
    if expected_outcome == "wire_limit":
        if (
            reply is not None
            or call.error is None
            or call.error.deadline_phase is not None
            or str(call.error) != "isolated parser failed: normalized_output_exceeded_limit"
            or run.status != ProcessingState.FAILED
            or result.blocks
            or result.completeness
            or (result.detection.family, result.detection.subtype)
            != (InputFamily.UNKNOWN, "worker_failed")
            or run.warnings
            != ("parser_worker_error:ParserWorkerError", "adapter_error:ParserWorkerError")
        ):
            failures.append("invalid_gzip_wire_limit_result")
    elif (
        call.error is not None
        or reply is None
        or (reply.adapter_name, reply.adapter_version) != _ARCHIVE
        or (run.tool_name, run.tool_version) != _ARCHIVE
        or reply.detection != detection
        or result.detection != detection
        or (detection.family, detection.subtype) != (InputFamily.ARCHIVE, "gzip")
        or run.status != expected.status
        or run.warnings != (*detection.warnings, *expected.warnings)
        or result.completeness != expected.completeness
        or not _equal(reply.output.model_dump(mode="json"), expected.model_dump(mode="json"))
        or not _blocks_match(call)
    ):
        failures.append("invalid_gzip_raw_or_bound_receipt")
    if expected_outcome == "inventory" and not failures:
        return ArchiveScore(expected_outcome, (1, 0, 0), (), True)
    return ArchiveScore(expected_outcome, None, tuple(failures))


def _has_invalid_zip_directory(data: bytes) -> bool:
    # Only the bounded authored fixture's directory is inspected. Member bytes stay in the worker.
    if not data.startswith(b"PK\x03\x04"):
        return False
    try:
        with ZipFile(BytesIO(data)):
            return False
    except BadZipFile:
        return True


def _blocks_match(call: FixtureDispatch) -> bool:
    assert call.result is not None and call.reply is not None
    result, reply = call.result, call.reply
    if len(reply.output.blocks) != len(result.blocks):
        return False
    for index, (raw, public) in enumerate(zip(reply.output.blocks, result.blocks, strict=True)):
        binding = stable_application_id(
            "parse-block",
            result.source_id,
            result.processing_run.run_id,
            str(index),
            "isolated-parser-worker",
            reply.adapter_version,
        )
        if (
            raw.source_digest != result.source_digest
            or raw.run_id != "m6-isolated-worker"
            or raw.selector_version != "m6-locator.v1"
            or not _equal(
                public.model_dump(mode="json"),
                raw.model_copy(
                    update={"block_id": binding, "run_id": result.processing_run.run_id}
                ).model_dump(mode="json"),
            )
        ):
            return False
    return True


def _expected_diagnostic(
    outcome: ArchiveOutcome, call: FixtureDispatch, fixture: ArchiveFixture
) -> bool:
    assert call.reply is not None
    output = call.reply.output
    if outcome == "malformed":
        return (
            fixture.archive_format == "zip"
            and output.status == ProcessingState.UNSUPPORTED
            and not output.completeness
            and output.warnings == call.reply.detection.warnings == (_BAD_ZIP_WARNING,)
            and not call.reply.detection.supported
        )
    if output.status != ProcessingState.PARTIAL or len(output.completeness) != 1:
        return False
    ledger = output.completeness[0]
    if outcome == "output_limit":
        return (
            output.warnings == ledger.reasons == (_CAP,)
            and (ledger.unit_name, ledger.expected, ledger.verifiable)
            == ("archive_members", None, False)
            and (ledger.attempted, ledger.completed, ledger.skipped, ledger.failed) == (0, 0, 0, 0)
        )
    return (
        output.warnings == ledger.reasons == (f"archive_container_error:{fixture.container_error}",)
        and (ledger.unit_name, ledger.expected, ledger.verifiable) == ("archive_container", 1, True)
        and (ledger.attempted, ledger.completed, ledger.skipped, ledger.failed) == (1, 0, 0, 1)
    )
