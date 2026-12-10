"""Non-executing source-code parsers with line-based source provenance."""

from __future__ import annotations

import ast

from memory_service.core.contracts import Locator, ProcessingState
from memory_service.core.parsing.deterministic import _block
from memory_service.core.parsing.models import (
    AdapterOutput,
    CompletenessLedger,
    InputFamily,
    ParseContext,
    ParserLimits,
)

_CODE_SUBTYPES = frozenset({"py", "js", "ts", "java", "c", "cpp", "h", "go", "rs", "sql", "log"})


class CodeAdapter:
    name = "non-executing-code-parser"
    version = "1.0.0"
    requires_isolation = True
    supported_routes = frozenset((InputFamily.CODE, subtype) for subtype in _CODE_SUBTYPES)

    def __init__(self, limits: ParserLimits | None = None):
        self.limits = limits or ParserLimits()

    def parse(self, data: bytes, context: ParseContext) -> AdapterOutput:
        text = data.decode("utf-8-sig", errors="strict")
        if len(text) > self.limits.max_text_characters:
            raise ValueError("code source exceeds the configured character limit")
        if context.detection.subtype != "py":
            return self._source_text(text, context)
        return self._python(text, context)

    def _source_text(self, text: str, context: ParseContext) -> AdapterOutput:
        line_count = len(text.splitlines())
        block = _block(
            context,
            index=0,
            kind="source_code_text",
            text=text,
            locator=Locator(
                kind="source_line_range",
                coordinates={"line_start": 1, "line_end": max(1, line_count)},
                original_label="complete source text; no language-specific syntax parse performed",
            ),
            warnings=("code_not_executed", "syntax_not_interpreted"),
        )
        return AdapterOutput(
            blocks=(block,),
            completeness=(
                CompletenessLedger(
                    unit_name="source_file",
                    expected=1,
                    attempted=1,
                    completed=1,
                    skipped=0,
                    failed=0,
                    reasons=("language_specific_syntax_not_parsed",),
                    verifiable=True,
                ),
            ),
            warnings=("code_not_executed", "syntax_not_interpreted"),
            status=ProcessingState.PARTIAL,
        )

    def _python(self, text: str, context: ParseContext) -> AdapterOutput:
        try:
            module = ast.parse(text, type_comments=True)
        except SyntaxError as exc:
            block = _block(
                context,
                index=0,
                kind="python_source_text",
                text=text,
                locator=Locator(
                    kind="source_line_range",
                    coordinates={"line_start": 1, "line_end": max(1, len(text.splitlines()))},
                    original_label="complete Python source retained after syntax error",
                ),
                warnings=("python_syntax_error", "code_not_executed"),
            )
            return AdapterOutput(
                blocks=(block,),
                completeness=(
                    CompletenessLedger(
                        unit_name="python_top_level_statements",
                        expected=1,
                        attempted=1,
                        completed=0,
                        skipped=0,
                        failed=1,
                        reasons=(f"syntax_error_line:{exc.lineno or 0}",),
                        verifiable=True,
                    ),
                ),
                warnings=("python_syntax_error", "code_not_executed"),
                status=ProcessingState.PARTIAL,
            )

        blocks = [
            _block(
                context,
                index=0,
                kind="python_source_text",
                text=text,
                locator=Locator(
                    kind="source_line_range",
                    coordinates={"line_start": 1, "line_end": max(1, len(text.splitlines()))},
                    original_label="complete Python source; retained without execution",
                ),
                warnings=("code_not_executed",),
            )
        ]
        for index, node in enumerate(module.body, start=1):
            segment = ast.get_source_segment(text, node) or ""
            node_name = getattr(node, "name", None)
            blocks.append(
                _block(
                    context,
                    index=index,
                    kind="python_statement",
                    text=segment,
                    value={"syntax_node": type(node).__name__, "name": node_name},
                    locator=Locator(
                        kind="source_line_range",
                        coordinates={
                            "line_start": node.lineno,
                            "line_end": getattr(node, "end_lineno", node.lineno),
                            "column_start_utf8_bytes": node.col_offset,
                            "column_end_utf8_bytes_exclusive": node.end_col_offset,
                        },
                        original_label="Python AST source span; columns are UTF-8 byte offsets",
                    ),
                    warnings=("code_not_executed",),
                )
            )
        expected = len(module.body)
        return AdapterOutput(
            blocks=tuple(blocks),
            completeness=(
                CompletenessLedger(
                    unit_name="python_top_level_statements",
                    expected=expected,
                    attempted=expected,
                    completed=expected,
                    skipped=0,
                    failed=0,
                    verifiable=True,
                ),
            ),
            warnings=("code_not_executed",),
            status=ProcessingState.COMPLETE,
        )
