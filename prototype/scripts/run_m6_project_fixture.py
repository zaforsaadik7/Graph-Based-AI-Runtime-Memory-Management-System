"""Score supplied project-file snapshots through authorized M5/M6 replay."""

from __future__ import annotations

import ast
import re
from collections import Counter
from dataclasses import dataclass, field
from hashlib import sha256
from io import BytesIO
from typing import Literal

from run_m6_fallback_fixture import (
    DispatchInput,
    FixtureDispatch,
    _check_blocks,
    observe_fixture_parse,
)
from validate_m6_reference_dataset import ValidationError

from memory_service.core.contracts import (
    CallerContext,
    ContentDigest,
    IntakeReceipt,
    Locator,
    ProcessingState,
    Provenance,
    SourceItem,
)
from memory_service.core.neo4j_storage import canonical_json, stable_application_id
from memory_service.core.parsing.detection import detect_input
from memory_service.core.parsing.models import (
    AdapterOutput,
    CompletenessLedger,
    Detection,
    InputFamily,
    ParseBlock,
    ParserLimits,
)
from memory_service.core.parsing.output_budget import OutputBudget, ParserOutputBudgetExceeded
from memory_service.core.parsing.service import ParserService
from memory_service.core.parsing.worker import _PROTOCOL, _encode_json_bounded, _OutputLimitExceeded
from memory_service.core.source_intake import (
    IntakeDeniedError,
    IntakeIntegrityError,
    _request_fingerprint,
)
from memory_service.core.source_store import SourceIntegrityError

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_HASH = re.compile(r"[0-9a-f]{64}")
_FILE_LIMIT = 64 * 1024
_CODE = ("non-executing-code-parser", "1.0.0")
_ROUTER = ("unsupported-content-router", "0.1.0")
_WORKER = ("isolated-parser-worker", "0.1.0")
_NO_EXECUTION = ("code_not_executed",)
_INPUT_WARNING = "source exceeds the configured M6 input-byte limit"
_CAP_WARNING = "adapter_output_byte_limit_reached"
_WIRE_ERROR = "normalized_output_exceeded_limit"
_WORKER_WARNINGS = ("parser_worker_error:ParserWorkerError", "adapter_error:ParserWorkerError")
_MEDIA = "application/octet-stream"
_PROVENANCE = Provenance(kind="synthetic_project_fixture")
Outcome = Literal[
    "python",
    "source_text",
    "unsupported",
    "input_limit",
    "output_empty",
    "output_prefix",
    "wire_limit",
    "timeout",
]
Route = tuple[InputFamily, str]
_SOURCE_ROUTES = {(InputFamily.CODE, "py"), (InputFamily.CODE, "js"), (InputFamily.CODE, "log")}
_BINARY_ROUTE = (InputFamily.UNKNOWN, "binary")


@dataclass(frozen=True)
class ProjectPath:
    project: str
    revision: str | None
    path: str

    @property
    def filename(self) -> str:
        return self.path.rsplit("/", 1)[-1]

    def validate(self) -> None:
        if (
            not isinstance(self.project, str)
            or not _ID.fullmatch(self.project)
            or (
                self.revision is not None
                and (not isinstance(self.revision, str) or not _ID.fullmatch(self.revision))
            )
            or not isinstance(self.path, str)
            or not self.path.isprintable()
            or len(self.path) > 1024
            or any(character in self.path for character in "\\:")
            or any(part in {"", ".", ".."} or part.strip() != part for part in self.path.split("/"))
            or len(self.filename) > 256
        ):
            raise ValidationError(
                "Project file requires an unambiguous relative path and revision label"
            )

    def metadata(self, replay: str) -> dict[str, object]:
        return {
            "project_fixture": replay,
            "project_id": self.project,
            "revision": self.revision,
            "project_path": self.path,
            "filename": self.filename,
        }


@dataclass(frozen=True)
class SubmittedProjectFile:
    identity: ProjectPath
    data: bytes


@dataclass(frozen=True)
class StatementReference:
    kind: str
    name: str | None
    text: str
    line_start: int
    line_end: int
    column_start: int
    column_end: int


@dataclass(frozen=True)
class ProjectFileReference:
    identity: ProjectPath
    size: int
    sha256: str
    route: Route
    outcome: Outcome
    text: str | None = None
    line_end: int | None = None
    statements: tuple[StatementReference, ...] = ()

    @property
    def key(self) -> tuple[ProjectPath, int, str]:
        return self.identity, self.size, self.sha256

    def validate(self) -> None:
        self.identity.validate()
        if (
            self.identity.revision is None
            or not _HASH.fullmatch(self.sha256)
            or type(self.size) is not int
            or not 0 < self.size <= _FILE_LIMIT
            or self.route not in _SOURCE_ROUTES | {_BINARY_ROUTE}
            or self.outcome
            not in {
                "python",
                "source_text",
                "unsupported",
                "input_limit",
                "output_empty",
                "output_prefix",
                "wire_limit",
                "timeout",
            }
            or (self.route == _BINARY_ROUTE) != (self.text is None)
            or (self.route[1] != "py" and self.statements)
        ):
            raise ValidationError(
                "Project reference lacks a frozen identity or supported fixture profile"
            )
        if self.text is None:
            if self.line_end is not None or self.outcome != "unsupported":
                raise ValidationError(
                    "Unsupported project reference cannot describe returned source text"
                )
            return
        raw = self.text.encode("utf-8")
        lines = self.text.splitlines(keepends=True)
        if (
            (len(raw), sha256(raw).hexdigest()) != (self.size, self.sha256)
            or raw.startswith(b"\xef\xbb\xbf")
            or b"\0" in raw
            or type(self.line_end) is not int
            or self.line_end != len(lines)
            or "\r" in self.text.replace("\r\n", "")
            or len(lines) != self.text.count("\n") + int(not self.text.endswith("\n"))
            or any(
                not _statement_matches_reference(statement, lines) for statement in self.statements
            )
        ):
            raise ValidationError(
                "Project text, line range, or statement span disagrees with the reference"
            )
        detection = _source_detection(self.identity, raw)
        if (detection.family, detection.subtype) != self.route:
            raise ValidationError("Project text disagrees with the frozen route")
        if self.route[1] == "py":
            _validate_python_roster(self.text, self.statements)


def _source_detection(identity: ProjectPath, data: bytes) -> Detection:
    return detect_input(
        data, declared_media_type=_MEDIA, source_metadata={"filename": identity.filename}
    )


def _validate_python_roster(text: str, labels: tuple[StatementReference, ...]) -> None:
    if len(labels) > 128:
        raise ValidationError("Python fixture statement roster exceeds its reference limit")
    try:
        nodes = ast.parse(text, type_comments=True).body
    except (SyntaxError, RecursionError) as exc:
        raise ValidationError("Project Python reference requires valid source syntax") from exc
    observed = tuple(
        (
            type(node).__name__,
            getattr(node, "name", None),
            node.lineno,
            node.end_lineno,
            node.col_offset,
            node.end_col_offset,
        )
        for node in nodes
    )
    expected = tuple(
        (
            label.kind,
            label.name,
            label.line_start,
            label.line_end,
            label.column_start,
            label.column_end,
        )
        for label in labels
    )
    if observed != expected:
        raise ValidationError(
            "Python reference must cover each top-level statement once in source order"
        )


def _statement_matches_reference(statement: StatementReference, lines: list[str]) -> bool:
    start, end = statement.line_start, statement.line_end
    left, right = statement.column_start, statement.column_end
    if (
        not all(type(value) is int for value in (start, end, left, right))
        or not 1 <= start <= end <= len(lines)
        or min(left, right) < 0
        or left > len(lines[start - 1].encode())
        or right > len(lines[end - 1].encode())
    ):
        return False
    first, last = lines[start - 1].encode(), lines[end - 1].encode()
    selected = (
        first[left:right]
        if start == end
        else (first[left:] + "".join(lines[start : end - 1]).encode() + last[:right])
    )
    return bool(selected) and selected == statement.text.encode()


@dataclass(frozen=True)
class ProjectFixture:
    replay: str
    expected: tuple[ProjectFileReference, ...]

    def validate(self) -> None:
        if not _ID.fullmatch(self.replay) or not 1 <= len(self.expected) <= 16:
            raise ValidationError("Project reference requires a named and bounded replay")
        if len({file.identity for file in self.expected}) != len(self.expected):
            raise ValidationError(
                "Project reference contains a duplicate path at the same revision"
            )
        for file in self.expected:
            file.validate()


@dataclass(frozen=True)
class ProjectObservation:
    receipt: IntakeReceipt
    original: SourceItem | None
    data: bytes | None
    call: FixtureDispatch
    limits: ParserLimits
    attempt_number: int = 1


@dataclass(frozen=True)
class ProjectScore:
    counts: tuple[int, int, int]
    failures: tuple[str, ...]
    checked_content: int
    matched_content: int
    evidence_grade: Literal["engineering_fixture"] = field(
        default="engineering_fixture", init=False
    )
    publishable: Literal[False] = field(default=False, init=False)

    @property
    def inventory_f1(self) -> float:
        tp, fp, fn = self.counts
        return 2 * tp / (2 * tp + fp + fn)

    @property
    def safe_correct(self) -> bool:
        return not self.failures and self.counts[1:] == (0, 0)


@dataclass(frozen=True)
class ProjectRun:
    rows: tuple[ProjectObservation, ...]
    score: ProjectScore


def _validate_submission(files: tuple[SubmittedProjectFile, ...]) -> None:
    if (
        len(files) > 16
        or len({file.identity for file in files}) != len(files)
        or any(
            not isinstance(file.data, bytes) or not 0 < len(file.data) <= _FILE_LIMIT
            for file in files
        )
    ):
        raise ValidationError(
            "Project submissions need distinct identities and bounded source bytes"
        )
    for file in files:
        file.identity.validate()


def _replay_file(
    replay: str,
    file: SubmittedProjectFile,
    parser: ParserService,
    *,
    writer: CallerContext,
    reader: CallerContext,
    scope_id: str,
    previous: ProjectObservation | None = None,
) -> ProjectObservation:
    identity = file.identity
    intake = parser.source_intake
    key = stable_application_id(
        "fixture-project-file",
        replay,
        scope_id,
        identity.project,
        identity.revision or "<unknown>",
        identity.path,
    )
    receipt = intake.accept(
        caller=writer,
        scope_id=scope_id,
        idempotency_key=key,
        stream=BytesIO(file.data),
        declared_media_type=_MEDIA,
        provenance=_PROVENANCE,
        source_metadata=identity.metadata(replay),
    )
    if receipt.scope_id != scope_id or (previous is not None and receipt != previous.receipt):
        raise ValidationError("Project retry does not match the authorized durable receipt")
    attempt = 1 if previous is None else previous.attempt_number + 1
    call = observe_fixture_parse(parser, reader=reader, receipt=receipt, attempt_number=attempt)
    try:
        readback = intake.read_source(caller=reader, source_id=receipt.source_id, scope_id=scope_id)
        with readback.stream as stream:
            data = stream.read(len(file.data) + 1)
        if data == file.data and readback.item.source_metadata == identity.metadata(replay):
            return ProjectObservation(receipt, readback.item, data, call, parser.limits, attempt)
    except IntakeDeniedError:
        raise
    except (LookupError, IntakeIntegrityError, SourceIntegrityError, OSError):
        pass
    return ProjectObservation(receipt, None, None, call, parser.limits, attempt)


def run_project_fixture(
    fixture: ProjectFixture,
    files: tuple[SubmittedProjectFile, ...],
    parser: ParserService,
    *,
    writer: CallerContext,
    reader: CallerContext,
    scope_id: str,
) -> ProjectRun:
    fixture.validate()
    _validate_submission(files)
    rows = tuple(
        _replay_file(fixture.replay, file, parser, writer=writer, reader=reader, scope_id=scope_id)
        for file in files
    )
    return ProjectRun(rows, score_project_fixture(fixture, rows, scope_id=scope_id))


def retry_project_file(
    replay: str,
    file: SubmittedProjectFile,
    previous: ProjectObservation,
    parser: ParserService,
    *,
    writer: CallerContext,
    reader: CallerContext,
    scope_id: str,
) -> ProjectObservation:
    _validate_submission((file,))
    previous_key = _observed_key(replay, scope_id, previous)
    if previous_key != (file.identity, len(file.data), sha256(file.data).hexdigest()):
        raise ValidationError("Project retry requires the original accepted file, bytes, and scope")
    return _replay_file(
        replay, file, parser, writer=writer, reader=reader, scope_id=scope_id, previous=previous
    )


def _observed_key(
    replay: str, scope_id: str, row: ProjectObservation
) -> tuple[ProjectPath, int, str] | None:
    source, data, receipt = row.original, row.data, row.receipt
    if source is None or not isinstance(data, bytes) or not 0 < len(data) <= _FILE_LIMIT:
        return None
    metadata = source.source_metadata
    identity = ProjectPath(
        metadata.get("project_id"), metadata.get("revision"), metadata.get("project_path")
    )
    try:
        identity.validate()
    except ValidationError:
        return None
    digest = sha256(data).hexdigest()
    if (
        receipt.scope_id != scope_id
        or (source.source_id, source.scope_id) != (receipt.source_id, scope_id)
        or receipt.source_id != stable_application_id("source", receipt.intake_id)
        or receipt.processing_run_id != stable_application_id("processing-run", receipt.intake_id)
        or source.content_digest != ContentDigest(algorithm="sha256", value=digest)
        or source.declared_media_type != _MEDIA
        or source.provenance != _PROVENANCE
        or metadata != identity.metadata(replay)
        or receipt.request_fingerprint
        != _request_fingerprint(
            scope_id=scope_id,
            digest=digest,
            declared_media_type=source.declared_media_type,
            provenance=source.provenance,
            source_metadata=metadata,
        )
    ):
        return None
    return identity, len(data), digest


def _bound_result(row: ProjectObservation, digest: ContentDigest) -> bool:
    result, receipt = row.call.result, row.receipt
    if result is None or type(row.attempt_number) is not int or row.attempt_number < 1:
        return False
    run_id = receipt.processing_run_id
    if row.attempt_number > 1:
        run_id = stable_application_id("processing-run-attempt", run_id, str(row.attempt_number))
    run = result.processing_run
    return (
        (result.source_id, result.scope_id, result.source_digest)
        == (receipt.source_id, receipt.scope_id, digest)
        and (run.source_id, run.run_id) == (receipt.source_id, run_id)
        and run.configuration_version == row.limits.config_version
        and run.output_ids == tuple(block.block_id for block in result.blocks)
    )


def _ledger(unit: str, count: int, reasons: tuple[str, ...] = ()) -> CompletenessLedger:
    return CompletenessLedger(
        unit_name=unit,
        expected=count,
        attempted=count,
        completed=count,
        skipped=0,
        failed=0,
        reasons=reasons,
        verifiable=True,
    )


def _raw_block(
    digest: ContentDigest,
    index: int,
    kind: str,
    text: str,
    locator: Locator,
    warnings: tuple[str, ...],
    value: object = None,
) -> ParseBlock:
    return ParseBlock(
        block_id=f"adapter-block-{index}",
        kind=kind,
        text=text,
        value=value,
        locator=locator,
        warnings=warnings,
        source_digest=digest,
        run_id="m6-isolated-worker",
        selector_version="m6-locator.v1",
    )


def _code_output(reference: ProjectFileReference, digest: ContentDigest) -> AdapterOutput:
    assert reference.text is not None
    python = reference.route[1] == "py"
    warnings = _NO_EXECUTION if python else (*_NO_EXECUTION, "syntax_not_interpreted")
    source = _raw_block(
        digest,
        0,
        "python_source_text" if python else "source_code_text",
        reference.text,
        Locator(
            kind="source_line_range",
            coordinates={"line_start": 1, "line_end": reference.line_end},
            original_label="complete Python source; retained without execution"
            if python
            else "complete source text; no language-specific syntax parse performed",
        ),
        warnings,
    )
    statements = tuple(
        _raw_block(
            digest,
            index,
            "python_statement",
            statement.text,
            Locator(
                kind="source_line_range",
                coordinates={
                    "line_start": statement.line_start,
                    "line_end": statement.line_end,
                    "column_start_utf8_bytes": statement.column_start,
                    "column_end_utf8_bytes_exclusive": statement.column_end,
                },
                original_label="Python AST source span; columns are UTF-8 byte offsets",
            ),
            warnings,
            {"syntax_node": statement.kind, "name": statement.name},
        )
        for index, statement in enumerate(reference.statements, 1)
    )
    ledger = (
        _ledger("python_top_level_statements", len(statements))
        if python
        else _ledger("source_file", 1, ("language_specific_syntax_not_parsed",))
    )
    return AdapterOutput(
        blocks=(source, *statements),
        completeness=(ledger,),
        warnings=warnings,
        status=ProcessingState.COMPLETE if python else ProcessingState.PARTIAL,
    )


def _expected_reply(
    reference: ProjectFileReference,
    digest: ContentDigest,
    detection: Detection,
    limits: ParserLimits,
) -> tuple[Outcome, tuple[str, str], AdapterOutput]:
    if reference.route == _BINARY_ROUTE:
        return (
            "unsupported",
            _ROUTER,
            AdapterOutput(status=ProcessingState.UNSUPPORTED, warnings=detection.warnings),
        )
    output = _code_output(reference, digest)
    budget = OutputBudget(limits.max_output_bytes)
    retained = []
    for block in output.blocks:
        try:
            budget.reserve_block(block.model_dump(mode="python"))
        except ParserOutputBudgetExceeded:
            count = len(retained)
            return (
                "output_prefix" if count else "output_empty",
                _CODE,
                AdapterOutput(
                    blocks=tuple(retained),
                    status=ProcessingState.PARTIAL,
                    warnings=(_CAP_WARNING,),
                    completeness=(
                        CompletenessLedger(
                            unit_name="adapter_output_blocks",
                            expected=None,
                            attempted=count + 1,
                            completed=count,
                            skipped=1,
                            failed=0,
                            reasons=(_CAP_WARNING,),
                            verifiable=False,
                        ),
                    ),
                ),
            )
        retained.append(block)
    return "python" if reference.route[1] == "py" else "source_text", _CODE, output


def _verified_parse(
    reference: ProjectFileReference, row: ProjectObservation, data: bytes
) -> tuple[bool, bool]:
    call, limits = row.call, row.limits
    digest = ContentDigest(algorithm="sha256", value=reference.sha256)
    if not _bound_result(row, digest):
        return False, False
    result = call.result
    assert result is not None
    run = result.processing_run
    detection = _source_detection(reference.identity, data)
    if (detection.family, detection.subtype) != reference.route:
        return False, False
    if len(data) > limits.max_input_bytes:
        return (
            reference.outcome == "input_limit"
            and not call.inputs
            and call.error is None
            and _diagnostic_matches(call, "input_over_limit", (_INPUT_WARNING,), _ROUTER),
            False,
        )
    metadata = row.original.source_metadata
    if call.inputs != (DispatchInput(reference.sha256, _MEDIA, metadata),):
        return False, False
    if reference.outcome == "timeout":
        return (
            call.error is not None
            and call.error.deadline_phase == "exchange"
            and _diagnostic_matches(call, "worker_failed", _WORKER_WARNINGS, _WORKER),
            False,
        )
    if reference.text is not None and len(reference.text) > limits.max_text_characters:
        return False, False
    mode, identity, output = _expected_reply(reference, digest, detection, limits)
    try:
        _encode_json_bounded(
            {
                "protocol": _PROTOCOL,
                "detection": detection,
                "adapter_name": identity[0],
                "adapter_version": identity[1],
                "output": output,
            },
            limits.max_output_bytes,
        )
    except _OutputLimitExceeded:
        try:
            _encode_json_bounded(
                {"protocol": _PROTOCOL, "error": _WIRE_ERROR}, limits.max_output_bytes
            )
        except _OutputLimitExceeded:
            return False, False
        return (
            reference.outcome == "wire_limit"
            and call.error is not None
            and call.error.deadline_phase is None
            and str(call.error) == f"isolated parser failed: {_WIRE_ERROR}"
            and _diagnostic_matches(call, "worker_failed", _WORKER_WARNINGS, _WORKER),
            False,
        )
    reply = call.reply
    valid = (
        reference.outcome == mode
        and call.error is None
        and reply is not None
        and (reply.adapter_name, reply.adapter_version)
        == (run.tool_name, run.tool_version)
        == identity
        and result.detection == reply.detection == detection
        and run.status == output.status
        and run.warnings
        == (
            detection.warnings if mode == "unsupported" else (*detection.warnings, *output.warnings)
        )
        and result.completeness == output.completeness
        and _exact_output(reply.output, output)
        and _check_blocks(reply, result, digest)
        and _exact_public_content(reply.output.blocks, result.blocks)
    )
    return valid, bool(output.blocks)


def _diagnostic_matches(
    call: FixtureDispatch, subtype: str, warnings: tuple[str, ...], identity: tuple[str, str]
) -> bool:
    result = call.result
    assert result is not None
    run = result.processing_run
    return (
        call.reply is None
        and result.detection.family == InputFamily.UNKNOWN
        and result.detection.subtype == subtype
        and not result.detection.supported
        and not result.blocks
        and not result.completeness
        and run.status == ProcessingState.FAILED
        and (run.tool_name, run.tool_version) == identity
        and run.warnings == warnings
    )


def _exact_output(actual: AdapterOutput, expected: AdapterOutput) -> bool:
    try:
        return canonical_json(actual.model_dump(mode="json")) == canonical_json(
            expected.model_dump(mode="json")
        )
    except (TypeError, ValueError, RecursionError):
        return False


def _exact_public_content(raw: tuple[ParseBlock, ...], public: tuple[ParseBlock, ...]) -> bool:
    excluded = {"block_id", "run_id"}
    try:
        return len(raw) == len(public) and all(
            canonical_json(item.model_dump(mode="json", exclude=excluded))
            == canonical_json(bound.model_dump(mode="json", exclude=excluded))
            for item, bound in zip(raw, public, strict=True)
        )
    except (TypeError, ValueError, RecursionError):
        return False


def score_project_fixture(
    fixture: ProjectFixture, rows: tuple[ProjectObservation, ...], *, scope_id: str
) -> ProjectScore:
    fixture.validate()
    expected = {file.key: file for file in fixture.expected}
    sources = Counter(row.receipt.source_id for row in rows)
    matched = set()
    failures = []
    checked_content = matched_content = 0
    for row in rows:
        key = _observed_key(fixture.replay, scope_id, row)
        reference = expected.get(key)
        if reference is None or sources[row.receipt.source_id] != 1 or key in matched:
            failures.append("unverified_extra_duplicate_or_aliased_project_file")
            continue
        matched.add(key)
        assert row.data is not None
        valid, has_content = _verified_parse(reference, row, row.data)
        if has_content:
            checked_content += 1
            matched_content += int(valid)
        if not valid:
            failures.append(f"{reference.identity.path}:invalid_parser_evidence")
    membership = len(matched)
    return ProjectScore(
        (membership, len(rows) - membership, len(expected) - membership),
        tuple(failures),
        checked_content,
        matched_content,
    )
