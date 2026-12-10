"""Run one frozen Python fixture through the two pinned isolated parser profiles."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

from run_m6_json_fixture import WorkerFailure, WorkerReply, run_fixture_worker
from score_m6_python_fixture import (
    PYTHON_MEDIA_TYPE,
    Declaration,
    PreparedPythonFixture,
    PythonFixtureScore,
    PythonObservation,
    prepare_python_fixture,
    score_prepared_python_fixture,
    validate_declaration,
)
from validate_m6_reference_dataset import ValidationError

from memory_service.core.contracts import ProcessingState
from memory_service.core.parsing.code_adapters import CodeAdapter
from memory_service.core.parsing.models import (
    CompletenessLedger,
    InputFamily,
    ParseBlock,
    ParserLimits,
)
from memory_service.core.parsing.tree_sitter_adapter import (
    TREE_SITTER_NAME,
    TREE_SITTER_VERSION,
)
from memory_service.core.parsing.windows_launcher import BASELINE_RUNTIME_ID, TREE_SITTER_RUNTIME_ID

Profile = Literal["python_ast", "python_tree_sitter"]
PROFILES: tuple[Profile, ...] = ("python_ast", "python_tree_sitter")
_RUNTIMES = {"python_ast": BASELINE_RUNTIME_ID, "python_tree_sitter": TREE_SITTER_RUNTIME_ID}
_AST = {"FunctionDef": "function", "AsyncFunctionDef": "function", "ClassDef": "class"}
_TREE = {"function_definition": "function", "class_definition": "class"}
_CAP = "adapter_output_byte_limit_reached"
_CODE = "code_not_executed"
_AST_SYNTAX = "python_syntax_error"
_TREE_SYNTAX = "tree_sitter_syntax_error"


@dataclass(frozen=True)
class PythonProfileRun:
    profile: Profile
    score: PythonFixtureScore
    reply: WorkerReply | None
    failure: WorkerFailure | None


@dataclass(frozen=True)
class PythonFixtureRun:
    path: str
    revision: str
    source_sha256: str
    limits: ParserLimits
    profiles: tuple[PythonProfileRun, PythonProfileRun]


def _source_text(block: ParseBlock, fixture: PreparedPythonFixture) -> None:
    text = fixture.source.decode("utf-8")
    coords = block.locator.coordinates
    lines = (coords.get("line_start"), coords.get("line_end"))
    if (
        block.kind != "python_source_text"
        or block.text != text
        or block.value is not None
        or block.locator.kind != "source_line_range"
        or coords.keys() != {"line_start", "line_end"}
        or any(type(line) is not int for line in lines)
        or lines != (1, max(1, len(text.splitlines())))
    ):
        raise ValidationError("AST source block does not preserve the original file")


def _check_span_text(
    block: ParseBlock, fixture: PreparedPythonFixture, start: int, end: int
) -> None:
    if (
        start >= end
        or block.text is None
        or block.text.encode("utf-8") != fixture.source[start:end]
    ):
        raise ValidationError("Python block text does not match its original source span")


def _ast_statement(block: ParseBlock, fixture: PreparedPythonFixture) -> Declaration | None:
    value, coords = block.value, block.locator.coordinates
    if (
        block.kind != "python_statement"
        or block.locator.kind != "source_line_range"
        or not isinstance(value, dict)
        or value.keys() != {"syntax_node", "name"}
        or not isinstance(value["syntax_node"], str)
        or coords.keys()
        != {
            "line_start",
            "line_end",
            "column_start_utf8_bytes",
            "column_end_utf8_bytes_exclusive",
        }
    ):
        raise ValidationError("Invalid AST statement or source locator")
    start = fixture.offset(coords["line_start"], coords["column_start_utf8_bytes"])
    end = fixture.offset(coords["line_end"], coords["column_end_utf8_bytes_exclusive"])
    _check_span_text(block, fixture, start, end)
    kind = _AST.get(value["syntax_node"])
    if kind is not None and fixture.expected is not None:
        return validate_declaration(fixture, kind, start, end)
    return None


def _ast_observation(reply: WorkerReply, fixture: PreparedPythonFixture) -> PythonObservation:
    output = reply.output
    count = len(output.blocks)
    if output.status == ProcessingState.PARTIAL and output.warnings == (_CAP,):
        expected = CompletenessLedger(
            unit_name="adapter_output_blocks",
            expected=None,
            attempted=count + 1,
            completed=count,
            skipped=1,
            failed=0,
            reasons=(_CAP,),
            verifiable=False,
        )
        if output.completeness != (expected,):
            raise ValidationError("AST output cap has inconsistent completeness evidence")
        status = "capped"
    elif output.status == ProcessingState.PARTIAL and output.warnings == (_AST_SYNTAX, _CODE):
        if count != 1 or len(output.completeness) != 1:
            raise ValidationError("AST syntax diagnostic must retain the source")
        (ledger,) = output.completeness
        reasons = ledger.reasons
        if (
            len(reasons) != 1
            or re.fullmatch(r"syntax_error_line:[0-9]+", reasons[0]) is None
            or int(reasons[0].split(":")[1]) > len(fixture.line_starts)
            or ledger
            != CompletenessLedger(
                unit_name="python_top_level_statements",
                expected=1,
                attempted=1,
                completed=0,
                skipped=0,
                failed=1,
                reasons=reasons,
                verifiable=True,
            )
        ):
            raise ValidationError("AST syntax diagnostic has inconsistent completeness evidence")
        status = "syntax_error"
    else:
        expected = CompletenessLedger(
            unit_name="python_top_level_statements",
            expected=max(0, count - 1),
            attempted=max(0, count - 1),
            completed=max(0, count - 1),
            skipped=0,
            failed=0,
            verifiable=True,
        )
        if (
            output.status != ProcessingState.COMPLETE
            or count == 0
            or output.warnings != (_CODE,)
            or output.completeness != (expected,)
        ):
            raise ValidationError("AST completion has inconsistent source or statement evidence")
        status = "complete"
    if output.blocks:
        _source_text(output.blocks[0], fixture)
    declarations = tuple(
        declaration
        for block in output.blocks[1:]
        if (declaration := _ast_statement(block, fixture)) is not None
    )
    return PythonObservation(status, declarations)


def _tree_span(block: ParseBlock, fixture: PreparedPythonFixture) -> tuple[int, int]:
    coords = block.locator.coordinates
    start, end = coords.get("start_byte"), coords.get("end_byte_exclusive")
    if (
        block.locator.kind != "source_byte_range"
        or type(start) is not int
        or type(end) is not int
        or not 0 <= start <= end <= len(fixture.source)
    ):
        raise ValidationError("Tree-sitter byte range is outside the original source")
    start_line, column = fixture.position(start)
    end_line = fixture.position(max(start, end - 1))[0]
    location = (
        coords.get("line_start"),
        coords.get("line_end"),
        coords.get("column_start_utf8_bytes"),
    )
    if any(type(item) is not int for item in location) or location != (
        start_line,
        end_line,
        column,
    ):
        raise ValidationError("Tree-sitter line coordinates disagree with original bytes")
    return start, end


def _tree_declarations(
    blocks: tuple[ParseBlock, ...],
    fixture: PreparedPythonFixture,
    *,
    diagnostic: bool,
) -> tuple[tuple[Declaration, ...], int]:
    declarations = []
    issues = 0
    for block in blocks:
        start, end = _tree_span(block, fixture)
        value = block.value
        if not isinstance(value, dict):
            raise ValidationError("Tree-sitter output lacks a typed node or issue")
        if block.kind == "python_syntax_issue":
            if (
                value.keys() != {"issue", "node_type"}
                or block.text is not None
                or not isinstance(value["node_type"], str)
                or value["issue"] not in ("missing", "error")
                or (value["issue"] == "missing" and start != end)
            ):
                raise ValidationError("Tree-sitter output has invalid syntax issue evidence")
            issues += 1
            continue
        if block.kind != "python_syntax_node" or not isinstance(value.get("syntax_node"), str):
            raise ValidationError("Unexpected Tree-sitter output kind")
        _check_span_text(block, fixture, start, end)
        kind = _TREE.get(value["syntax_node"])
        if kind is not None:
            marker = value.get("module_declaration")
            if type(marker) is not bool:
                raise ValidationError("Tree-sitter declaration lacks a valid ancestry marker")
            if not diagnostic and fixture.expected is not None:
                if marker != ((start, kind) in fixture.header_starts):
                    raise ValidationError("Tree-sitter ancestry marker contradicts lexical scope")
                if marker:
                    declarations.append(validate_declaration(fixture, kind, start, end))
        elif value.keys() != {"syntax_node"}:
            raise ValidationError("Unexpected ancestry field on a non-declaration")
    return tuple(declarations), issues


def _tree_observation(reply: WorkerReply, fixture: PreparedPythonFixture) -> PythonObservation:
    output = reply.output
    count = len(output.blocks)
    if not output.warnings or output.warnings[0] != _CODE or len(output.completeness) != 1:
        raise ValidationError("Tree-sitter output lacks status evidence")
    reasons = output.warnings[1:]
    if reasons not in ((), (_CAP,), (_TREE_SYNTAX,), (_TREE_SYNTAX, _CAP)):
        raise ValidationError("Unknown Tree-sitter warning combination")
    (ledger,) = output.completeness
    capped, syntax = _CAP in reasons, _TREE_SYNTAX in reasons
    declarations, issues = _tree_declarations(output.blocks, fixture, diagnostic=syntax)
    if (
        output.status != (ProcessingState.PARTIAL if reasons else ProcessingState.COMPLETE)
        or (issues and not syntax)
        or (syntax and not capped and not issues)
        or ledger.unit_name != "tree_sitter_python_source_regions"
        or ledger.reasons != reasons
        or ledger.expected != (None if capped else count)
        or ledger.verifiable == capped
        or ledger.attempted != count + int(capped)
        or ledger.completed != count - issues
        or ledger.failed not in (issues, issues + int(capped and syntax))
        or ledger.completed + ledger.failed + ledger.skipped != ledger.attempted
    ):
        raise ValidationError("Tree-sitter status or ledger disagrees with its returned blocks")
    if syntax:
        return PythonObservation("syntax_error_capped" if capped else "syntax_error", declarations)
    return PythonObservation("capped" if capped else "complete", declarations)


def _observe(
    reply: WorkerReply, fixture: PreparedPythonFixture, profile: Profile
) -> PythonObservation:
    detection, output, name, version = reply
    identity = (
        (CodeAdapter.name, CodeAdapter.version)
        if profile == "python_ast"
        else (TREE_SITTER_NAME, TREE_SITTER_VERSION)
    )
    if not detection.supported or (detection.family, detection.subtype) != (InputFamily.CODE, "py"):
        raise ValidationError("Python fixture needs an admitted Python route")
    if (name, version) != identity or any(
        block.source_digest.algorithm != "sha256"
        or block.source_digest.value != fixture.source_sha256
        for block in output.blocks
    ):
        raise ValidationError("Python fixture reply has a mismatched parser identity or source")
    observation = (
        _ast_observation(reply, fixture)
        if profile == "python_ast"
        else _tree_observation(reply, fixture)
    )
    return observation


def _run_profile(
    fixture: PreparedPythonFixture, profile: Profile, limits: ParserLimits
) -> PythonProfileRun:
    reply, failure = run_fixture_worker(
        fixture.source,
        filename="fixture.py",
        media_type=PYTHON_MEDIA_TYPE,
        limits=limits,
        runtime_id=_RUNTIMES[profile],
    )
    if failure is None:
        assert reply is not None
        try:
            observation = _observe(reply, fixture, profile)
            score = score_prepared_python_fixture(fixture, observation)
        except ValidationError as error:
            failure = WorkerFailure("invalid_reply", str(error))
        else:
            return PythonProfileRun(profile, score, reply, None)
    observation = PythonObservation("timeout" if failure.category == "timeout" else "failed")
    return PythonProfileRun(
        profile, score_prepared_python_fixture(fixture, observation), reply, failure
    )


def run_python_fixture(
    source_bytes: bytes,
    source: dict[str, Any],
    reference: dict[str, Any],
    *,
    limits: ParserLimits | None = None,
) -> PythonFixtureRun:
    fixture = prepare_python_fixture(source_bytes, source, reference)
    limits = limits if limits is not None else ParserLimits()
    baseline, candidate = PROFILES
    return PythonFixtureRun(
        fixture.path,
        fixture.revision,
        fixture.source_sha256,
        limits,
        (_run_profile(fixture, baseline, limits), _run_profile(fixture, candidate, limits)),
    )
