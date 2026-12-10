"""Score shared module-level Python declarations from frozen source references."""

from __future__ import annotations

import re
import tokenize
from bisect import bisect_right
from dataclasses import dataclass, field, replace
from io import BytesIO
from pathlib import PurePosixPath
from typing import Any, Literal

from score_m6_json_fixture import _validate_fixture
from validate_m6_reference_dataset import ValidationError

PYTHON_FIXTURE_PROTOCOL = "m6-r3.2-python-syntax-engineering.v1"
PYTHON_DIAGNOSTIC = "m6-r3.2-python-syntax-diagnostic.v1"
PYTHON_MEDIA_TYPE = "application/octet-stream"
Kind = Literal["function", "class"]
Status = Literal["complete", "capped", "syntax_error", "syntax_error_capped", "failed", "timeout"]
_SOURCE_IDENTITY = re.compile(r"fixture://([A-Za-z0-9._-]+)/([^\\\s?#%:]+\.py)")
_HEADERS = {
    "function": re.compile(rb"(?:async[ \t]+)?def[ \t]"),
    "class": re.compile(rb"class[ \t]"),
}
_KEYWORD_KIND: dict[str, Kind] = {"def": "function", "async": "function", "class": "class"}


@dataclass(frozen=True, order=True)
class Declaration:
    kind: Kind
    start: int
    end: int


@dataclass(frozen=True)
class PreparedPythonFixture:
    source: bytes
    source_sha256: str
    path: str
    revision: str
    line_starts: tuple[int, ...]
    header_starts: frozenset[tuple[int, Kind]]
    expected: frozenset[Declaration] | None

    def position(self, offset: int) -> tuple[int, int]:
        line = bisect_right(self.line_starts, offset)
        return line, offset - self.line_starts[line - 1]

    def offset(self, line: object, column: object) -> int:
        if (
            type(line) is not int
            or not 1 <= line <= len(self.line_starts)
            or type(column) is not int
            or column < 0
        ):
            raise ValidationError("Python locator requires valid integer line and byte column")
        offset = self.line_starts[line - 1] + column
        if offset > len(self.source) or self.position(offset) != (line, column):
            raise ValidationError("Python byte column is outside its line")
        return offset


@dataclass(frozen=True)
class PythonObservation:
    status: Status
    declarations: tuple[Declaration, ...] = ()


@dataclass(frozen=True)
class PythonFixtureScore:
    observed_status: Status
    route_match: bool
    matched: tuple[Declaration, ...]
    missing: tuple[Declaration, ...]
    extra: tuple[Declaration, ...]
    unavailable_reason: str | None
    evidence_grade: Literal["engineering_fixture"] = field(
        default="engineering_fixture", init=False
    )
    publishable: Literal[False] = field(default=False, init=False)

    @property
    def inventory_f1(self) -> float | None:
        if self.unavailable_reason is not None:
            return None
        twice_matches = 2 * len(self.matched)
        return twice_matches / (twice_matches + len(self.missing) + len(self.extra))


def _module_headers(fixture: PreparedPythonFixture) -> frozenset[tuple[int, Kind]]:
    """Cross-check declaration starts without deriving reference spans from either parser."""
    headers = set()
    at_start = True
    try:
        for token in tokenize.tokenize(BytesIO(fixture.source).readline):
            if token.type == tokenize.ENCODING and token.string != "utf-8":
                raise ValidationError("Python fixture declares an encoding other than UTF-8")
            if token.type in {
                tokenize.ENCODING,
                tokenize.COMMENT,
                tokenize.NL,
                tokenize.INDENT,
                tokenize.DEDENT,
            }:
                continue
            if at_start and token.type == tokenize.NAME and token.start[1] == 0:
                kind = _KEYWORD_KIND.get(token.string)
                start = fixture.line_starts[token.start[0] - 1]
                if kind is not None and _HEADERS[kind].match(fixture.source, start):
                    headers.add((start, kind))
            at_start = token.type == tokenize.NEWLINE
    except (SyntaxError, tokenize.TokenError, UnicodeError) as error:
        raise ValidationError(
            "Scorable Python fixtures need verifiable lexical structure"
        ) from error
    return frozenset(headers)


def validate_declaration(
    fixture: PreparedPythonFixture, kind: Kind, start: object, end: object
) -> Declaration:
    if (
        type(start) is not int
        or type(end) is not int
        or not 0 <= start < end <= len(fixture.source)
        or (start, kind) not in fixture.header_starts
        or not _HEADERS[kind].match(fixture.source, start, end)
    ):
        raise ValidationError("Invalid top-level Python declaration span or kind")
    try:
        fixture.source[start:end].decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValidationError("Python declaration splits a UTF-8 character") from error
    return Declaration(kind, start, end)


def _expected_declaration(fixture: PreparedPythonFixture, segment: dict[str, Any]) -> Declaration:
    kind = segment["segment_type"]
    locator = segment.get("locator", {})
    if (
        kind not in _HEADERS
        or locator.keys() != {"scheme", "start", "end"}
        or locator["scheme"] != "byte_offset"
        or segment["verification_status"] != "verified"
        or segment["expected_route_status"] != "returned"
    ):
        raise ValidationError("Python reference needs a verified function or class byte range")
    decl = validate_declaration(fixture, kind, locator["start"], locator["end"])
    if segment.get("exact_text") != fixture.source[decl.start : decl.end].decode("utf-8"):
        raise ValidationError("Python reference text does not match its source bytes")
    return decl


def prepare_python_fixture(
    source_bytes: bytes, source: dict[str, Any], reference: dict[str, Any]
) -> PreparedPythonFixture:
    if not isinstance(source_bytes, bytes) or not source_bytes:
        raise ValidationError("Python fixture requires nonempty immutable source bytes")
    _validate_fixture(
        source_bytes,
        source,
        reference,
        input_family="code",
        subtype="py",
        media_types=(PYTHON_MEDIA_TYPE,),
        protocol=PYTHON_FIXTURE_PROTOCOL,
    )
    try:
        source_bytes.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValidationError("Python engineering fixtures require BOM-free UTF-8") from error
    if (
        source_bytes.startswith(b"\xef\xbb\xbf")
        or b"\x00" in source_bytes
        or b"\r" in source_bytes.replace(b"\r\n", b"")
    ):
        raise ValidationError("Python fixtures require BOM-free source with LF or CRLF")
    locator = reference["source"].get("source_locator_ref")
    identity = _SOURCE_IDENTITY.fullmatch(locator) if isinstance(locator, str) else None
    if identity is None:
        raise ValidationError("Python fixture requires a pinned source file path and revision")
    revision, path = identity.groups()
    if path != PurePosixPath(path).as_posix() or path.startswith("/") or ".." in path.split("/"):
        raise ValidationError("Python fixture source path must be canonical and relative")
    fixture = PreparedPythonFixture(
        source_bytes,
        source["sha256"].lower(),
        path,
        revision,
        (0, *(match.end() for match in re.finditer(b"\n", source_bytes))),
        frozenset(),
        None,
    )
    units = reference["units"]
    evaluation = reference["evaluation"]
    if evaluation["expected_support_status"] == "unsupported":
        if units or evaluation.get("route_contract_id") != PYTHON_DIAGNOSTIC:
            raise ValidationError(
                "Malformed Python diagnostics require an explicit non-scoring label"
            )
        return fixture
    if (
        evaluation["expected_support_status"] != "supported"
        or evaluation.get("route_contract_id") == PYTHON_DIAGNOSTIC
        or len(units) != 1
        or units[0]["unit_type"] != "code_file"
        or units[0]["ordinal"] != 0
        or not units[0].get("verifiable", True)
        or any(
            item["resolution"] != "adjudicated_from_source"
            for item in reference.get("ambiguities", ())
        )
    ):
        raise ValidationError("Expected one verified Python source inventory")
    fixture = replace(fixture, header_starts=_module_headers(fixture))
    segments = units[0]["segments"]
    declarations = tuple(_expected_declaration(fixture, segment) for segment in segments)
    if (
        [segment["ordinal"] for segment in segments] != list(range(len(segments)))
        or len({segment["segment_id"] for segment in segments}) != len(segments)
        or any(
            left.end > right.start
            for left, right in zip(declarations, declarations[1:], strict=False)
        )
    ):
        raise ValidationError("Python declaration references must be distinct and in source order")
    return replace(fixture, expected=frozenset(declarations))


def score_prepared_python_fixture(
    fixture: PreparedPythonFixture, observation: PythonObservation
) -> PythonFixtureScore:
    observed = frozenset(observation.declarations)
    if len(observed) != len(observation.declarations):
        raise ValidationError("Duplicate Python declarations cannot receive paired credit")
    status = observation.status
    expected = fixture.expected
    if expected is None:
        return PythonFixtureScore(status, status == "syntax_error", (), (), (), "syntax_diagnostic")
    if status not in {"complete", "capped"}:
        return PythonFixtureScore(status, False, (), tuple(sorted(expected)), (), status)
    return PythonFixtureScore(
        status,
        status == "complete",
        tuple(sorted(expected & observed)),
        tuple(sorted(expected - observed)),
        tuple(sorted(observed - expected)),
        None if expected or observed else "zero_denominator",
    )
