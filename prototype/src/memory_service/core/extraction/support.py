"""Conservative support checks for a bounded set of offline text constructions."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from memory_service.core.contracts import TimePrecision, ValidTime
from memory_service.core.record_schemas import (
    DiscourseAct,
    EntityMentionValue,
    EventPayload,
    FactClaimPayload,
    FactualityDegree,
    FrameKind,
    GoalOrPlanPayload,
    HolderReference,
    LiteralValue,
    PayloadModel,
    PlanStatus,
    Polarity,
    PreferencePayload,
    PreferencePersistence,
    WorldMode,
)

# No case folding or arbitrary open-ended substrings. The patterns cover complete,
# explicit statements in this offline slice, including the need to abstain on variants.
_NAME = r"(?:Project )?[A-Z][a-zA-Z0-9-]*"
_BINARY = re.compile(
    rf"(?P<subject>{_NAME}) (?P<verb>uses|does not use|works on|is a friend of) "
    rf"(?P<object>{_NAME})\."
)
_PREFERENCE = re.compile(
    rf"(?P<holder>{_NAME}) prefers (?P<value>CSV|JSON) for "
    r"(?P<context>(?:weekly|monthly) exports)\."
)
_PLAN = re.compile(
    rf"(?P<owner>{_NAME}) (?P<status>plans|proposes|is scheduled) to migrate "
    rf"(?P<target>{_NAME})\."
)
_TRANSFER = re.compile(
    r"(?:On (?P<time>[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:Z|[+-][0-9]{2}:[0-9]{2})), )?"
    rf"(?P<sender>{_NAME}) transferred (?P<amount>[1-9][0-9]{{0,11}}) taka to "
    rf"(?P<recipient>{_NAME})(?P<plan_complete> and marked that transfer plan complete)?\."
)


@dataclass(frozen=True)
class Support:
    """The explicit occurrence a dependent proposal may link to in this batch."""

    transfer: bool = False


def _entity(text: str) -> EntityMentionValue:
    return EntityMentionValue(text=text)


def _holder(text: str) -> HolderReference:
    return HolderReference(kind="entity_mention", text=text)


def _transfer_values(match: re.Match[str]) -> dict[str, EntityMentionValue | LiteralValue]:
    amount = match["amount"]
    return {
        "sender": _entity(match["sender"]),
        "recipient": _entity(match["recipient"]),
        "amount": LiteralValue(
            value=int(amount), value_type="money", unit="BDT", original_text=f"{amount} taka"
        ),
    }


def _time(match: re.Match[str]) -> ValidTime | None:
    stamped = match["time"]
    if stamped is None:
        return ValidTime(precision=TimePrecision.UNKNOWN)
    try:
        boundary = datetime.fromisoformat(stamped)
    except ValueError:
        return None
    return ValidTime(start=boundary, precision=TimePrecision.EXACT)


def _supports_fact(
    payload: FactClaimPayload,
    text: str,
    predicate: str,
    source_id: str,
    valid_time: ValidTime,
) -> Support | None:
    frame = payload.proposition
    expected_polarity = Polarity.NEGATIVE if " does not use " in text else Polarity.POSITIVE
    if (
        payload.world_mode != WorldMode.ACTUAL_WORLD
        or payload.discourse_act not in (None, DiscourseAct.ASSERTION)
        or payload.claim_links
        or frame.qualifiers
        or len(payload.factuality_assessments) != 1
    ):
        return None
    assessment = payload.factuality_assessments[0]
    if (
        assessment.factuality_degree != FactualityDegree.CERTAIN
        or assessment.polarity != expected_polarity
        or assessment.holder_ref != HolderReference(kind="source", source_id=source_id)
    ):
        return None
    arguments = {item.role: item.value for item in frame.arguments}
    if len(arguments) != len(frame.arguments):
        return None
    if predicate == "TRANSFER" and frame.kind == FrameKind.NARY_RELATION:
        transfer = _TRANSFER.fullmatch(text)
        if transfer and _time(transfer) == valid_time and arguments == _transfer_values(transfer):
            amount = arguments["amount"]
            if isinstance(amount, LiteralValue) and type(amount.value) is int:
                return Support(transfer=True)
        return None
    match = _BINARY.fullmatch(text)
    if (
        match is None
        or frame.kind != FrameKind.BINARY_RELATION
        or valid_time.precision != TimePrecision.UNKNOWN
    ):
        return None
    relation = {
        "uses": "USES",
        "does not use": "USES",
        "works on": "WORKS_ON",
        "is a friend of": "FRIEND_OF",
    }[match["verb"]]
    if predicate == relation and arguments == {
        "subject": _entity(match["subject"]),
        "object": _entity(match["object"]),
    }:
        return Support()
    return None


def _supports_event(payload: EventPayload, text: str, event_kind: str) -> Support | None:
    transfer = _TRANSFER.fullmatch(text)
    if (
        transfer is None
        or event_kind != "MONEY_TRANSFER"
        or len(payload.claim_refs) != 1
        or payload.location is not None
        or payload.attributes
        or payload.event_relations
    ):
        return None
    participants = {item.role: item.value for item in payload.participants}
    if (
        len(participants) != len(payload.participants)
        or participants != _transfer_values(transfer)
        or payload.occurrence_time != _time(transfer)
    ):
        return None
    amount = participants["amount"]
    return (
        Support(transfer=True)
        if isinstance(amount, LiteralValue) and type(amount.value) is int
        else None
    )


def _supports_preference(payload: PreferencePayload, text: str) -> bool:
    match = _PREFERENCE.fullmatch(text)
    return bool(
        match
        and payload.holder_ref == _holder(match["holder"])
        and payload.target.role == "activity"
        and payload.target.value == LiteralValue(value=match["context"])
        and payload.preferred_value == LiteralValue(value=match["value"])
        and payload.context == match["context"]
        and payload.source_wording == text
        and payload.persistence == PreferencePersistence.CONTEXTUAL
    )


def _supports_plan(payload: GoalOrPlanPayload, text: str) -> Support | None:
    if payload.timeframe is not None or payload.blocker is not None:
        return None
    if payload.status == PlanStatus.COMPLETED:
        transfer = _TRANSFER.fullmatch(text)
        if (
            transfer
            and transfer["plan_complete"] is not None
            and payload.owner_ref == _holder(transfer["sender"])
            and payload.action == f"transfer {transfer['amount']} taka"
            and payload.target == _entity(transfer["recipient"])
            and _time(transfer) is not None
        ):
            return Support(transfer=True)
        return None
    match = _PLAN.fullmatch(text)
    if match is None:
        return None
    expected = {
        "plans": PlanStatus.INTENDED,
        "proposes": PlanStatus.PROPOSED,
        "is scheduled": PlanStatus.SCHEDULED,
    }[match["status"]]
    if (
        payload.status == expected
        and payload.owner_ref == _holder(match["owner"])
        and payload.action == "migrate"
        and payload.target == _entity(match["target"])
    ):
        return Support()
    return None


def check_support(
    payload: PayloadModel,
    text: str,
    *,
    label: str,
    source_id: str,
    valid_time: ValidTime,
) -> Support | None:
    if len(text) > 512:
        return None
    if isinstance(payload, FactClaimPayload):
        return _supports_fact(payload, text, label, source_id, valid_time)
    if valid_time.precision != TimePrecision.UNKNOWN:
        return None
    if isinstance(payload, EventPayload):
        return _supports_event(payload, text, label)
    if isinstance(payload, PreferencePayload):
        return Support() if _supports_preference(payload, text) else None
    if isinstance(payload, GoalOrPlanPayload):
        return _supports_plan(payload, text)
    return None
