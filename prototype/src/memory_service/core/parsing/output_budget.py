"""Incremental accounting for parser blocks before AdapterOutput construction."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from enum import Enum
from typing import Any

from pydantic import BaseModel


class ParserOutputBudgetExceeded(ValueError):
    """The next block would exceed the adapter's reserved output budget."""


class OutputBudget:
    """Track bounded serialized block size and retain only accepted blocks."""

    def __init__(self, maximum_bytes: int = 16 * 1024 * 1024) -> None:
        if maximum_bytes < 1:
            raise ValueError("output budget must be positive")
        self.maximum_bytes = maximum_bytes
        self._used_bytes = 0
        self._blocks: list[Any] = []

    def reserve_block(self, payload: Mapping[str, Any]) -> None:
        # Leave space for response metadata, trusted IDs (which replace short
        # adapter IDs), delimiters, and completeness/warning fields.
        envelope_reserve = min(64 * 1024, self.maximum_bytes // 4)
        block_reserve = min(128, max(0, self.maximum_bytes - envelope_reserve))
        available = max(0, self.maximum_bytes - envelope_reserve - block_reserve - self._used_bytes)
        size = _json_size(payload, available)
        self._used_bytes += size + block_reserve

    def retain(self, block: Any) -> None:
        self._blocks.append(block)

    @property
    def blocks(self) -> tuple[Any, ...]:
        return tuple(self._blocks)


def _json_size(value: Any, limit: int, *, active: set[int] | None = None, depth: int = 0) -> int:
    """Count compact UTF-8 JSON bytes without building an encoded copy."""
    if limit < 0 or depth > 256:
        raise ParserOutputBudgetExceeded("parser output block exceeds its byte budget")
    if value is None:
        size = 4
    elif value is True:
        size = 4
    elif value is False:
        size = 5
    elif isinstance(value, str):
        size = _json_string_size(value, limit)
    elif isinstance(value, Enum):
        size = _json_size(value.value, limit, active=active, depth=depth + 1)
    elif isinstance(value, BaseModel):
        fields = ((name, getattr(value, name)) for name in type(value).model_fields)
        size = _mapping_size(fields, limit, active=active, depth=depth)
    elif isinstance(value, Mapping):
        size = _mapping_size(value.items(), limit, active=active, depth=depth)
    elif isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        marker = id(value)
        active = active if active is not None else set()
        if marker in active:
            raise ParserOutputBudgetExceeded("cyclic parser output is not supported")
        active.add(marker)
        size = 2
        for index, child in enumerate(value):
            if index:
                size += 1
            size += _json_size(child, limit - size, active=active, depth=depth + 1)
        active.remove(marker)
    elif isinstance(value, int | float):
        try:
            size = len(json.dumps(value, allow_nan=False, separators=(",", ":")).encode("ascii"))
        except (ValueError, OverflowError) as exc:
            raise ParserOutputBudgetExceeded("non-finite parser output number") from exc
    else:
        raise TypeError(f"unsupported parser output value: {type(value).__name__}")
    if size > limit:
        raise ParserOutputBudgetExceeded("parser output block exceeds its byte budget")
    return size


def _mapping_size(entries, limit: int, *, active: set[int] | None = None, depth: int = 0) -> int:
    size = 2
    for index, (key, child) in enumerate(entries):
        if not isinstance(key, str):
            raise TypeError("parser output object keys must be strings")
        if index:
            size += 1
        size += _json_string_size(key, limit - size)
        size += 1
        size += _json_size(child, limit - size, active=active, depth=depth + 1)
    return size


def _json_string_size(value: str, limit: int) -> int:
    size = 2
    for character in value:
        codepoint = ord(character)
        if character in {'"', "\\"}:
            size += 2
        elif codepoint < 0x20:
            size += 6
        else:
            try:
                size += len(character.encode("utf-8"))
            except UnicodeEncodeError as exc:
                raise ParserOutputBudgetExceeded("invalid Unicode in parser output") from exc
        if size > limit:
            raise ParserOutputBudgetExceeded("parser output block exceeds its byte budget")
    return size
