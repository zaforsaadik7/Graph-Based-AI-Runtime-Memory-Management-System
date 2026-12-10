"""Private, framed parser worker. Never accepts caller-selected modules or paths."""

from __future__ import annotations

import hashlib
import json
import os
import struct
import tempfile
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from memory_service.core.contracts import ContentDigest, Provenance, SourceItem
from memory_service.core.parsing.detection import detect_input
from memory_service.core.parsing.docling_adapter import DoclingPdfAdapter, DoclingRuntimeError
from memory_service.core.parsing.docvortex_native_adapter import (
    DocVortexNativePdfAdapter,
    DocVortexRuntimeError,
)
from memory_service.core.parsing.models import (
    AdapterOutput,
    InputFamily,
    ParseContext,
    ParserLimits,
)
from memory_service.core.parsing.output_budget import ParserOutputBudgetExceeded
from memory_service.core.parsing.ppocr_adapter import PPOCR_ROUTES, PpocrAdapter, PpocrRuntimeError
from memory_service.core.parsing.silero_adapter import MODEL_PATH, SILERO_ROUTE, SileroVadAdapter
from memory_service.core.parsing.tree_sitter_adapter import (
    TreeSitterPythonAdapter,
    TreeSitterRuntimeError,
)
from memory_service.core.parsing.unstructured_adapter import (
    UnstructuredPdfAdapter,
    UnstructuredRuntimeError,
)
from memory_service.core.parsing.whisper_adapter import WHISPER_ROUTE, WhisperBaseAdapter
from memory_service.core.parsing.whisper_backend import WHISPER_LANGUAGES, WHISPER_MODEL_PATH
from memory_service.core.parsing.windows_launcher import (
    BASELINE_RUNTIME_ID,
    DOCLING_RUNTIME_ID,
    DOCVORTEX_RUNTIME_ID,
    PPOCR_RUNTIME_ID,
    SILERO_RUNTIME_ID,
    TREE_SITTER_RUNTIME_ID,
    UNSTRUCTURED_RUNTIME_ID,
    WHISPER_RUNTIME_ID,
)

_PROTOCOL = "m6.parser.worker.v1"
_MAX_HEADER_BYTES = 64 * 1024
_WORKER_ID = "m6-isolated-worker"


def main(
    pipe_name: str | None = None,
    *,
    runtime_id: str = BASELINE_RUNTIME_ID,
    package_root: str | None = None,
    scratch_root: str | None = None,
    evaluation_language: str | None = None,
) -> int:
    pipe = None
    try:
        if os.name != "nt" or not isinstance(pipe_name, str):
            raise ValueError("named_pipe_transport_required")
        from memory_service.core.parsing.windows_ipc import (
            WindowsNamedPipeStream,
            open_named_pipe_client,
        )

        pipe = WindowsNamedPipeStream(open_named_pipe_client(pipe_name))
        header, data = _read_request(pipe)
        limits = ParserLimits.model_validate(header["limits"])
        if len(data) > limits.max_input_bytes:
            raise ValueError("input_byte_limit_exceeded")
        _apply_memory_limit(limits.max_worker_memory_bytes)

        detection = detect_input(
            data,
            declared_media_type=header["declared_media_type"],
            source_metadata=header["source_metadata"],
        )
        if not detection.supported:
            return _write_response(
                {
                    "protocol": _PROTOCOL,
                    "detection": detection,
                    "adapter_name": "unsupported-content-router",
                    "adapter_version": "0.1.0",
                    "output": AdapterOutput(status="unsupported", warnings=detection.warnings),
                },
                limits.max_output_bytes,
                pipe,
            )

        from memory_service.core.parsing.registry import build_default_registry

        route = (detection.family, detection.subtype)
        if runtime_id == BASELINE_RUNTIME_ID:
            registry = build_default_registry(
                include_pyav_media=header["include_pyav_media"] is True,
                limits=limits,
            )
            adapter = registry.resolve(detection.family, detection.subtype)
        elif not package_root:
            raise ValueError("candidate_package_directory_missing")
        elif runtime_id == TREE_SITTER_RUNTIME_ID and route == (InputFamily.CODE, "py"):
            adapter = TreeSitterPythonAdapter(limits, Path(package_root))
        elif runtime_id == DOCLING_RUNTIME_ID and route == (InputFamily.PDF, "pdf"):
            adapter = DoclingPdfAdapter(limits, Path(package_root))
        elif runtime_id == DOCVORTEX_RUNTIME_ID and route == (InputFamily.PDF, "pdf"):
            adapter = DocVortexNativePdfAdapter(limits, Path(package_root))
        elif runtime_id == PPOCR_RUNTIME_ID and route in PPOCR_ROUTES:
            if not scratch_root or not Path(scratch_root).is_absolute():
                raise PpocrRuntimeError("verified scratch directory is unavailable")
            adapter = PpocrAdapter(limits, Path(package_root).parent.parent / "models",
                                   Path(scratch_root))
        elif runtime_id == SILERO_RUNTIME_ID and route == SILERO_ROUTE:
            if not scratch_root or not Path(scratch_root).is_absolute():
                raise ValueError("verified Silero scratch directory is unavailable")
            adapter = SileroVadAdapter(
                limits, Path(package_root).parent.parent / "models" / MODEL_PATH,
                Path(scratch_root),
            )
        elif runtime_id == WHISPER_RUNTIME_ID and route == WHISPER_ROUTE:
            if (not scratch_root or not Path(scratch_root).is_absolute()
                    or evaluation_language not in WHISPER_LANGUAGES):
                raise ValueError("invalid trusted Whisper worker configuration")
            package_dir = Path(package_root)
            adapter = WhisperBaseAdapter(
                limits, package_dir, package_dir.parent.parent / "models" / WHISPER_MODEL_PATH,
                Path(scratch_root), evaluation_language,
            )
        elif runtime_id == UNSTRUCTURED_RUNTIME_ID and route == (InputFamily.PDF, "pdf"):
            if not scratch_root or not Path(scratch_root).is_absolute():
                raise UnstructuredRuntimeError("verified scratch directory is unavailable")
            # Windows virtualizes inherited TEMP for AppContainer processes. Use the exact
            # profile-owned directory supplied by the supervisor for Python and native caches.
            tempfile.tempdir = scratch_root
            os.environ.update(TEMP=scratch_root, TMP=scratch_root, NUMBA_CACHE_DIR=scratch_root)
            adapter = UnstructuredPdfAdapter(limits, Path(package_root), Path(scratch_root))
        else:
            adapter = None
        if adapter is None:
            output = AdapterOutput(
                status="unsupported", warnings=("no_validated_adapter_for_detected_family",)
            )
            name, version = "unsupported-content-router", "0.1.0"
        else:
            _apply_memory_limit(limits.max_worker_memory_bytes)
            digest = ContentDigest(algorithm="sha256", value=hashlib.sha256(data).hexdigest())
            source = SourceItem(
                source_id=_WORKER_ID,
                scope_id=_WORKER_ID,
                payload_ref="worker:stdin",
                declared_media_type=header["declared_media_type"],
                recorded_at=datetime.now(UTC),
                provenance=Provenance(kind="isolated_parser_worker"),
                content_digest=digest,
                source_metadata=header["source_metadata"],
            )
            context = ParseContext(
                source_id=_WORKER_ID,
                scope_id=_WORKER_ID,
                digest=digest,
                run_id=_WORKER_ID,
                parser_version=adapter.version,
                source=source,
                detection=detection,
            )
            context.configure_output_budget(limits.max_output_bytes)
            try:
                output = adapter.parse(data, context)
            except ParserOutputBudgetExceeded:
                accepted_blocks = context.partial_output_blocks()
                output = AdapterOutput(
                    blocks=accepted_blocks,
                    completeness=(
                        {
                            "unit_name": "adapter_output_blocks",
                            "expected": None,
                            "attempted": len(accepted_blocks) + 1,
                            "completed": len(accepted_blocks),
                            "skipped": 1,
                            "failed": 0,
                            "reasons": ("adapter_output_byte_limit_reached",),
                            "verifiable": False,
                        },
                    ),
                    warnings=("adapter_output_byte_limit_reached",),
                    status="partial",
                )
            if not isinstance(output, AdapterOutput):
                raise TypeError("adapter_output_contract_violation")
            name, version = adapter.name, adapter.version

        response = {
            "protocol": _PROTOCOL,
            "detection": detection,
            "adapter_name": name,
            "adapter_version": version,
            "output": output,
        }
        return _write_response(response, limits.max_output_bytes, pipe)
    except (TreeSitterRuntimeError, DoclingRuntimeError, DocVortexRuntimeError,
            UnstructuredRuntimeError, PpocrRuntimeError) as exc:
        error = {
            TreeSitterRuntimeError: "tree_sitter_runtime_unavailable",
            DoclingRuntimeError: "docling_runtime_unavailable",
            DocVortexRuntimeError: "docvortex_runtime_unavailable",
            PpocrRuntimeError: "ppocr_runtime_unavailable",
            UnstructuredRuntimeError: "unstructured_runtime_unavailable",
        }[type(exc)]
        return _write_response(
            {"protocol": _PROTOCOL, "error": error},
            8192,
            pipe,
        )
    except Exception:
        # Error output deliberately excludes parser text, paths, and raw exception messages.
        if pipe is None:
            return 1
        return _write_response(
            {
                "protocol": _PROTOCOL,
                "error": "parser_worker_failed",
            },
            8192,
            pipe,
        )
    finally:
        if pipe is not None:
            pipe.close()


def _read_request(stream: Any) -> tuple[dict[str, Any], bytes]:
    header_size = struct.unpack(">I", _read_exact(stream, 4))[0]
    if header_size == 0 or header_size > _MAX_HEADER_BYTES:
        raise ValueError("invalid_header_size")
    header = json.loads(_read_exact(stream, header_size), object_pairs_hook=_unique_keys)
    if not isinstance(header, dict) or header.get("protocol") != _PROTOCOL:
        raise ValueError("invalid_protocol_header")
    expected_keys = {
        "protocol",
        "declared_media_type",
        "source_metadata",
        "limits",
        "include_pyav_media",
    }
    if set(header) != expected_keys:
        raise ValueError("invalid_request_fields")
    if (
        not isinstance(header["declared_media_type"], str)
        or len(header["declared_media_type"]) > 128
    ):
        raise ValueError("invalid_media_type")
    metadata = header["source_metadata"]
    if not isinstance(metadata, dict) or set(metadata) - {"filename"}:
        raise ValueError("invalid_source_metadata")
    filename = metadata.get("filename", "")
    if not isinstance(filename, str) or len(filename) > 256 or any(c in filename for c in "\\/:\0"):
        raise ValueError("invalid_source_filename")
    source_size = struct.unpack(">Q", _read_exact(stream, 8))[0]
    limits = ParserLimits.model_validate(header["limits"])
    if source_size > limits.max_input_bytes:
        raise ValueError("input_byte_limit_exceeded")
    data = _read_exact(stream, source_size)
    return header, data


def _read_exact(stream: Any, size: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < size:
        part = stream.read(min(64 * 1024, size - len(chunks)))
        if not part:
            raise ValueError("truncated_request")
        chunks.extend(part)
    return bytes(chunks)


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def _write_response(response: dict[str, Any], maximum: int, stream: Any) -> int:
    try:
        encoded = _encode_json_bounded(response, maximum)
    except _OutputLimitExceeded:
        encoded = _encode_json_bounded(
            {"protocol": _PROTOCOL, "error": "normalized_output_exceeded_limit"}, maximum
        )
    stream.write(struct.pack(">I", len(encoded)))
    stream.write(encoded)
    return 0


class _OutputLimitExceeded(ValueError):
    """The serialized response would exceed its configured wire-size ceiling."""


def _encode_json_bounded(value: Any, maximum: int) -> bytes:
    """Serialize JSON-compatible values without ever building an over-limit byte string."""
    output = bytearray()

    def append(chunk: bytes) -> None:
        if len(output) + len(chunk) > maximum:
            raise _OutputLimitExceeded("worker response exceeded its byte ceiling")
        output.extend(chunk)

    def write_string(value: str) -> None:
        append(b'"')
        pending = bytearray()
        escapes = {
            '"': b'\\"',
            "\\": b"\\\\",
            "\b": b"\\b",
            "\f": b"\\f",
            "\n": b"\\n",
            "\r": b"\\r",
            "\t": b"\\t",
        }
        for character in value:
            codepoint = ord(character)
            if character in escapes:
                encoded = escapes[character]
            elif codepoint < 0x20 or 0xD800 <= codepoint <= 0xDFFF:
                encoded = f"\\u{codepoint:04x}".encode("ascii")
            else:
                encoded = character.encode("utf-8")
            if len(pending) + len(encoded) > 4096:
                append(bytes(pending))
                pending.clear()
            pending.extend(encoded)
        if pending:
            append(bytes(pending))
        append(b'"')

    def write(item: Any) -> None:
        if item is None:
            append(b"null")
        elif item is True:
            append(b"true")
        elif item is False:
            append(b"false")
        elif isinstance(item, str):
            write_string(item)
        elif isinstance(item, Enum):
            write(item.value)
        elif isinstance(item, BaseModel):
            write_object(
                (field_name, getattr(item, field_name)) for field_name in type(item).model_fields
            )
        elif isinstance(item, Mapping):
            write_object(item.items())
        elif isinstance(item, Sequence) and not isinstance(item, (bytes, bytearray)):
            append(b"[")
            for index, child in enumerate(item):
                if index:
                    append(b",")
                write(child)
            append(b"]")
        elif isinstance(item, (int, float)):
            append(json.dumps(item, allow_nan=False, separators=(",", ":")).encode("ascii"))
        else:
            raise TypeError(f"unsupported worker response value: {type(item).__name__}")

    def write_object(entries) -> None:
        append(b"{")
        for index, (key, child) in enumerate(entries):
            if not isinstance(key, str):
                raise TypeError("worker response object keys must be strings")
            if index:
                append(b",")
            write_string(key)
            append(b":")
            write(child)
        append(b"}")

    write(value)
    return bytes(output)


def _apply_memory_limit(limit: int) -> None:
    if os.name == "nt":
        return  # The parent configures the Job Object before this process resumes.
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    except (ImportError, OSError, ValueError) as exc:
        raise RuntimeError("operating_system_memory_cap_unavailable") from exc


if __name__ == "__main__":
    raise SystemExit(main())
