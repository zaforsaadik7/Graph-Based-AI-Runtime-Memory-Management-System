"""Bounded parser supervision using a fail-closed Windows AppContainer worker."""

from __future__ import annotations

import hashlib
import json
import os
import struct
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from shutil import rmtree
from typing import Any, Literal
from uuid import uuid4

from memory_service.core.contracts import ContentDigest, ProcessingState
from memory_service.core.parsing.candidate_deployment import verify_deployment
from memory_service.core.parsing.docling_adapter import verify_docling_response
from memory_service.core.parsing.docvortex_native_adapter import verify_docvortex_response
from memory_service.core.parsing.models import (
    AdapterOutput,
    Detection,
    InputFamily,
    ParserLimits,
)
from memory_service.core.parsing.ppocr_adapter import PPOCR_MAX_BYTES, verify_ppocr_response
from memory_service.core.parsing.silero_adapter import SILERO_MAX_BYTES, verify_silero_response
from memory_service.core.parsing.tree_sitter_adapter import (
    PYTHON_DECLARATION_NODES,
    TREE_SITTER_NAME,
    TREE_SITTER_VERSION,
)
from memory_service.core.parsing.unstructured_adapter import verify_unstructured_response
from memory_service.core.parsing.whisper_adapter import WHISPER_MAX_BYTES, verify_whisper_response
from memory_service.core.parsing.whisper_backend import WHISPER_LANGUAGES
from memory_service.core.parsing.windows_ipc import WindowsNamedPipeServer
from memory_service.core.parsing.windows_launcher import (
    BASELINE_RUNTIME_ID as _BASELINE_RUNTIME_ID,
)
from memory_service.core.parsing.windows_launcher import (
    DOCLING_RUNTIME_ID,
    DOCVORTEX_RUNTIME_ID,
    PPOCR_RUNTIME_ID,
    SILERO_RUNTIME_ID,
    TREE_SITTER_RUNTIME_ID,
    UNSTRUCTURED_RUNTIME_ID,
    WHISPER_RUNTIME_ID,
    AppContainerProfile,
    WindowsSandboxError,
    WindowsWorkerProcess,
    candidate_profile_is_current,
    create_worker_process,
    parser_profile_roots,
    prepare_appcontainer_profile,
    runtime_profile_lease,
)

_PROFILE_LOCK = threading.Lock()
_PROFILES: dict[str, AppContainerProfile] = {}
_ACTIVE_WORKERS = threading.BoundedSemaphore(2)
_PROTOCOL = "m6.parser.worker.v1"
_CANDIDATE_LOCK_NAMES = {
    TREE_SITTER_RUNTIME_ID: "tree-sitter",
    DOCLING_RUNTIME_ID: "docling-parse",
    DOCVORTEX_RUNTIME_ID: DOCVORTEX_RUNTIME_ID,
    PPOCR_RUNTIME_ID: PPOCR_RUNTIME_ID,
    SILERO_RUNTIME_ID: SILERO_RUNTIME_ID,
    WHISPER_RUNTIME_ID: WHISPER_RUNTIME_ID,
    UNSTRUCTURED_RUNTIME_ID: "unstructured-pdf",
}
_CANDIDATE_BYTE_CAPS = {
    PPOCR_RUNTIME_ID: PPOCR_MAX_BYTES,
    SILERO_RUNTIME_ID: SILERO_MAX_BYTES,
    WHISPER_RUNTIME_ID: WHISPER_MAX_BYTES,
}
_CANDIDATE_SCRATCH_PREFIXES = {
    UNSTRUCTURED_RUNTIME_ID: "unstructured-request-",
    PPOCR_RUNTIME_ID: "ppocr-request-",
    SILERO_RUNTIME_ID: "silero-request-",
    WHISPER_RUNTIME_ID: "whisper-request-",
}
WorkerDeadlinePhase = Literal["startup", "exchange", "exit"]


class ParserWorkerError(RuntimeError):
    """A parser worker failed, exceeded a limit, or could not be isolated."""

    def __init__(self, *args: object, deadline_phase: WorkerDeadlinePhase | None = None) -> None:
        super().__init__(*args)
        self.deadline_phase = deadline_phase


class ParserCapacityError(ParserWorkerError):
    """The fixed parser-worker capacity is full; callers may retry later."""


@dataclass(frozen=True, slots=True)
class _WorkerRuntime:
    runtime_id: str
    python_root: Path
    environment_root: Path
    source_root: Path
    executable: Path
    site_packages: Path

    @property
    def isolation_flags(self) -> tuple[str, ...]:
        return ("-I", "-S", "-B") if self.runtime_id != _BASELINE_RUNTIME_ID else ("-I",)


def _approved_runtime_roots(runtime_id: str) -> tuple[Path, Path, Path]:
    if runtime_id != _BASELINE_RUNTIME_ID and runtime_id not in _CANDIDATE_LOCK_NAMES:
        raise ParserWorkerError("parser worker runtime is not approved")
    source_root = Path(__file__).resolve().parents[3]
    baseline = (source_root.parent / ".venv").resolve()
    python_root = Path(sys.base_prefix).resolve()
    if runtime_id == _BASELINE_RUNTIME_ID:
        return python_root, baseline, source_root
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        raise ParserWorkerError("local application data is unavailable for the candidate runtime")
    candidate_home = Path(local).resolve() / "GraphMemoryRuntime" / "M6Parser" / f"{runtime_id}-v1"
    environment_root = (candidate_home / "venv").resolve()
    if environment_root != candidate_home / "venv" or any(
        environment_root.is_relative_to(root) or root.is_relative_to(environment_root)
        for root in (baseline, python_root, source_root)
    ):
        raise ParserWorkerError("candidate environment overlaps a shared runtime or is aliased")
    return python_root, environment_root, source_root


def _resolve_worker_runtime(runtime_id: str) -> _WorkerRuntime:
    # Only application code selects a runtime. No upload fields reach this function.
    try:
        python_root, environment_root, source_root = _approved_runtime_roots(runtime_id)
        _, prototype_environment, _ = _approved_runtime_roots(_BASELINE_RUNTIME_ID)
        active_environment = Path(sys.prefix).resolve()
        executable = (python_root / "pythonw.exe").resolve()
        site_packages = (environment_root / "Lib" / "site-packages").resolve()
        worker_entry = (source_root / "memory_service" / "core" / "parsing" / "worker.py").resolve()
        executable_valid = executable.is_relative_to(python_root) and executable.is_file()
        packages_valid = site_packages.is_relative_to(environment_root) and site_packages.is_dir()
        source_valid = worker_entry.is_relative_to(source_root) and worker_entry.is_file()
    except ParserWorkerError:
        raise
    except (OSError, RuntimeError) as exc:
        raise ParserWorkerError("approved parser runtime paths could not be resolved") from exc
    if active_environment != prototype_environment:
        raise ParserWorkerError("parser service must run from the approved prototype environment")
    if not executable_valid:
        raise ParserWorkerError("approved parser worker runtime has no valid windowless executable")
    if not packages_valid:
        raise ParserWorkerError("approved parser worker runtime has no valid package directory")
    if not source_valid:
        raise ParserWorkerError("approved parser worker runtime has no valid source entry point")
    if runtime_id in _CANDIDATE_LOCK_NAMES:
        lock_name = _CANDIDATE_LOCK_NAMES[runtime_id]
        requirements = source_root.parent / "config" / f"m6-{lock_name}-windows-x64.txt"
        try:
            verify_deployment(environment_root, requirements)
        except (OSError, RuntimeError, ValueError) as exc:
            raise ParserWorkerError(f"{runtime_id} deployment has not passed verification") from exc
    return _WorkerRuntime(
        runtime_id, python_root, environment_root, source_root, executable, site_packages
    )


def worker_limits_for_runtime(runtime_id: str, limits: ParserLimits) -> ParserLimits:
    """Apply the configured ceiling for runtimes with stricter resource limits."""
    if runtime_id not in _CANDIDATE_BYTE_CAPS:
        return limits
    return limits.model_copy(update={
        "max_input_bytes": min(limits.max_input_bytes, _CANDIDATE_BYTE_CAPS[runtime_id]),
        "max_parser_seconds": min(limits.max_parser_seconds, 30),
        "max_worker_memory_bytes": min(limits.max_worker_memory_bytes, 2 * 1024**3),
    })


def parse_source_isolated(
    data: bytes,
    *,
    declared_media_type: str,
    source_metadata: dict[str, object],
    limits: ParserLimits,
    include_pyav_media: bool = False,
    capacity_reserved: bool = False,
    runtime_id: str = _BASELINE_RUNTIME_ID,
    evaluation_language: str | None = None,
) -> tuple[Detection, AdapterOutput, str, str]:
    """Detect and parse bytes in a bounded worker; reject platforms without isolation."""
    if os.name != "nt":
        raise ParserWorkerError("no validated parser isolation provider on this platform")
    if runtime_id == WHISPER_RUNTIME_ID and evaluation_language not in WHISPER_LANGUAGES:
        raise ParserWorkerError("Whisper requires a trusted en or bn evaluation label")
    limits = worker_limits_for_runtime(runtime_id, limits)
    if len(data) > limits.max_input_bytes:
        raise ParserWorkerError("parser input exceeds the configured byte limit")
    acquired_here = False
    if not capacity_reserved:
        if not _ACTIVE_WORKERS.acquire(blocking=False):
            raise ParserCapacityError("parser capacity is full; retry the request later")
        acquired_here = True
    try:
        runtime = _resolve_worker_runtime(runtime_id)
        if runtime.runtime_id != _BASELINE_RUNTIME_ID and include_pyav_media:
            raise ParserWorkerError("candidate evaluation runtime cannot enable media routing")
        try:
            with runtime_profile_lease(runtime_id):
                return _run_windows_worker(
                    data,
                    runtime=runtime,
                    declared_media_type=declared_media_type,
                    source_metadata=source_metadata,
                    limits=limits,
                    include_pyav_media=include_pyav_media,
                    evaluation_language=evaluation_language,
                )
        except WindowsSandboxError as exc:
            raise ParserWorkerError("approved parser profile cannot be used safely") from exc
    finally:
        if acquired_here:
            _ACTIVE_WORKERS.release()


@contextmanager
def parser_capacity_slot():
    """Admit immediately with no waiting queue; the caller releases on every path."""
    if not _ACTIVE_WORKERS.acquire(blocking=False):
        raise ParserCapacityError("parser capacity is full; retry the request later")
    try:
        yield
    finally:
        _ACTIVE_WORKERS.release()


def parse_isolated(
    adapter: Any,
    data: bytes,
    context: Any,
    limits: ParserLimits,
) -> AdapterOutput:
    """Compatibility entry point for an expected adapter route."""
    if adapter.name not in {
        "stdlib-safe-structured-parser",
        "non-executing-code-parser",
        "local-document-parsers",
        "safe-archive-member-router",
        "bounded-pyav-media-inspector",
    }:
        raise ParserWorkerError("adapter has no registered isolated worker implementation")
    include_pyav = adapter.name == "bounded-pyav-media-inspector" or (
        adapter.name == "safe-archive-member-router"
        and any(
            route.startswith(("audio/", "video/"))
            for route in getattr(adapter.registry, "routes", lambda: {})()
        )
    )
    detection, output, actual_name, actual_version = parse_source_isolated(
        data,
        declared_media_type=context.source.declared_media_type,
        source_metadata=_safe_metadata(context.source.source_metadata),
        limits=limits,
        include_pyav_media=include_pyav,
    )
    if detection != context.detection or actual_name != adapter.name:
        raise ParserWorkerError("worker route does not match the expected detected route")
    if actual_version != adapter.version:
        raise ParserWorkerError("worker parser version does not match the registered route")
    return output


def _run_windows_worker(
    data: bytes,
    *,
    runtime: _WorkerRuntime,
    declared_media_type: str,
    source_metadata: dict[str, object],
    limits: ParserLimits,
    include_pyav_media: bool,
    evaluation_language: str | None = None,
) -> tuple[Detection, AdapterOutput, str, str]:
    profile = _get_profile(runtime)
    # Profile preparation grants access to verified code only. Start timing the
    # request once the supervisor is ready to launch a worker and send the source.
    deadline = time.monotonic() + limits.max_parser_seconds
    header = {
        "protocol": _PROTOCOL,
        "declared_media_type": declared_media_type[:128],
        "source_metadata": _safe_metadata(source_metadata),
        "limits": limits.model_dump(mode="json"),
        "include_pyav_media": include_pyav_media,
    }
    encoded_header = json.dumps(header, separators=(",", ":")).encode("utf-8")
    if len(encoded_header) > 64 * 1024:
        raise ParserWorkerError("parser request header exceeds its byte limit")
    request_prefix = struct.pack(">I", len(encoded_header)) + encoded_header
    request_suffix = struct.pack(">Q", len(data))

    environment = _worker_environment(runtime, profile)
    pipe = WindowsNamedPipeServer(profile.sid_text)
    scratch: Path | None = None
    scratch_prefix = _CANDIDATE_SCRATCH_PREFIXES.get(runtime.runtime_id)
    worker: WindowsWorkerProcess | None = None
    communication_done = threading.Event()
    communication_errors: list[BaseException] = []
    response_frames: list[bytes] = []
    communication_thread: threading.Thread | None = None

    try:
        if scratch_prefix is not None:
            private_temp = profile.local_data / "Temp"
            try:
                if private_temp.resolve(strict=True) != private_temp or not private_temp.is_dir():
                    raise ParserWorkerError("scratch parent is not the profile's owned Temp")
                directory = private_temp / f"{scratch_prefix}{uuid4().hex}"
                if runtime.runtime_id == UNSTRUCTURED_RUNTIME_ID:
                    directory.mkdir()
                # Other candidates create the directory as the AppContainer owner.
                scratch = directory
            except OSError as exc:
                raise ParserWorkerError("could not prepare private candidate scratch") from exc
        scratch_path = str(scratch) if scratch is not None else None
        language_option = (
            f", evaluation_language={evaluation_language!r}"
            if runtime.runtime_id == WHISPER_RUNTIME_ID else ""
        )
        bootstrap = (
            "import sys;"
            f"sys.path.insert(0,{str(runtime.site_packages)!r});"
            f"sys.path.insert(0,{str(runtime.source_root)!r});"
            "from memory_service.core.parsing.worker import main;"
            f"raise SystemExit(main({pipe.name!r}, runtime_id={runtime.runtime_id!r},"
            f" package_root={str(runtime.site_packages)!r}, scratch_root={scratch_path!r}"
            f"{language_option}))"
        )
        worker = create_worker_process(
            executable=runtime.executable,
            arguments=(*runtime.isolation_flags, "-c", bootstrap),
            environment=environment,
            cwd=runtime.source_root,
            profile=profile,
            # LPAC was tested on this host and cannot start even a trivial Python
            # worker (STATUS_ACCESS_DENIED). Use the plan's regular-AppContainer
            # fallback, which still has no network capabilities and the same ACLs.
            sandbox_level="appcontainer",
            memory_limit_bytes=limits.max_worker_memory_bytes,
            cpu_limit_seconds=limits.max_parser_seconds,
        )
        if time.monotonic() >= deadline:
            worker.terminate()
            raise ParserWorkerError(
                "parser worker startup exceeded its wall-clock limit", deadline_phase="startup"
            )
        communication_thread = threading.Thread(
            target=_exchange_request,
            args=(
                pipe,
                request_prefix,
                request_suffix,
                data,
                limits.max_output_bytes,
                response_frames,
                communication_errors,
                communication_done,
            ),
            daemon=True,
        )
        communication_thread.start()

        while not communication_done.wait(0.05):
            # The pipe reader may still be draining a response from a cleanly exited worker.
            if worker.wait(0) and (exit_code := worker.exit_code()) != 0:
                raise ParserWorkerError(
                    f"parser worker exited before response (0x{exit_code:08x})"
                )
            if time.monotonic() >= deadline:
                worker.terminate()
                raise ParserWorkerError(
                    "parser worker wall-clock limit exceeded", deadline_phase="exchange"
                )
        communication_thread.join(timeout=1)
        if communication_thread.is_alive():
            worker.terminate()
            raise ParserWorkerError("parser named-pipe exchange did not finish")
        if communication_errors:
            error_codes = ",".join(
                str(getattr(error, "winerror", None) or getattr(error, "errno", None))
                for error in communication_errors
            )
            raise ParserWorkerError(f"parser named-pipe exchange failed ({error_codes})")
        remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
        if not worker.wait(remaining_ms):
            worker.terminate()
            raise ParserWorkerError(
                "parser worker did not exit before its wall-clock limit", deadline_phase="exit"
            )
        exit_code = worker.exit_code()
        if exit_code != 0:
            raise ParserWorkerError(f"parser worker exited with status 0x{exit_code:08x}")
        if len(response_frames) != 1:
            raise ParserWorkerError("parser worker did not return exactly one response frame")
        response = _decode_response(response_frames[0], limits.max_output_bytes)
        if response.get("protocol") != _PROTOCOL:
            raise ParserWorkerError("parser worker returned an unsupported protocol version")
        if "error" in response:
            raise ParserWorkerError(f"isolated parser failed: {response['error']}")
        try:
            detection = Detection.model_validate(response["detection"])
            output = AdapterOutput.model_validate(response["output"])
            name = response["adapter_name"]
            version = response["adapter_version"]
        except (KeyError, TypeError, ValueError) as exc:
            raise ParserWorkerError("parser worker returned an invalid response") from exc
        if not isinstance(name, str) or not isinstance(version, str):
            raise ParserWorkerError("parser worker returned invalid parser identity")
        if runtime.runtime_id == TREE_SITTER_RUNTIME_ID:
            _verify_tree_sitter_response(data, detection, output, name, version)
        elif runtime.runtime_id == DOCLING_RUNTIME_ID:
            try:
                verify_docling_response(data, detection, output, name, version, limits)
            except ValueError as exc:
                raise ParserWorkerError(str(exc)) from exc
        elif runtime.runtime_id == DOCVORTEX_RUNTIME_ID:
            try:
                verify_docvortex_response(data, detection, output, name, version, limits)
            except ValueError as exc:
                raise ParserWorkerError(str(exc)) from exc
        elif runtime.runtime_id == PPOCR_RUNTIME_ID:
            try:
                verify_ppocr_response(data, detection, output, name, version, limits)
            except ValueError as exc:
                raise ParserWorkerError(str(exc)) from exc
        elif runtime.runtime_id == SILERO_RUNTIME_ID:
            try:
                verify_silero_response(data, declared_media_type, detection, output,
                                       name, version, limits)
            except ValueError as exc:
                raise ParserWorkerError(str(exc)) from exc
        elif runtime.runtime_id == WHISPER_RUNTIME_ID:
            try:
                verify_whisper_response(
                    data, header["declared_media_type"], evaluation_language, detection, output,
                    name, version, limits,
                )
            except ValueError as exc:
                raise ParserWorkerError(str(exc)) from exc
        elif runtime.runtime_id == UNSTRUCTURED_RUNTIME_ID:
            try:
                verify_unstructured_response(data, detection, output, name, version, limits)
            except ValueError as exc:
                raise ParserWorkerError(str(exc)) from exc
        return detection, output, name, version
    except WindowsSandboxError as exc:
        raise ParserWorkerError("Windows AppContainer worker could not be started safely") from exc
    finally:
        try:
            pipe.cancel_pending_io()
        finally:
            try:
                if worker is not None:
                    try:
                        if not worker.wait(0):
                            worker.terminate()
                            worker.wait(0xFFFFFFFF)
                    finally:
                        worker.close()
            finally:
                pipe.close()
                if communication_thread and communication_thread.is_alive():
                    communication_thread.join(timeout=1)
                if scratch is not None and scratch_prefix is not None:
                    _reclaim_candidate_scratch(scratch, scratch_prefix)


def _reclaim_candidate_scratch(directory: Path, prefix: str) -> None:
    try:
        if directory.resolve(strict=True) != directory or not directory.name.startswith(prefix):
            raise ParserWorkerError("candidate scratch no longer matches its request directory")
        rmtree(directory)
    except OSError as exc:
        if isinstance(exc, FileNotFoundError) and not directory.exists():
            return
        raise ParserWorkerError("could not remove private candidate scratch after exit") from exc


def _verify_tree_sitter_response(
    data: bytes, detection: Detection, output: AdapterOutput, name: str, version: str
) -> None:
    is_python = detection.supported and (detection.family, detection.subtype) == (
        InputFamily.CODE, "py"
    )
    if (name, version) != (TREE_SITTER_NAME, TREE_SITTER_VERSION):
        if (
            (name, version) == ("unsupported-content-router", "0.1.0")
            and not is_python
            and output.status == ProcessingState.UNSUPPORTED
            and not output.blocks
        ):
            return
        raise ParserWorkerError("candidate response does not match the pinned parser identity")
    if not is_python or output.status not in (
        ProcessingState.COMPLETE, ProcessingState.PARTIAL, ProcessingState.UNSUPPORTED
    ):
        raise ParserWorkerError("candidate response has an invalid route or status")
    if output.status == ProcessingState.UNSUPPORTED:
        if output.blocks:
            raise ParserWorkerError("candidate returned evidence for an unsupported result")
        return
    if not output.blocks:
        return
    spans = []
    offsets = set()
    digest = ContentDigest(algorithm="sha256", value=hashlib.sha256(data).hexdigest())
    for block in output.blocks:
        coords = block.locator.coordinates
        start, stop = coords.get("start_byte"), coords.get("end_byte_exclusive")
        if (
            block.source_digest != digest
            or block.locator.kind != "source_byte_range"
            or type(start) is not int
            or type(stop) is not int
            or not 0 <= start <= stop <= len(data)
        ):
            raise ParserWorkerError("candidate response contains an invalid source span")
        if block.kind == "python_syntax_node":
            if (
                start == stop
                or block.text is None
                or block.text.encode("utf-8") != data[start:stop]
            ):
                raise ParserWorkerError("candidate text does not match its original source bytes")
            value = block.value
            syntax = value.get("syntax_node") if isinstance(value, dict) else None
            if not isinstance(syntax, str) or (
                syntax in PYTHON_DECLARATION_NODES
                and type(value.get("module_declaration")) is not bool
            ):
                raise ParserWorkerError("candidate syntax node lacks its declared structure")
        else:
            issue = block.value.get("issue") if isinstance(block.value, dict) else None
            if (
                block.kind != "python_syntax_issue"
                or block.text is not None
                or output.status != ProcessingState.PARTIAL
                or issue not in ("missing", "error")
                or (issue == "missing" and start != stop)
            ):
                raise ParserWorkerError("candidate response contains invalid syntax issue evidence")
        last = max(start, stop - 1)
        spans.append((coords, start, last))
        offsets.update((start, last))

    # Scan disjoint intervals once, even when nested spans overlap.
    positions = {}
    line, line_start, previous = 1, 0, 0
    for offset in sorted(offsets):
        line += data.count(b"\n", previous, offset)
        final_break = data.rfind(b"\n", previous, offset)
        if final_break >= 0:
            line_start = final_break + 1
        positions[offset] = (line, offset - line_start)
        previous = offset
    for coords, start, last in spans:
        if (
            (coords.get("line_start"), coords.get("column_start_utf8_bytes")) != positions[start]
            or coords.get("line_end") != positions[last][0]
        ):
            raise ParserWorkerError("candidate response line locations differ from the source")


def _get_profile(runtime: _WorkerRuntime) -> AppContainerProfile:
    roots = parser_profile_roots(
        runtime.runtime_id, runtime.python_root, runtime.environment_root, runtime.source_root,
    )
    with _PROFILE_LOCK:
        profile = _PROFILES.get(runtime.runtime_id)
        if (
            profile is not None
            and runtime.runtime_id != _BASELINE_RUNTIME_ID
            and not candidate_profile_is_current(profile)
        ):
            profile = None
        if profile is None:
            try:
                profile = prepare_appcontainer_profile(
                    python_prefix=runtime.python_root,
                    venv_root=runtime.environment_root,
                    source_root=runtime.source_root,
                    runtime_id=runtime.runtime_id,
                )
            except WindowsSandboxError as exc:
                raise ParserWorkerError("approved parser profile could not be prepared") from exc
        if profile.runtime_id != runtime.runtime_id or profile.acl_roots != roots:
            raise ParserWorkerError("parser profile does not match the approved runtime roots")
        _PROFILES[runtime.runtime_id] = profile
        return profile


def _worker_environment(
    runtime: _WorkerRuntime, profile: AppContainerProfile
) -> dict[str, str]:
    system_root = os.environ.get("SystemRoot") or os.environ.get("WINDIR")
    if not system_root:
        raise ParserWorkerError("Windows system runtime path is unavailable")
    system32 = Path(system_root) / "System32"
    environment = {
        "LOCALAPPDATA": str(profile.local_data),
        "SystemRoot": system_root,
        "WINDIR": system_root,
        "PATH": os.pathsep.join(
            (str(runtime.environment_root), str(runtime.python_root), str(system32))
        ),
        "TEMP": str(profile.local_data / "Temp"),
        "TMP": str(profile.local_data / "Temp"),
    }
    if runtime.runtime_id == UNSTRUCTURED_RUNTIME_ID:
        environment.update(
            DO_NOT_TRACK="1",
            SCARF_NO_ANALYTICS="1",
            UNSTRUCTURED_SPACY_AUTO_INSTALL="0",
            UNSTRUCTURED_DISABLE_NOTICE="1",
            HF_HUB_OFFLINE="1",
            OPENBLAS_NUM_THREADS="1",
            OMP_NUM_THREADS="1",
        )
    return environment


def _safe_metadata(metadata: dict[str, object]) -> dict[str, object]:
    filename = next(
        (
            metadata[key]
            for key in ("filename", "file_name", "original_filename", "name")
            if isinstance(metadata.get(key), str)
        ),
        "",
    )
    normalized = str(filename).replace("\\", "/").rsplit("/", 1)[-1]
    normalized = "".join(char for char in normalized if char.isprintable())[:256]
    return {"filename": normalized}


def _exchange_request(
    pipe: WindowsNamedPipeServer,
    prefix: bytes,
    suffix: bytes,
    data: bytes,
    maximum_output: int,
    response_frames: list[bytes],
    errors: list[BaseException],
    completed: threading.Event,
) -> None:
    try:
        pipe.connect()
        pipe.write_all(prefix)
        pipe.write_all(suffix)
        pipe.write_all(data)
        length_frame = pipe.read_exact(4)
        response_size = struct.unpack(">I", length_frame)[0]
        if response_size > maximum_output:
            raise ParserWorkerError("parser worker response frame exceeds its byte limit")
        response_frames.append(length_frame + pipe.read_exact(response_size))
    except BaseException as exc:
        errors.append(exc)
    finally:
        completed.set()


def _decode_response(data: bytes, maximum: int) -> dict[str, Any]:
    if len(data) < 4:
        raise ParserWorkerError("parser worker response is truncated")
    size = struct.unpack(">I", data[:4])[0]
    if size > maximum or size != len(data) - 4:
        raise ParserWorkerError("parser worker response frame is invalid or oversized")
    try:
        response = json.loads(data[4:], object_pairs_hook=_unique_keys)
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
        raise ParserWorkerError("parser worker returned invalid JSON") from exc
    if not isinstance(response, dict):
        raise ParserWorkerError("parser worker returned an invalid result")
    return response


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result
