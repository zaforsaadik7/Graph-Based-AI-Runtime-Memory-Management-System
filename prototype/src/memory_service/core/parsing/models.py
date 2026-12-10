"""Provider-neutral M6 parser contracts and bounded runtime settings."""

from __future__ import annotations

from enum import StrEnum
from typing import Protocol

from pydantic import Field, PrivateAttr, StrictInt, StrictStr

from memory_service.core.contracts import (
    ContentDigest,
    ContractModel,
    Locator,
    ProcessingRun,
    ProcessingState,
    SourceItem,
)
from memory_service.core.parsing.output_budget import OutputBudget


class InputFamily(StrEnum):
    CONVERSATION = "conversation"
    STRUCTURED = "structured"
    TABLE = "table"
    DOCUMENT = "document"
    PDF = "pdf"
    IMAGE = "image"
    AUDIO = "audio"
    VIDEO = "video"
    CODE = "code"
    ARCHIVE = "archive"
    WEB_EMAIL = "web_email"
    UNKNOWN = "unknown"


class Detection(ContractModel):
    family: InputFamily
    subtype: StrictStr
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: tuple[StrictStr, ...] = ()
    warnings: tuple[StrictStr, ...] = ()
    supported: bool


class ParseContext(ContractModel):
    source_id: StrictStr
    scope_id: StrictStr
    digest: ContentDigest
    run_id: StrictStr
    parser_version: StrictStr
    source: SourceItem
    detection: Detection
    _output_budget: OutputBudget = PrivateAttr(default_factory=OutputBudget)

    def configure_output_budget(self, maximum_bytes: int) -> None:
        self._output_budget = OutputBudget(maximum_bytes)

    def reserve_output_block(self, payload: dict[str, object]) -> None:
        self._output_budget.reserve_block(payload)

    def retain_output_block(self, block: ParseBlock) -> None:
        self._output_budget.retain(block)

    def partial_output_blocks(self) -> tuple[ParseBlock, ...]:
        return self._output_budget.blocks


class ParseBlock(ContractModel):
    block_id: StrictStr
    kind: StrictStr
    text: StrictStr | None = None
    value: object | None = None
    locator: Locator
    source_digest: ContentDigest
    run_id: StrictStr
    selector_version: StrictStr
    warnings: tuple[StrictStr, ...] = ()


class CompletenessLedger(ContractModel):
    unit_name: StrictStr
    expected: StrictInt | None = Field(default=None, ge=0)
    attempted: StrictInt = Field(ge=0)
    completed: StrictInt = Field(ge=0)
    skipped: StrictInt = Field(ge=0)
    failed: StrictInt = Field(ge=0)
    reasons: tuple[StrictStr, ...] = ()
    verifiable: bool

    def is_complete(self) -> bool:
        return (
            self.verifiable
            and self.expected is not None
            and self.expected == self.attempted == self.completed
            and self.skipped == 0
            and self.failed == 0
        )


class ParseResult(ContractModel):
    source_id: StrictStr
    scope_id: StrictStr
    source_digest: ContentDigest
    detection: Detection
    processing_run: ProcessingRun
    blocks: tuple[ParseBlock, ...] = ()
    completeness: tuple[CompletenessLedger, ...] = ()
    elapsed_ms: StrictInt = Field(ge=0)
    result_schema_version: StrictStr = "m6.parse-result.v1"

    def is_complete(self) -> bool:
        return (
            self.processing_run.status == ProcessingState.COMPLETE
            and bool(self.completeness)
            and all(ledger.is_complete() for ledger in self.completeness)
        )


class AdapterOutput(ContractModel):
    blocks: tuple[ParseBlock, ...] = ()
    completeness: tuple[CompletenessLedger, ...] = ()
    warnings: tuple[StrictStr, ...] = ()
    status: ProcessingState


class ParserLimits(ContractModel):
    """Conservative M6 defaults for the current 16-GiB, CPU-only Windows host."""

    max_input_bytes: StrictInt = Field(default=100 * 1024 * 1024, ge=1)
    max_output_bytes: StrictInt = Field(default=16 * 1024 * 1024, ge=1)
    max_parser_seconds: StrictInt = Field(default=30, ge=1)
    max_worker_memory_bytes: StrictInt = Field(default=2 * 1024 * 1024 * 1024, ge=256 * 1024 * 1024)
    max_expanded_bytes: StrictInt = Field(default=256 * 1024 * 1024, ge=1)
    max_archive_members: StrictInt = Field(default=256, ge=1)
    max_compression_ratio: StrictInt = Field(default=200, ge=1)
    max_archive_depth: StrictInt = Field(default=2, ge=0)
    max_pages: StrictInt = Field(default=500, ge=1)
    max_workbook_cells: StrictInt = Field(default=500_000, ge=1)
    max_image_pixels: StrictInt = Field(default=80_000_000, ge=1)
    max_frames: StrictInt = Field(default=500, ge=1)
    max_media_seconds: StrictInt = Field(default=180, ge=1)
    media_sample_interval_seconds: StrictInt = Field(default=2, ge=1)
    audio_rms_window_ms: StrictInt = Field(default=500, ge=100)
    max_text_characters: StrictInt = Field(default=8 * 1024 * 1024, ge=1)
    max_yaml_aliases: StrictInt = Field(default=32, ge=0)
    config_version: StrictStr = "m6-limits.v1.cpu-16gb"


class ParserAdapter(Protocol):
    name: str
    version: str
    supported_routes: frozenset[tuple[InputFamily, str]]

    def parse(self, data: bytes, context: ParseContext) -> AdapterOutput: ...
