"""Score the baseline's saved email headers, bodies, and attachment inventory."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from email import policy
from email.errors import MessageError
from email.message import EmailMessage
from email.parser import BytesParser
from typing import Any, Literal

from score_m6_json_fixture import _validate_fixture
from validate_m6_reference_dataset import ValidationError

EMAIL_PROTOCOL = "m6-r3.2-email-engineering.v1"
EMAIL_SUBTYPE = "saved_email"
EMAIL_MEDIA_TYPE = "message/rfc822"
HEADER_KEYS = ("from", "to", "cc", "date", "subject", "message_id")
_HEADER_NAMES = ("From", "To", "Cc", "Date", "Subject", "Message-ID")
_THREAD_NAMES = {"in_reply_to": "In-Reply-To", "references": "References"}
_MIME_HEADERS = ("Content-Type", "Content-Disposition", "Content-Transfer-Encoding", "MIME-Version")
Status = Literal[
    "complete",
    "partial",
    "output_cap",
    "other_route",
    "invalid_reply",
    "wire_failure",
    "failed",
    "capacity",
    "timeout",
]
UnitStatus = Literal["exact", "changed", "missing"]
PartKind = Literal["body", "attachment", "decode_failed", "unparsed"]
_MAX_BYTES = 64 * 1024


@dataclass(frozen=True)
class Section:
    role: str
    start: int
    end: int


@dataclass(frozen=True)
class Part:
    index: int
    kind: PartKind
    content_type: str
    text: str | None = None
    filename: str | None = None
    byte_length: int | None = None
    sections: tuple[Section, ...] = ()


@dataclass(frozen=True)
class PreparedEmail:
    sha256: str
    size: int
    character_count: int
    headers: dict[str, str]
    thread_headers: tuple[str, ...]
    parts: tuple[Part, ...]


@dataclass(frozen=True)
class UnitOutcome:
    unit: str
    index: int | None
    status: UnitStatus


@dataclass(frozen=True)
class SectionOutcome:
    part_index: int
    role: str
    status: Literal["exact", "changed", "moved", "ambiguous", "unavailable"]


@dataclass(frozen=True)
class EmailScore:
    observed_status: Status
    reference_units: int
    thread_headers_unavailable: tuple[str, ...]
    units: tuple[UnitOutcome, ...] | None = None
    sections: tuple[SectionOutcome, ...] | None = None
    header_presence_available: bool = field(default=False, init=False)
    structured_quote_attribution: bool = field(default=False, init=False)
    evidence_grade: Literal["engineering_fixture"] = field(
        default="engineering_fixture", init=False
    )
    publishable: Literal[False] = field(default=False, init=False)

    @property
    def exact_unit_fraction(self) -> float | None:
        if not self.units:
            return None
        return sum(unit.status == "exact" for unit in self.units) / len(self.units)


def _lines(text: str) -> list[str]:
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _sections(raw: Any, text: str) -> tuple[Section, ...]:
    if not isinstance(raw, list) or len(raw) > 24:
        raise ValidationError("Email section inventory must be bounded")
    lines = _lines(text)
    result = []
    previous_end = 0
    for item in raw:
        if not isinstance(item, dict) or item.keys() != {"role", "start", "end"}:
            raise ValidationError("Expected an authored email section and its decoded line range")
        role, start, end = item["role"], item["start"], item["end"]
        if (
            role not in ("reply", "attribution", "quote")
            or type(start) is not int
            or type(end) is not int
            or not previous_end <= start < end <= len(lines)
            or not any(lines[start:end])
        ):
            raise ValidationError("Invalid or overlapping email section range")
        if role == "quote" and not all(line.startswith(">") for line in lines[start:end]):
            raise ValidationError("Quote control requires explicitly marked quote lines")
        result.append(Section(role, start, end))
        previous_end = end
    return tuple(result)


def _part(segment: dict[str, Any]) -> Part:
    kind = segment["segment_type"]
    details = segment.get("structure", {})
    index, media = details.get("part_index"), details.get("content_type")
    if type(index) is not int or not 0 <= index < 64 or type(media) is not str or not media:
        raise ValidationError("Email part needs a bounded MIME walk index and media type")
    value = segment["expected_value"]
    if kind == "email_body_part" and media == "text/plain" and type(value) is str:
        if details.keys() == {"part_index", "content_type", "sections"}:
            return Part(
                index, "body", media, text=value, sections=_sections(details["sections"], value)
            )
    elif details.keys() == {"part_index", "content_type"}:
        if (
            kind == "email_attachment_inventory"
            and isinstance(value, dict)
            and value.keys() == {"filename", "byte_length"}
        ):
            filename, length = value["filename"], value["byte_length"]
            if (
                (filename is None or type(filename) is str)
                and type(length) is int
                and 0 <= length <= _MAX_BYTES
            ):
                return Part(index, "attachment", media, filename=filename, byte_length=length)
        if kind == "email_decode_failed" and media == "text/plain" and value is None:
            return Part(index, "decode_failed", media)
        if (
            kind == "email_unparsed_part"
            and media not in {"text/plain", "text/html"}
            and value is None
        ):
            return Part(index, "unparsed", media)
    raise ValidationError("Unsupported saved email part reference")


def _source_part(index: int, part: EmailMessage) -> Part:
    media = part.get_content_type()
    filename = part.get_filename()
    if filename or part.get_content_disposition() == "attachment":
        return Part(
            index,
            "attachment",
            media,
            filename=filename,
            byte_length=len(part.get_payload(decode=True) or b""),
        )
    if media == "text/html":
        raise ValidationError("HTML bodies need a separate email engineering reference profile")
    if media != "text/plain":
        return Part(index, "unparsed", media)
    try:
        text = part.get_content()
    except (LookupError, UnicodeError, ValueError):
        return Part(index, "decode_failed", media)
    return Part(index, "body", media, text=text)


def _verify_source_inventory(
    data: bytes, headers: dict[str, str], thread: dict[str, str], parts: tuple[Part, ...]
) -> None:
    # Check the independently authored reference against the saved synthetic MIME bytes.
    # These values validate reference evidence and a cap claim, never stand in for worker output.
    try:
        message = BytesParser(policy=policy.default).parsebytes(data)
        header_names = (*_HEADER_NAMES, *_THREAD_NAMES.values())
        if any(len(message.get_all(name, ())) > 1 for name in header_names):
            raise ValidationError(
                "Duplicate header occurrences are outside the engineering profile"
            )
        decoded_headers = {
            key: str(message.get(name, ""))
            for key, name in zip(HEADER_KEYS, _HEADER_NAMES, strict=True)
        }
        decoded_thread = {
            key: str(message[name]) for key, name in _THREAD_NAMES.items() if name in message
        }
        if decoded_headers != headers or decoded_thread != thread:
            raise ValidationError("Email reference headers disagree with the original source")
        actual = []
        for index, part in enumerate(message.walk()):
            if index >= 64 or part.get_content_maintype() == "message":
                raise ValidationError("Email source has excessive parts or an embedded message")
            if any(len(part.get_all(name, ())) > 1 for name in _MIME_HEADERS):
                raise ValidationError("Duplicate MIME headers are outside the engineering profile")
            if not part.is_multipart():
                actual.append(_source_part(index, part))
    except (MessageError, ValueError, RecursionError) as error:
        raise ValidationError(
            "Email source could not establish the verified MIME inventory"
        ) from error
    if tuple(actual) != tuple(replace(part, sections=()) for part in parts):
        raise ValidationError("Email reference MIME inventory disagrees with the original source")


def prepare_email_fixture(
    data: bytes, source: dict[str, Any], reference: dict[str, Any]
) -> PreparedEmail:
    if (
        not isinstance(data, bytes)
        or not 0 < len(data) <= _MAX_BYTES
        or data.startswith(b"\xef\xbb\xbf")
    ):
        raise ValidationError("Saved email fixtures need bounded BOM-free UTF-8 bytes")
    _validate_fixture(
        data,
        source,
        reference,
        input_family="web_email",
        subtype=EMAIL_SUBTYPE,
        media_types=(EMAIL_MEDIA_TYPE,),
        protocol=EMAIL_PROTOCOL,
    )
    try:
        char_count = len(data.decode("utf-8"))
    except UnicodeDecodeError as error:
        raise ValidationError(
            "Saved email fixture is outside the UTF-8 engineering profile"
        ) from error
    units = reference["units"]
    if (
        len(units) != 1
        or reference["evaluation"]["expected_support_status"] != "supported"
        or any(
            item["resolution"] != "adjudicated_from_source"
            for item in reference.get("ambiguities", ())
        )
    ):
        raise ValidationError("Expected one verified saved email reference")
    (unit,) = units
    segments = unit["segments"]
    if (
        unit["unit_type"] != "source"
        or unit["ordinal"] != 0
        or "locator" in unit
        or not unit.get("verifiable", True)
        or not 2 <= len(segments) <= 25
        or len({segment["segment_id"] for segment in segments}) != len(segments)
    ):
        raise ValidationError("Saved email requires root headers and a bounded part inventory")
    for ordinal, segment in enumerate(segments):
        expected = (
            "omitted_by_contract"
            if segment["segment_type"] in {"email_decode_failed", "email_unparsed_part"}
            else "returned"
        )
        if (
            segment["ordinal"] != ordinal
            or segment["verification_status"] != "verified"
            or segment["expected_route_status"] != expected
            or segment.get("locator") != {"scheme": "source_order", "unit_id": unit["unit_id"]}
            or "expected_value" not in segment
        ):
            raise ValidationError("Saved email units must be source-bound and hand-verified")
    headers = segments[0]["expected_value"]
    thread = segments[0].get("structure", {}).get("thread_headers")
    if (
        segments[0]["segment_type"] != "email_headers"
        or not isinstance(headers, dict)
        or headers.keys() != set(HEADER_KEYS)
        or any(type(value) is not str for value in headers.values())
        or not headers["message_id"]
        or not isinstance(thread, dict)
        or thread.keys() - {"in_reply_to", "references"}
        or any(type(value) is not str or not value for value in thread.values())
    ):
        raise ValidationError(
            "Saved email needs decoded headers, message identity, and recorded thread fields"
        )
    parts = tuple(_part(segment) for segment in segments[1:])
    indexes = [part.index for part in parts]
    if indexes != sorted(set(indexes)) or (0 in indexes and len(indexes) != 1):
        raise ValidationError("MIME leaves must have distinct walk indexes in order")
    _verify_source_inventory(data, headers, thread, parts)
    return PreparedEmail(
        source["sha256"].lower(), len(data), char_count, headers, tuple(sorted(thread)), parts
    )


def _section_status(
    section: Section, expected_lines: list[str], observed_lines: list[str] | None
) -> Literal["exact", "changed", "moved", "ambiguous", "unavailable"]:
    if observed_lines is None:
        return "unavailable"
    expected = expected_lines[section.start : section.end]
    if observed_lines[section.start : section.end] == expected:
        return "exact"
    width = len(expected)
    count = sum(
        observed_lines[start : start + width] == expected
        for start in range(len(observed_lines) - width + 1)
    )
    return "moved" if count == 1 else "ambiguous" if count else "changed"


def score_email(
    fixture: PreparedEmail,
    status: Status,
    headers: dict[str, str] | None = None,
    observed: tuple[Part, ...] = (),
) -> EmailScore:
    expected = [part for part in fixture.parts if part.kind in {"body", "attachment"}]
    result = (status, len(fixture.headers) + len(expected), fixture.thread_headers)
    if status not in {"complete", "partial", "output_cap"}:
        return EmailScore(*result)
    units = [
        UnitOutcome(
            key,
            None,
            "missing" if headers is None else "exact" if headers[key] == value else "changed",
        )
        for key, value in fixture.headers.items()
    ]
    by_index = {part.index: part for part in observed}
    sections = []
    for part in expected:
        actual = by_index.get(part.index)
        matched = False
        if part.kind == "body":
            original_lines = _lines(part.text or "")
            seen_lines = (
                _lines(actual.text or "")
                if actual is not None and actual.content_type == part.content_type
                else None
            )
            matched = seen_lines == original_lines
            sections.extend(
                SectionOutcome(
                    part.index, section.role, _section_status(section, original_lines, seen_lines)
                )
                for section in part.sections
            )
        elif actual is not None:
            matched = (part.filename, part.byte_length) == (actual.filename, actual.byte_length)
        matched = matched and actual is not None and actual.content_type == part.content_type
        units.append(
            UnitOutcome(
                part.kind,
                part.index,
                "missing" if actual is None else "exact" if matched else "changed",
            )
        )
    return EmailScore(*result, tuple(units), tuple(sections))
