"""Authorized, source-preserving parser routing for M6."""

from memory_service.core.parsing.detection import detect_input
from memory_service.core.parsing.models import (
    AdapterOutput,
    CompletenessLedger,
    InputFamily,
    ParseBlock,
    ParseContext,
    ParseResult,
    ParserLimits,
)
from memory_service.core.parsing.registry import AdapterRegistry, build_default_registry
from memory_service.core.parsing.service import ParserService

__all__ = [
    "AdapterOutput",
    "AdapterRegistry",
    "CompletenessLedger",
    "InputFamily",
    "ParseBlock",
    "ParseContext",
    "ParseResult",
    "ParserLimits",
    "ParserService",
    "build_default_registry",
    "detect_input",
]
