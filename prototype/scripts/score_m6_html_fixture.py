"""Score saved HTML's title and ordered text at whole-document scope."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal

from score_m6_json_fixture import _validate_fixture
from validate_m6_reference_dataset import ValidationError

HTML_PROTOCOL = "m6-r3.2-saved-html-engineering.v1"
HTML_SCOPE = {"saved_html_page": "page", "saved_html_snippet": "snippet"}
HTML_MEDIA_TYPE = "text/html"
_MAX_BYTES = 64 * 1024
Status = Literal[
    "complete",
    "output_cap",
    "other_route",
    "invalid_reply",
    "wire_failure",
    "failed",
    "capacity",
    "timeout",
]
UnitStatus = Literal["exact", "changed", "missing"]


def _text(value: str) -> str:
    return " ".join(value.split())


@dataclass(frozen=True)
class PreparedHtmlFixture:
    source_sha256: str
    source_size: int
    character_count: int
    scope: str
    title: str | None
    document_text: str
    order_markers: tuple[str, ...]
    excluded_markers: tuple[str, ...]


@dataclass(frozen=True)
class HtmlSnapshot:
    title: str | None
    document_text: str


@dataclass(frozen=True)
class HtmlFixtureScore:
    scope: str
    observed_status: Status
    title: UnitStatus | None = None
    document_text: UnitStatus | None = None
    locator_match: bool | None = None
    order_match: bool | None = None
    unexpected_markers: tuple[str, ...] | None = None
    evidence_grade: Literal["engineering_fixture"] = field(
        default="engineering_fixture", init=False
    )
    publishable: Literal[False] = field(default=False, init=False)

    @property
    def exact_unit_fraction(self) -> float | None:
        if self.title is None or self.document_text is None:
            return None
        return ((self.title == "exact") + (self.document_text == "exact")) / 2


def _marker_sequence(text: str, markers: tuple[str, ...]) -> tuple[str, ...]:
    if not markers:
        return ()
    alternatives = "|".join(
        re.escape(marker) for marker in sorted(set(markers), key=lambda s: (-len(s), s))
    )
    return tuple(re.findall(alternatives, text))


def _markers(values: Any) -> tuple[str, ...]:
    if (
        not isinstance(values, list)
        or len(values) > 32
        or any(
            not isinstance(value, str) or not 0 < len(value) <= 128 or value != _text(value)
            for value in values
        )
    ):
        raise ValidationError("HTML reference markers must be bounded normalized strings")
    return tuple(values)


def prepare_html_fixture(
    data: bytes, source: dict[str, Any], reference: dict[str, Any]
) -> PreparedHtmlFixture:
    subtype = source.get("subtype")
    if (
        not isinstance(data, bytes)
        or not 0 < len(data) <= _MAX_BYTES
        or data.startswith(b"\xef\xbb\xbf")
        or not isinstance(subtype, str)
        or subtype not in HTML_SCOPE
    ):
        raise ValidationError("Saved HTML fixtures require bounded BOM-free UTF-8 source bytes")
    scope = HTML_SCOPE[subtype]
    _validate_fixture(
        data,
        source,
        reference,
        input_family="web_email",
        subtype=subtype,
        media_types=(HTML_MEDIA_TYPE,),
        protocol=HTML_PROTOCOL,
    )
    try:
        decoded = data.decode("utf-8")
    except UnicodeError as error:
        raise ValidationError("Saved HTML fixture is not valid UTF-8") from error
    evaluation = reference["evaluation"]
    units = reference["units"]
    if (
        evaluation["expected_support_status"] != "supported"
        or evaluation.get("route_contract_id") != subtype
        or len(units) != 1
        or any(
            item["resolution"] != "adjudicated_from_source"
            for item in reference.get("ambiguities", ())
        )
    ):
        raise ValidationError("Saved HTML needs one verified page or snippet reference")
    (unit,) = units
    segments = unit["segments"]
    if (
        unit["unit_type"] != "source"
        or unit["ordinal"] != 0
        or "locator" in unit
        or not unit.get("verifiable", True)
        or len(segments) != 2
        or len({segment["segment_id"] for segment in segments}) != 2
    ):
        raise ValidationError("Saved HTML requires title and document-text reference units")
    locator = {"scheme": "byte_offset", "start": 0, "end": len(data), "unit_id": unit["unit_id"]}
    for ordinal, (segment, kind) in enumerate(
        zip(segments, ("html_title", "html_document_text"), strict=True)
    ):
        if (
            segment["ordinal"] != ordinal
            or segment["segment_type"] != kind
            or segment["verification_status"] != "verified"
            or segment["expected_route_status"] != "returned"
            or segment.get("locator") != locator
            or "expected_value" not in segment
        ):
            raise ValidationError(
                "HTML reference must bind both verified units to the whole source"
            )
    title, document_text = (segment["expected_value"] for segment in segments)
    if (title is not None and type(title) is not str) or type(document_text) is not str:
        raise ValidationError("HTML reference requires text and a string or null title")
    info = segments[1].get("structure", {})
    if info.keys() != {"order_markers", "excluded_markers"}:
        raise ValidationError("HTML reference must declare its text order and exclusion checks")
    order = _markers(info["order_markers"])
    excluded = _markers(info["excluded_markers"])
    normalized = _text(document_text)
    if _marker_sequence(normalized, order) != order or any(
        marker in normalized for marker in excluded
    ):
        raise ValidationError("HTML diagnostic markers contradict the authored text reference")
    return PreparedHtmlFixture(
        source["sha256"].lower(),
        len(data),
        len(decoded),
        scope,
        title,
        document_text,
        order,
        excluded,
    )


def score_html_observation(
    fixture: PreparedHtmlFixture, status: Status, snapshot: HtmlSnapshot | None = None
) -> HtmlFixtureScore:
    if status == "output_cap":
        return HtmlFixtureScore(fixture.scope, status, "missing", "missing")
    if snapshot is None:
        return HtmlFixtureScore(fixture.scope, status)
    observed = _text(snapshot.document_text)
    observed_title = _text(snapshot.title) if snapshot.title is not None else None
    expected_title = _text(fixture.title) if fixture.title is not None else None
    return HtmlFixtureScore(
        fixture.scope,
        status,
        "exact" if observed_title == expected_title else "changed",
        "exact" if observed == _text(fixture.document_text) else "changed",
        locator_match=True,
        order_match=_marker_sequence(observed, fixture.order_markers) == fixture.order_markers
        if fixture.order_markers
        else None,
        unexpected_markers=tuple(
            marker
            for marker in fixture.excluded_markers
            if marker in observed or marker in (observed_title or "")
        ),
    )
