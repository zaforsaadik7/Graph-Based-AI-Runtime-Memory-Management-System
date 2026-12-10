"""Score exact, source-bound metadata for authored image fixtures."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Literal

from score_m6_json_fixture import _validate_fixture
from validate_m6_reference_dataset import ValidationError

IMAGE_ENGINEERING_PROTOCOL = "m6-r3.2-image-metadata-engineering.v1"
SVG_SOURCE_ONLY = "m6-r3.2-svg-source-only.v1"
MALFORMED_RASTER = "m6-r3.2-malformed-raster.v1"
RASTER_FORMATS = {name.lower(): name for name in ("PNG", "JPEG", "GIF", "TIFF", "BMP", "WEBP")}
IMAGE_MEDIA_TYPES = {**{name: f"image/{name}" for name in RASTER_FORMATS}, "svg": "image/svg+xml"}
_MAX_FIXTURE_BYTES = 128 * 1024
_MAX_EXTRA_PROPERTIES = 16
_FIELDS = ("format", "width", "height", "mode", "frame_count")
Status = Literal[
    "metadata",
    "source_only",
    "pixel_cap",
    "frame_cap",
    "output_cap",
    "other_route",
    "invalid_reply",
    "deployment_ineligible",
    "failed",
    "timeout",
]
ExpectedStatus = Literal["metadata", "source_only", "failed"]
FieldStatus = Literal["exact", "changed", "missing", "extra"]
Property = str | int | bool


@dataclass(frozen=True)
class PreparedImageFixture:
    source_sha256: str
    subtype: str
    media_type: str
    expected_status: ExpectedStatus
    expected_properties: tuple[tuple[str, Property], ...] = ()


@dataclass(frozen=True)
class ImageObservation:
    status: Status
    properties: dict[str, Property] | None = None
    locator_size: tuple[int, int] | None = None


@dataclass(frozen=True)
class ImageFieldOutcome:
    key: str
    status: FieldStatus


@dataclass(frozen=True)
class ImageFixtureScore:
    expected_status: ExpectedStatus
    observed_status: Status
    reference_properties: int
    field_outcomes: tuple[ImageFieldOutcome, ...] | None = None
    locator_matches_reference: bool | None = None
    evidence_grade: Literal["engineering_fixture"] = field(
        default="engineering_fixture", init=False
    )
    publishable: Literal[False] = field(default=False, init=False)

    @property
    def field_counts(self) -> dict[FieldStatus, int] | None:
        if self.field_outcomes is None:
            return None
        return dict(Counter(outcome.status for outcome in self.field_outcomes))

    @property
    def exact_unit_fraction(self) -> float | None:
        if not self.field_outcomes:
            return None
        return sum(outcome.status == "exact" for outcome in self.field_outcomes) / len(
            self.field_outcomes
        )


def validate_image_properties(values: Any) -> None:
    if not isinstance(values, dict) or len(values) > len(_FIELDS) + _MAX_EXTRA_PROPERTIES:
        raise ValidationError("Image metadata needs a bounded property mapping")
    for key, value in values.items():
        if type(key) is not str or not key or len(key) > 64 or not key.isidentifier():
            raise ValidationError("Invalid image metadata key")
        if key in {"width", "height", "frame_count"}:
            valid = type(value) is int and value > 0
        elif key == "format":
            valid = type(value) is str and value in RASTER_FORMATS.values()
        elif key == "mode":
            valid = type(value) is str and 0 < len(value) <= 32 and value.isprintable()
        else:
            valid = type(value) in {int, bool} or (type(value) is str and len(value) <= 64)
        if not valid:
            raise ValidationError("Invalid image metadata property value")


def _reference_properties(unit: dict[str, Any]) -> tuple[tuple[str, Property], ...]:
    segments = unit["segments"]
    if (
        unit["unit_type"] != "image"
        or unit["ordinal"] != 0
        or not unit.get("verifiable", True)
        or "locator" in unit
        or len(segments) != len(_FIELDS)
        or len({segment["segment_id"] for segment in segments}) != len(segments)
    ):
        raise ValidationError(
            "Image fixtures locate the original through five verified property rows"
        )
    properties = {}
    for ordinal, (key, segment) in enumerate(zip(_FIELDS, segments, strict=True)):
        if (
            segment["ordinal"] != ordinal
            or segment["segment_type"] != "image_metadata_property"
            or segment["verification_status"] != "verified"
            or segment["expected_route_status"] != "returned"
            or segment.get("structure") != {"metadata_key": key}
            or segment.get("locator") != {"scheme": "source_order", "unit_id": unit["unit_id"]}
            or "expected_value" not in segment
        ):
            raise ValidationError(
                "Image property row needs an exact key, value, and source locator"
            )
        properties[key] = segment["expected_value"]
    validate_image_properties(properties)
    return tuple(properties.items())


def prepare_image_fixture(
    source_bytes: bytes, source: dict[str, Any], reference: dict[str, Any]
) -> PreparedImageFixture:
    subtype = source.get("subtype")
    if (
        not isinstance(source_bytes, bytes)
        or not 0 < len(source_bytes) <= _MAX_FIXTURE_BYTES
        or not isinstance(subtype, str)
        or subtype not in IMAGE_MEDIA_TYPES
    ):
        raise ValidationError("Image fixtures need bounded bytes and an approved image profile")
    media_type = IMAGE_MEDIA_TYPES[subtype]
    _validate_fixture(
        source_bytes,
        source,
        reference,
        input_family="image",
        subtype=subtype,
        media_types=(media_type,),
        protocol=IMAGE_ENGINEERING_PROTOCOL,
    )
    evaluation = reference["evaluation"]
    support, contract = evaluation["expected_support_status"], evaluation.get("route_contract_id")
    identity = (source["sha256"].lower(), subtype, media_type)
    units = reference["units"]
    if subtype == "svg" and support == "partial_by_design" and contract == SVG_SOURCE_ONLY:
        if not units:
            return PreparedImageFixture(*identity, "source_only")
    if subtype in RASTER_FORMATS and support == "unsupported" and contract == MALFORMED_RASTER:
        if not units:
            return PreparedImageFixture(*identity, "failed")
    if (
        subtype not in RASTER_FORMATS
        or support != "supported"
        or contract is not None
        or len(units) != 1
        or any(
            item["resolution"] != "adjudicated_from_source"
            for item in reference.get("ambiguities", ())
        )
    ):
        raise ValidationError("Image reference does not match an eligible raster or diagnostic")
    properties = _reference_properties(units[0])
    if dict(properties)["format"] != RASTER_FORMATS[subtype]:
        raise ValidationError("Image reference format contradicts the source profile")
    return PreparedImageFixture(*identity, "metadata", properties)


def score_prepared_image_fixture(
    fixture: PreparedImageFixture, observation: ImageObservation
) -> ImageFixtureScore:
    expected = dict(fixture.expected_properties)
    details = (fixture.expected_status, observation.status, len(expected))
    if observation.status == "metadata":
        validate_image_properties(observation.properties)
        if observation.locator_size is None:
            raise ValidationError("A metadata observation needs a whole-image locator")
    elif observation.properties is not None or observation.locator_size is not None:
        raise ValidationError("Non-metadata observations cannot supply a metadata block")
    if not expected or observation.status not in {"metadata", "output_cap"}:
        return ImageFixtureScore(*details)
    observed = observation.properties if observation.properties is not None else {}
    outcomes = []
    for key in (*expected, *sorted(observed.keys() - expected.keys())):
        outcome: FieldStatus
        if key not in observed:
            outcome = "missing"
        elif key not in expected:
            outcome = "extra"
        else:
            outcome = "exact" if observed[key] == expected[key] else "changed"
        outcomes.append(ImageFieldOutcome(key, outcome))
    locator_matches = None
    if observation.locator_size is not None:
        locator_matches = observation.locator_size == (expected["width"], expected["height"])
    return ImageFixtureScore(*details, tuple(outcomes), locator_matches)
