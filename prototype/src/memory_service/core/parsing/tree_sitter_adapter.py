"""Python structure and exact source spans for the Tree-sitter evaluation route."""

from __future__ import annotations

from importlib import import_module
from importlib.metadata import distribution
from importlib.util import find_spec
from pathlib import Path

from memory_service.core.contracts import Locator, ProcessingState
from memory_service.core.parsing.deterministic import _block
from memory_service.core.parsing.models import (
    AdapterOutput,
    CompletenessLedger,
    InputFamily,
    ParseContext,
    ParserLimits,
)
from memory_service.core.parsing.output_budget import ParserOutputBudgetExceeded

_PACKAGES = (
    ("tree-sitter", "0.27.0", "tree_sitter"),
    ("tree-sitter-python", "0.25.0", "tree_sitter_python"),
)
_NESTED_STRUCTURE = {
    "class_definition", "function_definition", "decorated_definition", "decorator", "comment"
}
PYTHON_DECLARATION_NODES = frozenset({"class_definition", "function_definition"})
TREE_SITTER_NAME = "tree-sitter-python-evaluation"
TREE_SITTER_VERSION = "0.27.0+python.0.25.0"


class TreeSitterRuntimeError(RuntimeError):
    """The pinned binding or grammar could not be loaded in its approved environment."""


def _load_parser(package_root: Path):
    try:
        for name, expected, module in _PACKAGES:
            installed = distribution(name)
            spec = find_spec(module)
            if (
                installed.version != expected
                or Path(installed.locate_file("")).resolve() != package_root
                or spec is None
                or spec.origin is None
                or not Path(spec.origin).resolve().is_relative_to(package_root)
            ):
                raise TreeSitterRuntimeError("Tree-sitter package differs from the pinned runtime")
        binding = import_module("tree_sitter")
        grammar = import_module("tree_sitter_python")
        return binding.Parser(binding.Language(grammar.language()))
    except TreeSitterRuntimeError:
        raise
    except (AttributeError, ImportError, OSError, RuntimeError, TypeError, ValueError) as exc:
        raise TreeSitterRuntimeError("Tree-sitter binding or grammar could not be loaded") from exc


class TreeSitterPythonAdapter:
    name = TREE_SITTER_NAME
    version = TREE_SITTER_VERSION
    requires_isolation = True
    supported_routes = frozenset({(InputFamily.CODE, "py")})

    def __init__(self, limits: ParserLimits, package_root: Path) -> None:
        self.limits = limits
        self.package_root = package_root

    def parse(self, data: bytes, context: ParseContext) -> AdapterOutput:
        try:
            text_size = len(data.decode("utf-8"))
        except UnicodeDecodeError:
            return AdapterOutput(
                status=ProcessingState.UNSUPPORTED,
                warnings=("tree_sitter_requires_utf8", "code_not_executed"),
            )
        if text_size > self.limits.max_text_characters:
            raise ValueError("code source exceeds the configured character limit")

        root = _load_parser(self.package_root).parse(data).root_node
        completed, failed, attempted = 0, 0, 0
        reasons = ("tree_sitter_syntax_error",) if root.has_error else ()
        limited = False
        try:
            for node, depth in _walk_tree(root):
                if node.is_error or node.is_missing:
                    attempted += 1
                    failed += 1
                    _block(
                        context,
                        index=attempted - 1,
                        kind="python_syntax_issue",
                        locator=_source_span(node, len(data)),
                        value={
                            "issue": "missing" if node.is_missing else "error",
                            "node_type": node.type,
                        },
                    )
                elif node.is_named and not node.has_error and (
                    depth == 1 or node.type in _NESTED_STRUCTURE
                ):
                    attempted += 1
                    value = {"syntax_node": node.type}
                    if node.type in PYTHON_DECLARATION_NODES:
                        parent = node.parent
                        if parent is not None and parent.type == "decorated_definition":
                            parent = parent.parent
                        value["module_declaration"] = parent is not None and parent.type == "module"
                    _block(
                        context,
                        index=attempted - 1,
                        kind="python_syntax_node",
                        locator=_source_span(node, len(data)),
                        text=data[node.start_byte:node.end_byte].decode("utf-8"),
                        value=value,
                    )
                    completed += 1
        except ParserOutputBudgetExceeded:
            limited = True
            reasons += ("adapter_output_byte_limit_reached",)
        return AdapterOutput(
            blocks=context.partial_output_blocks(),
            completeness=(
                CompletenessLedger(
                    unit_name="tree_sitter_python_source_regions",
                    expected=None if limited else attempted,
                    attempted=attempted,
                    completed=completed,
                    skipped=attempted - completed - failed,
                    failed=failed,
                    reasons=reasons,
                    verifiable=not limited,
                ),
            ),
            warnings=("code_not_executed", *reasons),
            status=ProcessingState.PARTIAL if reasons else ProcessingState.COMPLETE,
        )


def _walk_tree(root):
    cursor = root.walk()
    while True:
        node = cursor.node
        yield node, cursor.depth
        # Do not turn children inside an error region into ordinary source blocks.
        if not node.is_error and cursor.goto_first_child():
            continue
        while not cursor.goto_next_sibling():
            if not cursor.goto_parent():
                return


def _source_span(node, source_size: int) -> Locator:
    if not 0 <= node.start_byte <= node.end_byte <= source_size:
        raise ValueError("Tree-sitter source span is outside the input")
    start_row, start_column = node.start_point
    end_row, end_column = node.end_point
    line_end = end_row if end_row > start_row and end_column == 0 else end_row + 1
    return Locator(
        kind="source_byte_range",
        coordinates={
            "start_byte": node.start_byte,
            "end_byte_exclusive": node.end_byte,
            "line_start": start_row + 1,
            "line_end": line_end,
            "column_start_utf8_bytes": start_column,
        },
        original_label="Tree-sitter source span with zero-based byte offsets and one-based lines",
    )
