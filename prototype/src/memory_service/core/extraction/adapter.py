"""Provider-independent extraction transport and the deterministic offline implementation."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

from memory_service.core.record_schemas import CURRENT_RECORD_SCHEMA_VERSION


class FinishStatus(StrEnum):
    COMPLETE = "complete"
    REFUSAL = "refusal"
    INCOMPLETE = "incomplete"
    TOOL_ONLY = "tool_only"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    ERROR = "error"


@dataclass(frozen=True)
class ExtractionLimits:
    response_bytes: int = 256 * 1024
    json_depth: int = 32
    candidate_count: int = 64
    input_bytes: int = 1024 * 1024

    def __post_init__(self) -> None:
        if min(self.response_bytes, self.json_depth, self.candidate_count, self.input_bytes) < 1:
            raise ValueError("extraction limits must be positive")


@dataclass(frozen=True)
class ExtractionVersions:
    relation_registry: str
    event_registry: str
    schema: str = CURRENT_RECORD_SCHEMA_VERSION
    prompt: str = "m7-extraction-prompt.v1"


@dataclass(frozen=True)
class ExtractionUnit:
    unit_id: str
    text: str = field(repr=False)


@dataclass(frozen=True)
class ExtractionRequest:
    extraction_id: str
    units: tuple[ExtractionUnit, ...] = field(repr=False)
    versions: ExtractionVersions
    limits: ExtractionLimits


@dataclass(frozen=True)
class AdapterReply:
    finish: FinishStatus
    body: bytes | None = field(default=None, repr=False)
    input_tokens: int | None = None
    output_tokens: int | None = None
    elapsed_ms: int | None = None
    transport_retries: int = 0
    schema_transformation_supported: bool = True


class ExtractionAdapter(Protocol):
    name: str
    version: str
    model: str

    def extract(self, request: ExtractionRequest) -> AdapterReply: ...


@dataclass(frozen=True)
class ScriptedExtractionAdapter:
    """Replay one supplied response without performing I/O or using a model."""

    reply: AdapterReply
    name = "offline-scripted"
    version = "1.0.0"
    model = "fixture"

    def extract(self, request: ExtractionRequest) -> AdapterReply:
        return self.reply
