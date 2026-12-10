"""Authorized M5-to-M6 orchestration; it does not persist graph records."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import BinaryIO
from uuid import uuid4

from memory_service.core.contracts import (
    CallerContext,
    ContentDigest,
    IntakeReceipt,
    IntakeState,
    ProcessingRun,
    ProcessingState,
)
from memory_service.core.neo4j_storage import stable_application_id
from memory_service.core.parsing.detection import detect_input
from memory_service.core.parsing.isolated import (
    ParserCapacityError,
    parse_source_isolated,
    parser_capacity_slot,
)
from memory_service.core.parsing.models import (
    AdapterOutput,
    CompletenessLedger,
    Detection,
    InputFamily,
    ParseBlock,
    ParseContext,
    ParseResult,
    ParserLimits,
)
from memory_service.core.parsing.ppocr_adapter import PPOCR_MAX_BYTES
from memory_service.core.parsing.registry import AdapterRegistry
from memory_service.core.parsing.silero_adapter import SILERO_MAX_BYTES
from memory_service.core.parsing.whisper_adapter import WHISPER_MAX_BYTES
from memory_service.core.parsing.whisper_backend import WHISPER_LANGUAGES
from memory_service.core.parsing.windows_launcher import (
    DOCVORTEX_RUNTIME_ID,
    PPOCR_RUNTIME_ID,
    SILERO_RUNTIME_ID,
    WHISPER_RUNTIME_ID,
)
from memory_service.core.source_intake import SourceIntakeService

ROUTER_NAME = "memory-service-m6-router"
ROUTER_VERSION = "0.1.0"
_ALLOWED_RECEIPT_STATES = {
    IntakeState.RECEIVED,
    IntakeState.PROCESSING,
    IntakeState.RETRYABLE,
}


class ParserInputTooLargeError(ValueError):
    pass


class ParserSourceIntegrityError(ValueError):
    pass


class ParserService:
    """Read an authorized immutable source, detect it, and call one family route."""

    def __init__(
        self,
        source_intake: SourceIntakeService,
        registry: AdapterRegistry,
        *,
        limits: ParserLimits | None = None,
        test_adapter_executor: Callable[[object, bytes, ParseContext], AdapterOutput] | None = None,
    ) -> None:
        self.source_intake = source_intake
        self.registry = registry
        self.limits = limits or ParserLimits()
        # Explicit injection exists only for unit tests of adapters and router contracts.
        self._test_adapter_executor = test_adapter_executor

    def parse_accepted_source(
        self,
        *,
        caller: CallerContext,
        receipt: IntakeReceipt,
        scope_id: str,
        attempt_number: int = 1,
    ) -> ParseResult:
        if self._test_adapter_executor is not None:
            return self._parse_accepted_source(
                caller=caller,
                receipt=receipt,
                scope_id=scope_id,
                attempt_number=attempt_number,
            )
        with parser_capacity_slot():
            return self._parse_accepted_source(
                caller=caller,
                receipt=receipt,
                scope_id=scope_id,
                attempt_number=attempt_number,
            )

    def _parse_accepted_source(
        self,
        *,
        caller: CallerContext,
        receipt: IntakeReceipt,
        scope_id: str,
        attempt_number: int = 1,
        evaluation_runtime: str | None = None,
        evaluation_language: str | None = None,
    ) -> ParseResult:
        """Parse one M5 receipt; the first attempt consumes its reserved run ID."""
        if attempt_number < 1:
            raise ValueError("attempt_number must be positive")
        if receipt.scope_id != scope_id or receipt.status not in _ALLOWED_RECEIPT_STATES:
            raise ValueError("receipt scope or processing status is not eligible for parsing")

        started = datetime.now(UTC)
        start_clock = time.perf_counter()
        if evaluation_runtime is not None:
            run_id = stable_application_id("parser-evaluation-run", receipt.source_id, uuid4().hex)
        elif attempt_number == 1:
            run_id = receipt.processing_run_id
        else:
            run_id = stable_application_id(
                "processing-run-attempt", receipt.processing_run_id, str(attempt_number)
            )
        source_read = self.source_intake.read_source(
            caller=caller,
            source_id=receipt.source_id,
            scope_id=scope_id,
        )
        item = source_read.item
        if item.source_id != receipt.source_id or item.scope_id != receipt.scope_id:
            source_read.stream.close()
            raise ParserSourceIntegrityError("source does not match its intake receipt")
        digest = item.content_digest
        if digest is None or digest.algorithm != "sha256":
            source_read.stream.close()
            raise ParserSourceIntegrityError("source is missing a supported immutable digest")

        try:
            input_limit = self.limits.max_input_bytes
            if evaluation_runtime == PPOCR_RUNTIME_ID:
                input_limit = min(input_limit, PPOCR_MAX_BYTES)
            elif evaluation_runtime == SILERO_RUNTIME_ID:
                input_limit = min(input_limit, SILERO_MAX_BYTES)
            elif evaluation_runtime == WHISPER_RUNTIME_ID:
                input_limit = min(input_limit, WHISPER_MAX_BYTES)
            data = _read_bounded(source_read.stream, input_limit)
        except ParserInputTooLargeError as exc:
            detection = Detection(
                family=InputFamily.UNKNOWN,
                subtype="input_over_limit",
                confidence=0.0,
                evidence=("m6_input_byte_limit",),
                warnings=(str(exc),),
                supported=False,
            )
            return self._finish(
                source_id=item.source_id,
                scope_id=item.scope_id,
                digest=digest,
                run_id=run_id,
                started=started,
                start_clock=start_clock,
                status=ProcessingState.FAILED,
                detection=detection,
                warnings=detection.warnings,
            )
        finally:
            source_read.stream.close()

        actual_digest = hashlib.sha256(data).hexdigest()
        if actual_digest != digest.value:
            raise ParserSourceIntegrityError("source bytes do not match their recorded digest")

        language_warning = None
        if evaluation_runtime == PPOCR_RUNTIME_ID and evaluation_language != "en":
            language_warning = "ocr_trusted_english_label_required"
        elif (evaluation_runtime == WHISPER_RUNTIME_ID
              and evaluation_language not in WHISPER_LANGUAGES):
            language_warning = "asr_trusted_en_or_bn_label_required"
        if language_warning:
            detection = Detection(
                family=InputFamily.UNKNOWN,
                subtype="ocr_language_out_of_scope" if evaluation_runtime == PPOCR_RUNTIME_ID
                else "asr_language_out_of_scope",
                confidence=0.0,
                warnings=(language_warning,),
                supported=False,
            )
            return self._finish(
                source_id=item.source_id, scope_id=scope_id, digest=digest, run_id=run_id,
                started=started, start_clock=start_clock, status=ProcessingState.UNSUPPORTED,
                detection=detection, warnings=detection.warnings,
            )

        adapter_name = "isolated-parser-worker"
        adapter_version = ROUTER_VERSION
        try:
            if self._test_adapter_executor is None:
                include_pyav = self.registry.requires_pyav_media and evaluation_runtime is None
                evaluation_options = (
                    {"runtime_id": evaluation_runtime} if evaluation_runtime is not None else {}
                )
                if evaluation_runtime == WHISPER_RUNTIME_ID:
                    evaluation_options["evaluation_language"] = evaluation_language
                detection, output, adapter_name, adapter_version = parse_source_isolated(
                    data,
                    declared_media_type=item.declared_media_type,
                    source_metadata=item.source_metadata,
                    limits=self.limits,
                    include_pyav_media=include_pyav,
                    capacity_reserved=True,
                    **evaluation_options,
                )
                if not detection.supported:
                    return self._finish(
                        source_id=item.source_id,
                        scope_id=item.scope_id,
                        digest=digest,
                        run_id=run_id,
                        started=started,
                        start_clock=start_clock,
                        status=ProcessingState.UNSUPPORTED,
                        detection=detection,
                        warnings=detection.warnings,
                    )
                registered = self.registry.resolve(detection.family, detection.subtype)
                if (
                    adapter_name == "unsupported-content-router"
                    or (evaluation_runtime is None and registered is None)
                ):
                    warning = "no_validated_adapter_for_detected_family"
                    detection = detection.model_copy(
                        update={"warnings": (*detection.warnings, warning)}
                    )
                    return self._finish(
                        source_id=item.source_id,
                        scope_id=item.scope_id,
                        digest=digest,
                        run_id=run_id,
                        started=started,
                        start_clock=start_clock,
                        status=ProcessingState.UNSUPPORTED,
                        detection=detection,
                        warnings=detection.warnings,
                    )
                if evaluation_runtime is None and (
                    registered.name != adapter_name or registered.version != adapter_version
                ):
                    raise ValueError("worker route does not match the configured parser registry")
                context = ParseContext(
                    source_id=item.source_id,
                    scope_id=item.scope_id,
                    digest=digest,
                    run_id=run_id,
                    parser_version=adapter_version,
                    source=item,
                    detection=detection,
                )
                output = _bind_worker_output(output, context)
            else:
                detection = detect_input(
                    data,
                    declared_media_type=item.declared_media_type,
                    source_metadata=item.source_metadata,
                )
                adapter = self.registry.resolve(detection.family, detection.subtype)
                if adapter is None:
                    warning = "no_validated_adapter_for_detected_family"
                    detection = detection.model_copy(
                        update={"warnings": (*detection.warnings, warning)}
                    )
                    return self._finish(
                        source_id=item.source_id,
                        scope_id=item.scope_id,
                        digest=digest,
                        run_id=run_id,
                        started=started,
                        start_clock=start_clock,
                        status=ProcessingState.UNSUPPORTED,
                        detection=detection,
                        warnings=detection.warnings,
                    )
                context = ParseContext(
                    source_id=item.source_id,
                    scope_id=item.scope_id,
                    digest=digest,
                    run_id=run_id,
                    parser_version=adapter.version,
                    source=item,
                    detection=detection,
                )
                assert self._test_adapter_executor is not None
                output = self._test_adapter_executor(adapter, data, context)
                output = _bind_output(output, context, adapter.name, adapter.version)
                adapter_name, adapter_version = adapter.name, adapter.version
            _enforce_output_limit(output, self.limits.max_output_bytes)
            status = _validated_status(output)
            warnings = (*detection.warnings, *output.warnings)
        except ParserCapacityError:
            raise
        except Exception as exc:
            detection = Detection(
                family=InputFamily.UNKNOWN,
                subtype="worker_failed",
                confidence=0.0,
                evidence=("isolated_worker",),
                warnings=(f"parser_worker_error:{type(exc).__name__}",),
                supported=False,
            )
            status = ProcessingState.FAILED
            output = AdapterOutput(
                blocks=(),
                completeness=(),
                warnings=(f"adapter_error:{type(exc).__name__}",),
                status=status,
            )
            warnings = (*detection.warnings, *output.warnings)

        return self._finish(
            source_id=item.source_id,
            scope_id=item.scope_id,
            digest=digest,
            run_id=run_id,
            started=started,
            start_clock=start_clock,
            status=status,
            detection=detection,
            blocks=output.blocks,
            completeness=output.completeness,
            warnings=warnings,
            adapter_name=adapter_name,
            adapter_version=adapter_version,
        )

    def evaluate_docvortex_source(
        self, *, caller: CallerContext, receipt: IntakeReceipt, scope_id: str
    ) -> ParseResult:
        """Run a separate evaluation attempt against the same authorized M5 source."""
        if self._test_adapter_executor is not None:
            raise ValueError("DocVortex evaluation requires the isolated worker")
        with parser_capacity_slot():
            return self._parse_accepted_source(
                caller=caller, receipt=receipt, scope_id=scope_id,
                evaluation_runtime=DOCVORTEX_RUNTIME_ID,
            )

    def evaluate_ppocr_source(
        self, *, caller: CallerContext, receipt: IntakeReceipt, scope_id: str,
        evaluation_language: str | None,
    ) -> ParseResult:
        """Evaluate a source labeled by the internal reviewer, using a fresh run ID."""
        if self._test_adapter_executor is not None:
            raise ValueError("PP-OCR evaluation requires the isolated worker")
        with parser_capacity_slot():
            return self._parse_accepted_source(
                caller=caller, receipt=receipt, scope_id=scope_id,
                evaluation_runtime=PPOCR_RUNTIME_ID, evaluation_language=evaluation_language,
            )

    def evaluate_silero_source(
        self, *, caller: CallerContext, receipt: IntakeReceipt, scope_id: str,
    ) -> ParseResult:
        """Evaluate speech activity on an authorized source with a fresh run ID."""
        if self._test_adapter_executor is not None:
            raise ValueError("Silero evaluation requires the isolated worker")
        with parser_capacity_slot():
            return self._parse_accepted_source(
                caller=caller, receipt=receipt, scope_id=scope_id,
                evaluation_runtime=SILERO_RUNTIME_ID,
            )

    def evaluate_whisper_source(
        self, *, caller: CallerContext, receipt: IntakeReceipt, scope_id: str,
        evaluation_language: str | None,
    ) -> ParseResult:
        """Read an authorized recording for the separate Whisper evaluation."""
        if self._test_adapter_executor is not None:
            raise ValueError("Whisper evaluation requires the isolated worker")
        with parser_capacity_slot():
            return self._parse_accepted_source(
                caller=caller, receipt=receipt, scope_id=scope_id,
                evaluation_runtime=WHISPER_RUNTIME_ID, evaluation_language=evaluation_language,
            )

    def _finish(
        self,
        *,
        source_id: str,
        scope_id: str,
        digest: ContentDigest,
        run_id: str,
        started: datetime,
        start_clock: float,
        status: ProcessingState,
        detection: Detection,
        blocks: tuple[ParseBlock, ...] = (),
        completeness: tuple[CompletenessLedger, ...] = (),
        warnings: tuple[str, ...] = (),
        adapter_name: str = "unsupported-content-router",
        adapter_version: str = ROUTER_VERSION,
    ) -> ParseResult:
        elapsed_ms = max(0, round((time.perf_counter() - start_clock) * 1000))
        run = ProcessingRun(
            run_id=run_id,
            source_id=source_id,
            tool_name=adapter_name,
            tool_version=adapter_version,
            configuration_version=self.limits.config_version,
            started_at=started,
            finished_at=datetime.now(UTC),
            status=status,
            warnings=warnings,
            output_ids=tuple(block.block_id for block in blocks),
        )
        return ParseResult(
            source_id=source_id,
            scope_id=scope_id,
            source_digest=digest,
            detection=detection,
            processing_run=run,
            blocks=blocks,
            completeness=completeness,
            elapsed_ms=elapsed_ms,
        )


def _read_bounded(stream: BinaryIO, maximum: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while chunk := stream.read(min(64 * 1024, maximum + 1 - total)):
        total += len(chunk)
        if total > maximum:
            raise ParserInputTooLargeError("source exceeds the configured M6 input-byte limit")
        chunks.append(chunk)
    return b"".join(chunks)


def _bind_output(
    output: AdapterOutput,
    context: ParseContext,
    adapter_name: str,
    adapter_version: str,
) -> AdapterOutput:
    blocks: list[ParseBlock] = []
    for index, block in enumerate(output.blocks):
        if block.source_digest != context.digest or block.run_id != context.run_id:
            raise ParserSourceIntegrityError("adapter returned a block for another source or run")
        if block.selector_version.strip() == "":
            raise ParserSourceIntegrityError("adapter returned a block without selector version")
        block_id = stable_application_id(
            "parse-block",
            context.source_id,
            context.run_id,
            str(index),
            adapter_name,
            adapter_version,
        )
        blocks.append(block.model_copy(update={"block_id": block_id}))
    return output.model_copy(update={"blocks": tuple(blocks)})


def _bind_worker_output(output: AdapterOutput, context: ParseContext) -> AdapterOutput:
    """Discard worker identity claims and bind every block to trusted parent metadata."""
    blocks = tuple(
        block.model_copy(
            update={
                "block_id": stable_application_id(
                    "parse-block",
                    context.source_id,
                    context.run_id,
                    str(index),
                    "isolated-parser-worker",
                    context.parser_version,
                ),
                "source_digest": context.digest,
                "run_id": context.run_id,
            }
        )
        for index, block in enumerate(output.blocks)
    )
    return output.model_copy(update={"blocks": blocks})


def _enforce_output_limit(output: AdapterOutput, maximum: int) -> None:
    encoded = json.dumps(
        [block.model_dump(mode="json") for block in output.blocks],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    if len(encoded) > maximum:
        raise ParserInputTooLargeError("normalized parser output exceeds the configured limit")


def _validated_status(output: AdapterOutput) -> ProcessingState:
    if output.status != ProcessingState.COMPLETE:
        return output.status
    if not output.completeness or not all(item.is_complete() for item in output.completeness):
        return ProcessingState.PARTIAL
    return ProcessingState.COMPLETE
