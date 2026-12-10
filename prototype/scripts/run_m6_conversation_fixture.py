"""Run saved conversation fixtures through the approved isolated JSON Lines worker."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from run_m6_json_fixture import WorkerFailure, WorkerReply, run_baseline_fixture_worker
from run_m6_jsonl_fixture import observe_jsonl_reply
from score_m6_conversation_fixture import (
    CONVERSATION_MEDIA_TYPE,
    ConversationFixtureScore,
    FailureStatus,
    prepare_conversation_fixture,
    score_conversation_reply,
)
from validate_m6_reference_dataset import ValidationError

from memory_service.core.parsing.models import InputFamily, ParserLimits


@dataclass(frozen=True)
class ConversationFixtureRun:
    source_sha256: str
    limits: ParserLimits
    score: ConversationFixtureScore
    reply: WorkerReply | None = None
    failure: WorkerFailure | None = None


def run_conversation_fixture(
    source_bytes: bytes,
    source: dict[str, Any],
    reference: dict[str, Any],
    *,
    limits: ParserLimits | None = None,
) -> ConversationFixtureRun:
    fixture = prepare_conversation_fixture(source_bytes, source, reference)
    limits = limits if limits is not None else ParserLimits()
    reply, failure = run_baseline_fixture_worker(
        source_bytes,
        filename="fixture.jsonl",
        media_type=CONVERSATION_MEDIA_TYPE,
        limits=limits,
    )
    if failure is None:
        assert reply is not None
        if (reply.detection.family, reply.detection.subtype) != (InputFamily.STRUCTURED, "jsonl"):
            return ConversationFixtureRun(
                fixture.source_sha256,
                limits,
                ConversationFixtureScore("other_route"),
                reply,
            )
        try:
            observation = observe_jsonl_reply(reply, fixture.source_sha256)
            score = score_conversation_reply(fixture, observation)
        except ValidationError as error:
            failure = WorkerFailure("invalid_reply", str(error))
        else:
            return ConversationFixtureRun(fixture.source_sha256, limits, score, reply)

    status: FailureStatus = "failed"
    if failure.category in {"timeout", "invalid_reply"}:
        status = failure.category
    return ConversationFixtureRun(
        fixture.source_sha256,
        limits,
        ConversationFixtureScore(status),
        reply,
        failure,
    )
