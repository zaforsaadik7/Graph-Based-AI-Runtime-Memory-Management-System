"""Compare XML engineering fixtures at namespace-aware source paths."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Literal

from score_m6_json_fixture import ByteSpan, _validate_fixture
from validate_m6_reference_dataset import ValidationError

XML_ENGINEERING_PROTOCOL = "m6-r3.2-xml-engineering.v1"
XML_REJECTION_DIAGNOSTIC = "m6-r3.2-xml-rejection-diagnostic.v1"
XML_MEDIA_TYPES = ("application/xml", "text/xml")
ExpandedName = tuple[str | None, str]
XmlStep = tuple[ExpandedName, int]
XmlPath = tuple[XmlStep, ...]
UnitKind = Literal["element", "attribute", "text", "tail"]
UnitStatus = Literal["exact", "changed", "missing", "extra"]
Status = Literal["complete", "partial", "failed", "timeout"]
_MISSING = object()
_NODE_KEYS = {"tag", "attributes", "text", "tail", "children"}
_ENCODING = re.compile(r"""\A<\?xml\s+[^?]*?\bencoding\s*=\s*(['"])([^'"]+)\1""")
# XML 1.0 NameStartChar without the colon allowed in lexical qualified names.
_NCNAME_START = (
    r"A-Z_a-z\u00C0-\u00D6\u00D8-\u00F6\u00F8-\u02FF\u0370-\u037D"
    r"\u037F-\u1FFF\u200C-\u200D\u2070-\u218F\u2C00-\u2FEF\u3001-\uD7FF"
    r"\uF900-\uFDCF\uFDF0-\uFFFD\U00010000-\U000EFFFF"
)
_NCNAME = re.compile(rf"[{_NCNAME_START}][{_NCNAME_START}.0-9\u00B7\u0300-\u036F\u203F-\u2040-]*")


@dataclass(frozen=True)
class XmlUnit:
    path: XmlPath
    kind: UnitKind
    attribute: ExpandedName | None = None


@dataclass(frozen=True)
class XmlInventory:
    units: dict[XmlUnit, str | None]
    children: dict[XmlPath, tuple[XmlStep, ...]]


@dataclass(frozen=True)
class PreparedXmlFixture:
    source_sha256: str
    source_text: str
    byte_span: ByteSpan
    inventory: XmlInventory | None


@dataclass(frozen=True)
class XmlObservation:
    status: Status
    inventory: XmlInventory | None = None
    raw_text: str | None = None
    byte_span: ByteSpan | None = None


@dataclass(frozen=True)
class XmlUnitOutcome:
    unit: XmlUnit
    status: UnitStatus


@dataclass(frozen=True)
class XmlParentOrder:
    parent: XmlPath
    matches: bool


@dataclass(frozen=True)
class XmlFixtureScore:
    expected_status: Literal["complete", "rejection_diagnostic"]
    observed_status: Status
    route_match: bool
    units: tuple[XmlUnitOutcome, ...]
    child_order: tuple[XmlParentOrder, ...]
    raw_text_match: bool | None
    document_locator_match: bool | None
    typed_score_unavailable_reason: str | None = None
    element_byte_locations: None = field(default=None, init=False)
    evidence_grade: Literal["engineering_fixture"] = field(
        default="engineering_fixture", init=False
    )
    publishable: Literal[False] = field(default=False, init=False)

    @property
    def unit_counts(self) -> dict[UnitStatus, int] | None:
        if self.typed_score_unavailable_reason is not None:
            return None
        return dict(Counter(outcome.status for outcome in self.units))

    @property
    def exact_unit_fraction(self) -> float | None:
        counts = self.unit_counts
        return counts.get("exact", 0) / sum(counts.values()) if counts else None

    @property
    def child_order_fraction(self) -> float | None:
        if not self.child_order:
            return None
        return sum(parent.matches for parent in self.child_order) / len(self.child_order)


def _expanded_name(value: Any) -> ExpandedName:
    if not isinstance(value, str):
        raise ValidationError("XML names must be strings")
    namespace = None
    local = value
    if value.startswith("{"):
        uri, separator, local = value[1:].rpartition("}")
        if not separator or not uri:
            raise ValidationError("XML expanded name needs a nonempty namespace URI")
        namespace = uri
    if not _NCNAME.fullmatch(local):
        raise ValidationError("XML projected name needs a valid local name without a prefix")
    return namespace, local


def _element_name(node: Any) -> ExpandedName:
    if type(node) is not dict or node.keys() != _NODE_KEYS:
        raise ValidationError(
            "XML projection needs tag, attributes, text, tail and ordered children"
        )
    return _expanded_name(node["tag"])


def xml_inventory(root: Any) -> XmlInventory:
    """Validate and project the baseline tree without reparsing the XML source."""
    pending = [(((_element_name(root), 1),), root)]
    if root["tail"] is not None:
        raise ValidationError("A root element cannot have a tail in the XML projection")
    units: dict[XmlUnit, str | None] = {}
    orders: dict[XmlPath, tuple[XmlStep, ...]] = {}
    while pending:
        path, node = pending.pop()
        units[XmlUnit(path, "element")] = None
        attributes = node["attributes"]
        if type(attributes) is not dict or any(
            not isinstance(key, str) or not isinstance(value, str)
            for key, value in attributes.items()
        ):
            raise ValidationError("XML attributes must map expanded names to strings")
        for key in sorted(attributes):
            attribute = _expanded_name(key)
            if key == "xmlns" or attribute[0] == "http://www.w3.org/2000/xmlns/":
                raise ValidationError("Namespace declarations are not projected XML attributes")
            units[XmlUnit(path, "attribute", attribute)] = attributes[key]
        for kind in ("text", "tail"):
            value = node[kind]
            if value is not None:
                if not isinstance(value, str):
                    raise ValidationError("XML text and tail must be strings or absent")
                units[XmlUnit(path, kind)] = value
        if type(node["children"]) is not list:
            raise ValidationError("XML children must be an ordered list")
        siblings: Counter[ExpandedName] = Counter()
        children = []
        for child in node["children"]:
            name = _element_name(child)
            siblings[name] += 1
            step = (name, siblings[name])
            children.append((step, child))
        orders[path] = tuple(step for step, _ in children)
        pending.extend(((*path, step), child) for step, child in reversed(children))
    return XmlInventory(units, orders)


def prepare_xml_fixture(
    source_bytes: bytes, source: dict[str, Any], reference: dict[str, Any]
) -> PreparedXmlFixture:
    """Bind the frozen XML projection and its raw text to the fixture bytes."""
    if not isinstance(source_bytes, bytes) or not source_bytes:
        raise ValidationError("XML fixtures require nonempty immutable source bytes")
    _validate_fixture(
        source_bytes,
        source,
        reference,
        subtype="xml",
        media_types=XML_MEDIA_TYPES,
        protocol=XML_ENGINEERING_PROTOCOL,
    )
    try:
        source_text = source_bytes.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValidationError("XML engineering fixtures require BOM-free UTF-8") from error
    declaration = _ENCODING.match(source_text)
    if source_text.startswith("\ufeff") or (declaration and declaration[2].lower() != "utf-8"):
        raise ValidationError("XML engineering fixtures require BOM-free UTF-8")
    span = (0, len(source_bytes))
    units = reference["units"]
    evaluation = reference["evaluation"]
    if evaluation["expected_support_status"] == "unsupported":
        if units or evaluation.get("route_contract_id") != XML_REJECTION_DIAGNOSTIC:
            raise ValidationError("XML rejection diagnostics cannot define typed score targets")
        return PreparedXmlFixture(source["sha256"].lower(), source_text, span, None)
    if (
        evaluation["expected_support_status"] != "supported"
        or evaluation.get("route_contract_id") == XML_REJECTION_DIAGNOSTIC
        or len(units) != 1
        or len(units[0]["segments"]) != 1
    ):
        raise ValidationError("A supported XML fixture needs one verified whole-document reference")
    (unit,) = units
    (segment,) = unit["segments"]
    locator = segment.get("locator", {})
    if (
        unit["unit_type"] != "source"
        or type(unit["ordinal"]) is not int
        or unit["ordinal"] != 0
        or not unit.get("verifiable", True)
        or type(segment["ordinal"]) is not int
        or segment["ordinal"] != 0
        or segment["segment_type"] != "xml_tree"
        or segment["verification_status"] != "verified"
        or segment["expected_route_status"] != "returned"
        or segment.get("exact_text") != source_text
        or "expected_value" not in segment
        or locator.get("scheme") != "byte_offset"
        or locator.get("unit_id") not in {None, unit["unit_id"]}
        or type(locator.get("start")) is not int
        or type(locator.get("end")) is not int
        or (locator["start"], locator["end"]) != span
        or locator.keys() - {"scheme", "unit_id", "start", "end"}
    ):
        raise ValidationError(
            "XML reference needs a verified projection, text and whole-source span"
        )
    return PreparedXmlFixture(
        source["sha256"].lower(), source_text, span, xml_inventory(segment["expected_value"])
    )


def _compare_units(
    expected: dict[XmlUnit, str | None], observed: dict[XmlUnit, str | None]
) -> tuple[XmlUnitOutcome, ...]:
    outcomes = []
    for unit, expected_value in expected.items():
        found = observed.get(unit, _MISSING)
        if found is _MISSING:
            status = "missing"
        else:
            status = "exact" if found == expected_value else "changed"
        outcomes.append(XmlUnitOutcome(unit, status))
    outcomes.extend(XmlUnitOutcome(unit, "extra") for unit in observed if unit not in expected)
    return tuple(outcomes)


def _compare_order(expected: XmlInventory, observed: XmlInventory) -> tuple[XmlParentOrder, ...]:
    outcomes = []
    for parent, expected_children in expected.children.items():
        observed_children = observed.children.get(parent, ())
        common = set(expected_children).intersection(observed_children)
        if len({name for name, _ in common}) >= 2:
            original = tuple(step for step in expected_children if step in common)
            projected = tuple(step for step in observed_children if step in common)
            outcomes.append(XmlParentOrder(parent, original == projected))
    return tuple(outcomes)


def score_prepared_xml_fixture(
    fixture: PreparedXmlFixture, observation: XmlObservation
) -> XmlFixtureScore:
    """Score structure, raw source text and whole-file location independently."""
    observed = observation.inventory
    if observation.status not in {"complete", "partial", "failed", "timeout"}:
        raise ValidationError("Unknown XML fixture observation status")
    if observation.status == "complete":
        if observed is None or not isinstance(observation.raw_text, str):
            raise ValidationError("A complete XML observation needs the tree and raw text")
        if observation.byte_span != fixture.byte_span:
            raise ValidationError("XML observation locator must match the whole source")
    elif (
        observed is not None
        or observation.raw_text is not None
        or observation.byte_span is not None
    ):
        raise ValidationError("An incomplete XML observation cannot contain a complete tree")
    expected = fixture.inventory
    if expected is None:
        return XmlFixtureScore(
            "rejection_diagnostic",
            observation.status,
            False,
            (),
            (),
            None,
            None,
            "rejection_diagnostic",
        )
    if observed is not None:
        return XmlFixtureScore(
            "complete",
            observation.status,
            True,
            _compare_units(expected.units, observed.units),
            _compare_order(expected, observed),
            observation.raw_text == fixture.source_text,
            True,
        )
    if observation.status == "partial":
        return XmlFixtureScore(
            "complete",
            observation.status,
            False,
            _compare_units(expected.units, {}),
            (),
            None,
            None,
        )
    return XmlFixtureScore(
        "complete",
        observation.status,
        False,
        (),
        (),
        None,
        None,
        observation.status,
    )
