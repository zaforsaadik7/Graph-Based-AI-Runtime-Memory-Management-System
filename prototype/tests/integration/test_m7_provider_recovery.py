from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import count
from threading import Event

import pytest

from memory_service.core.extraction.adapter import (
    AdapterReply,
    ExtractionLimits,
    FinishStatus,
    ScriptedExtractionAdapter,
)
from memory_service.core.extraction.provider_policy import (
    OfflineProvider,
    ProviderCode,
    ProviderGate,
    ProviderReply,
    RecoveryLimits,
    RouteWait,
)
from memory_service.core.extraction.recovery import (
    OfflineExtractionRecovery,
    RecoveryClock,
    _authorization,
)
from memory_service.core.extraction.service import ExtractionService
from memory_service.core.source_intake import IntakeDeniedError

from .test_m7_evidence_verification import _READ, _SCOPE, _WRITE, _accept, _service, _turn
from .test_m7_evidence_verification import pipeline as pipeline
from .test_m7_offline_extraction import (
    _FACT,
    _PLAN,
    _body,
    _fact_payload,
    _plan,
    _propose,
    _verified,
)

_ORIGIN = datetime(2026, 12, 11, tzinfo=UTC)
_ROUTE = "isolated-offline-fixture"
_ROUTES = count()
_EMPTY_BATCH = _body()


class _Clock:
    def __init__(self):
        self.now = 0.0
        self.wall_adjustment = 0.0
        self.waits = []

    def utcnow(self):
        return _ORIGIN + timedelta(seconds=self.now + self.wall_adjustment)

    def wait(self, event, delay):
        self.waits.append(delay)
        self.now += delay
        return event.is_set()

    def contract(self):
        return RecoveryClock(lambda: self.now, self.utcnow, self.wait)


def _response(
    finish=FinishStatus.COMPLETE,
    *,
    body=_EMPTY_BATCH,
    sent=True,
    status=None,
    code=None,
    header=None,
    usage=(7, 3),
    completed="matching",
    retries=0,
):
    def script(request, context):
        if sent:
            context.mark_sent()
        ids = (
            tuple(unit.unit_id for unit in request.units) if completed == "matching" else completed
        )
        return ProviderReply(
            AdapterReply(
                finish,
                body,
                input_tokens=usage[0],
                output_tokens=usage[1],
                transport_retries=retries,
            ),
            status,
            code,
            header,
            ids,
        )

    return script


def _overload():
    return _response(FinishStatus.ERROR, status=503, code=ProviderCode.OVERLOAD, usage=(None, None))


def _rate(header):
    return _response(FinishStatus.ERROR, status=429, code=ProviderCode.RATE_LIMIT, header=header)


class _Script:
    def __init__(self, *steps):
        self.steps = deque(steps)
        self.calls = []

    def __call__(self, request, context):
        self.calls.append(
            (
                tuple(unit.unit_id for unit in request.units),
                context.repair_code,
                context.max_output_tokens,
                context.deadline,
            )
        )
        if not self.steps:
            pytest.fail("unexpected extra dispatch")
        return self.steps.popleft()(request, context)


def _recovery(
    script,
    *,
    clock=None,
    limits=None,
    gate=None,
    independent=None,
    evidence=None,
    extraction_limits=None,
    schema_compatible=True,
):
    validator = ExtractionService(
        evidence,
        ScriptedExtractionAdapter(AdapterReply(FinishStatus.ERROR)),
        limits=extraction_limits,
    )
    gate = gate or ProviderGate(f"{_ROUTE}:{next(_ROUTES)}")
    return OfflineExtractionRecovery(
        validator,
        OfflineProvider(gate.route, script, schema_compatible=schema_compatible),
        gate,
        limits=limits,
        clock=(clock or _Clock()).contract(),
        jitter=lambda: 0.5,
        independently_extractable=independent,
    )


def _start(runner, *texts, source="source:s1", status="verified", started=0.0):
    evidence = replace(_verified(*texts, status=status), source_id=source, scope_id=_SCOPE)
    return runner._start_verified(evidence, auth=_authorization(_READ, _SCOPE), started=started)


@pytest.mark.parametrize(
    ("finish", "status", "code", "sent", "reason"),
    [
        (FinishStatus.ERROR, 429, ProviderCode.SPEND_CAP, True, "spend_cap"),
        (FinishStatus.ERROR, 429, None, True, "unclassified_provider_reply"),
        (FinishStatus.ERROR, 500, None, True, "unclassified_provider_reply"),
        (FinishStatus.ERROR, 503, "unrecognized", True, "unclassified_provider_reply"),
        (FinishStatus.ERROR, 401, None, True, "provider_access_denied"),
        (FinishStatus.ERROR, 403, ProviderCode.PERMISSION, True, "permission"),
        (FinishStatus.ERROR, 400, ProviderCode.INVALID_REQUEST, True, "invalid_request"),
        (FinishStatus.REFUSAL, 200, None, True, "provider_refusal"),
        (FinishStatus.TOOL_ONLY, 200, None, True, "provider_tool_only"),
        (FinishStatus.TIMEOUT, None, None, True, "unknown_after_send"),
        (FinishStatus.CANCELLED, None, None, True, "provider_cancelled"),
    ],
)
def test_terminal_and_ambiguous_failures_do_not_replay(finish, status, code, sent, reason):
    script = _Script(_response(finish, status=status, code=code, sent=sent))
    runner = _recovery(script)
    outcome = _start(runner, _FACT)
    assert outcome.terminal and outcome.reason == reason
    assert outcome.wire_sends == int(sent) and len(outcome.attempts) == 1
    assert runner.resume(outcome.handle, caller=_READ).attempts == outcome.attempts
    if reason == "unknown_after_send":
        (attempt,) = outcome.attempts
        assert not attempt.usage_known and attempt.charged == attempt.reserved


@pytest.mark.parametrize(
    "finish,code",
    [
        (FinishStatus.TIMEOUT, None),
        (FinishStatus.ERROR, ProviderCode.CONNECTION),
    ],
)
def test_pre_send_failure_uses_attempt_slot_but_no_wire_or_token_charge(finish, code):
    clock = _Clock()
    script = _Script(_response(finish, code=code, sent=False), _response())
    result = _start(_recovery(script, clock=clock), _FACT)
    assert result.status == "complete" and result.wire_sends == result.logical_attempts == 1
    assert [row.phase for row in result.attempts] == ["initial", "retry"]
    assert result.attempts[0].charged.cost_units == 0 and clock.waits == [0.1]
    assert result.attempts[1].charged.cost_units == 13


def test_transient_retry_ceiling_and_repair_share_parent_dispatch_budget():
    script = _Script(
        _overload(),
        _overload(),
        _response(body=b'{"candidates":Oops}'),
        _response(FinishStatus.ERROR, status=503, code=ProviderCode.OVERLOAD),
    )
    report = _start(_recovery(script), _FACT)
    assert [row.phase for row in report.attempts] == ["initial", "retry", "retry", "repair"]
    assert report.logical_attempts == 2 and report.repair_attempts == 1 and report.wire_sends == 4
    assert script.calls[-1][1] == "invalid_json_response"
    assert len({probe.attempt_id for probe in report.attempts}) == 4
    assert report.terminal and report.reason == "temporary_overload"

    script = _Script(_overload(), _overload(), _overload())
    report = _start(_recovery(script), _FACT)
    assert (
        report.terminal and report.reason == "transient_retry_exhausted" and report.wire_sends == 3
    )


@pytest.mark.parametrize(
    ("body", "expected_repair"),
    [
        (b'{"candidates":Oops}', 1),
        (b'{"unsupported":[]}', 1),
        (b'{"candidates":[', 0),
        (b'{"candidates":["unterminated', 0),
        (b'{"candidates":["\xff"]}', 0),
        (b'{"candidates":[{"x":1,"x":2}]}', 0),
        (_body({"unknown": "field"}), 0),
    ],
)
def test_only_repairable_complete_structural_errors_get_one_send(body, expected_repair):
    steps = [_response(body=body)]
    if expected_repair:
        steps.append(_response(body=body))
    runner = _recovery(_Script(*steps))
    report = _start(runner, _FACT)
    assert report.repair_attempts == expected_repair and report.wire_sends == 1 + expected_repair
    assert report.terminal and report.status == "pending"


def test_semantic_or_evidence_failure_does_not_trigger_repair():
    unrelated = "Project Atlas was compared with Python."
    candidate = _propose("fact_claim", unrelated, _fact_payload())
    forged = _propose(
        "fact_claim", unrelated, _fact_payload(), unit_id="different", candidate_id="forged"
    )
    runner = _recovery(_Script(_response(body=_body(candidate, forged))))
    result = _start(runner, unrelated)
    assert result.wire_sends == 1 and result.repair_attempts == 0 and not result.newly_eligible
    assert [item.reason for item in result.results[0].report.outcomes] == [
        "source_support_unresolved",
        "unverified_candidate_citation",
    ]


@pytest.mark.parametrize("header", ["6", "Fri, 11 Dec 2026 00:00:06 GMT"])
def test_retry_after_resume_preserves_deadline_budget_and_monotonic_due_time(header):
    clock = _Clock()
    script = _Script(_rate(header), _response())
    runner = _recovery(script, clock=clock, limits=RecoveryLimits(dispatches=2))
    first = _start(runner, _FACT)
    assert first.status == "deferred" and first.next_attempt_at == _ORIGIN + timedelta(seconds=6)
    clock.now = 5
    clock.wall_adjustment = -600
    assert runner.resume(first.handle, caller=_READ).wire_sends == 1 and not clock.waits
    clock.now = 6
    resumed = runner.resume(first.handle, caller=_READ)
    assert resumed.status == "complete" and resumed.wire_sends == 2
    assert [row.phase for row in resumed.attempts] == ["initial", "retry"]


def test_malformed_retry_hint_falls_back_to_jitter_and_long_hint_cannot_extend_deadline():
    clock = _Clock()
    runner = _recovery(_Script(_rate("invalid"), _response()), clock=clock)
    assert _start(runner, _FACT).status == "complete" and clock.waits == [0.1]
    runner = _recovery(_Script(_rate("9999999999999999999999")))
    result = _start(runner, _FACT)
    assert result.terminal and result.reason == "operation_deadline" and result.wire_sends == 1


def test_short_wait_returning_early_does_not_bypass_due_time():
    clock = _Clock()
    runner = _recovery(_Script(_rate("1"), _response()), clock=clock)
    runner._clock = replace(clock.contract(), wait=lambda event, seconds: False)
    result = _start(runner, _FACT)
    assert result.status == "deferred" and result.wire_sends == 1
    clock.now = 1
    assert runner.resume(result.handle, caller=_READ).status == "complete"


@pytest.mark.parametrize(
    ("limits", "reason"),
    [
        (RecoveryLimits(input_tokens=1), "input_token_budget_exhausted"),
        (RecoveryLimits(output_tokens=511), "output_token_budget_exhausted"),
        (RecoveryLimits(cost_units=1), "cost_budget_exhausted"),
    ],
)
def test_each_hard_budget_can_reject_before_first_dispatch(limits, reason):
    script = _Script()
    result = _start(_recovery(script, limits=limits), _FACT)
    assert result.terminal and result.reason == reason and not script.calls and not result.attempts


def test_dispatch_limit_applies_to_repairs_with_or_without_a_wire_send():
    for first in (_response(body=b'{"invalid":[] }'), _response(FinishStatus.TIMEOUT, sent=False)):
        script = _Script(first)
        result = _start(_recovery(script, limits=RecoveryLimits(dispatches=1)), _FACT)
        assert result.terminal and result.reason == "dispatch_budget_exhausted"
        assert len(result.attempts) == 1


def test_late_result_holds_full_reservation_and_never_yields_candidates():
    clock = _Clock()

    def late(request, context):
        response = _response()(request, context)
        clock.now = context.deadline + 0.1
        return response

    result = _start(_recovery(_Script(late), clock=clock), _FACT)
    (attempt,) = result.attempts
    assert result.terminal and result.reason == "unknown_after_send"
    assert attempt.sent and not attempt.usage_known and attempt.reserved == attempt.charged
    assert not result.newly_eligible


@pytest.mark.parametrize("case", ["overrun", "hidden_retry", "duplicate_send", "missing_send"])
def test_adapter_boundary_rejects_contract_violations(case):
    def double(request, context):
        context.mark_sent()
        context.mark_sent()

    fixtures = {
        "overrun": _response(usage=(99_000, None)),
        "hidden_retry": _response(retries=1),
        "duplicate_send": double,
        "missing_send": _response(sent=False),
    }
    runner = _recovery(_Script(fixtures[case]))
    result = _start(runner, _FACT)
    assert result.terminal and not result.newly_eligible
    assert (
        result.reason
        == {
            "overrun": "provider_reservation_breach",
            "hidden_retry": "transport_contract_violation",
            "duplicate_send": "transport_contract_violation",
            "missing_send": "unclassified_provider_reply",
        }[case]
    )
    assert result.wire_sends == int(case != "missing_send")
    if case != "missing_send":
        assert _start(runner, _FACT, source="different").reason == "route_quarantined"


@pytest.mark.parametrize("manifest", [None, ("u0",), ("u0", "u0"), ("u0", "unknown")])
def test_empty_reply_does_not_complete_unacknowledged_units(manifest):
    result = _start(_recovery(_Script(_response(completed=manifest))), _FACT, _PLAN)
    assert result.status == "pending" and result.reason == "incomplete_unit_manifest"
    assert result.remaining_units == ("u0", "u1")


def test_all_units_acknowledged_and_partial_source_distinguish_empty_from_complete():
    complete = _start(_recovery(_Script(_response())), _FACT, _PLAN)
    assert complete.status == "complete" and complete.source_coverage == "complete_empty"
    assert complete.results[0].report.status == "work_empty"
    partial = _start(_recovery(_Script(_response())), _FACT, status="partial")
    assert partial.status == "partial" and partial.unverified_source_coverage
    assert partial.source_coverage == "incomplete"
    assert partial.results[0].report.status == "work_empty"


def test_windows_partial_jsonl_work_empty_is_not_a_source_empty_result(pipeline):
    intake, _ = pipeline
    receipt = _accept(
        intake,
        _turn(_FACT) + b'\n{"text":"escaped\\nassertion"}',
        filename="recovery-partial-empty.jsonl",
        media="application/jsonl",
    )
    runner = _recovery(_Script(_response()), evidence=_service(intake))
    result = runner.start(caller=_READ, intake_id=receipt.intake_id, scope_id=_SCOPE)
    (work,) = result.results
    assert result.unverified_source_coverage and not result.remaining_units
    assert result.source_coverage == "incomplete"
    assert work.report.status == "work_empty" and result.contains_report(work.report)
    assert work.report.recovery_operation_id == result.handle.operation_id


def test_source_coverage_requires_each_expected_work_unit_once():
    runner = _recovery(
        _Script(_response(FinishStatus.INCOMPLETE), _response(), _response()),
        independent=lambda _: frozenset({"u0", "u1"}),
    )
    result = _start(runner, _FACT, _PLAN)
    first, second = result.results
    assert result.source_coverage == "complete_empty"
    assert replace(result, results=(first,)).source_coverage == "incomplete"
    assert replace(result, results=(first, first, second)).source_coverage == "incomplete"
    mismatched = replace(result, results=(first, replace(second, unit_ids=("foreign",))))
    assert mismatched.source_coverage == "incomplete"
    duplicated_inventory = replace(
        result.handle, evidence_manifest=result.handle.evidence_manifest * 2
    )
    assert replace(result, handle=duplicated_inventory).source_coverage == "incomplete"


def test_source_only_work_preserves_recovery_completion_but_not_semantic_coverage():
    generic = _propose("generic", _PLAN, {"reason": "ambiguous_semantics"}, unit_id="u1")
    result = _start(
        _recovery(
            _Script(
                _response(FinishStatus.INCOMPLETE), _response(), _response(body=_body(generic))
            ),
            independent=lambda _: frozenset({"u0", "u1"}),
        ),
        _FACT,
        _PLAN,
    )
    assert result.status == "complete" and not result.remaining_units
    assert [work.report.status for work in result.results] == ["work_empty", "source_only"]
    assert result.source_coverage == "incomplete"


def test_split_resume_preserves_completed_child_and_does_not_duplicate_handoff():
    clock = _Clock()
    fact = _propose("fact_claim", _FACT, _fact_payload(), candidate_id="same")
    plan = _plan(unit_id="u1")
    plan["candidate_id"] = "same"
    script = _Script(
        _response(FinishStatus.INCOMPLETE),
        _response(body=_body(fact)),
        _rate("6"),
        _response(body=_body(plan)),
    )
    runner = _recovery(script, clock=clock, independent=lambda evidence: frozenset({"u0", "u1"}))
    first = _start(runner, _FACT, _PLAN)
    assert first.status == "deferred" and first.remaining_units == ("u1",)
    assert first.source_coverage == "incomplete"
    assert runner.observe(first.handle, caller=_READ).attempts == first.attempts
    assert [entry.candidate.record_type.value for entry in first.newly_eligible] == ["fact_claim"]
    replay = runner.resume(first.handle, caller=_READ)
    assert not replay.newly_eligible and replay.deliveries == first.newly_eligible
    clock.now = 6
    resumed = runner.resume(first.handle, caller=_READ)
    assert resumed.status == "complete" and resumed.remaining_units == ()
    assert resumed.source_coverage == "complete"
    observed = runner.observe(first.handle, caller=_READ)
    assert observed.source_coverage == "complete" and not observed.newly_eligible
    assert observed.contains_report(first.results[0].report)
    assert [entry.candidate.record_type.value for entry in resumed.newly_eligible] == [
        "goal_or_plan"
    ]
    assert first.newly_eligible[0].delivery_id != resumed.newly_eligible[0].delivery_id
    replay = runner.resume(first.handle, caller=_READ)
    assert not replay.newly_eligible
    assert replay.deliveries == first.newly_eligible + resumed.newly_eligible
    assert [call[0] for call in script.calls] == [("u0", "u1"), ("u0",), ("u1",), ("u1",)]


def test_split_gate_and_child_cross_unit_dependencies_fail_visible():
    unsafe = _start(
        _recovery(_Script(_response(FinishStatus.INCOMPLETE))), _FACT, "Maya denied it."
    )
    assert unsafe.terminal and unsafe.reason == "provider_input_or_output_limit_unsplit"
    assert unsafe.remaining_units == ("u0", "u1") and unsafe.wire_sends == 1
    proposal = _plan(unit_id="u0")
    runner = _recovery(
        _Script(_response(FinishStatus.INCOMPLETE), _response(body=_body(proposal)), _response()),
        independent=lambda _: frozenset({"u0", "u1"}),
    )
    result = _start(runner, _FACT, _PLAN)
    # This proposal actually cites the plan wording from a different unit.
    assert result.remaining_units == ("u0",) and not result.newly_eligible
    assert result.results[0].report.outcomes[0].reason == "unverified_candidate_citation"


def test_oversized_input_can_split_before_dispatch_and_holds_if_no_independence():
    caps = ExtractionLimits(input_bytes=30)
    result = _start(_recovery(_Script(), extraction_limits=caps), _FACT, _PLAN)
    assert result.reason == "adapter_input_byte_limit_unsplit" and result.wire_sends == 0
    script = _Script(_response(), _response())
    result = _start(
        _recovery(script, extraction_limits=caps, independent=lambda _: frozenset({"u0", "u1"})),
        _FACT,
        _PLAN,
    )
    assert result.status == "complete" and [call[0] for call in script.calls] == [("u0",), ("u1",)]


def test_retry_counts_survive_split_for_original_units():
    script = _Script(_overload(), _response(FinishStatus.INCOMPLETE), _overload(), _response())
    runner = _recovery(
        script,
        limits=RecoveryLimits(retries_per_unit=1),
        independent=lambda _: frozenset({"u0", "u1"}),
    )
    result = _start(runner, _FACT, _PLAN)
    assert result.wire_sends == 4 and result.remaining_units == ("u0",)
    assert result.results[0].outcome == "transient_retry_exhausted"


def test_missing_state_binding_expiry_and_revocation_cannot_reset_budget():
    clock = _Clock()
    runner = _recovery(_Script(_rate("6")), clock=clock)
    deferred = _start(runner, _FACT)
    altered = replace(deferred.handle, source_digest="wrong")
    assert runner.resume(altered, caller=_READ).reason == "recovery_state_unavailable"
    changed_run = replace(_verified(_FACT), scope_id=_SCOPE)
    changed_run = replace(
        changed_run,
        parser_run=changed_run.parser_run.model_copy(
            update={
                "configuration_version": "changed-parser-configuration",
            }
        ),
    )
    mismatched = runner._start_verified(changed_run, auth=_authorization(_READ, _SCOPE), started=0)
    assert mismatched.reason == "recovery_state_unavailable" and not mismatched.attempts
    assert (
        _recovery(_Script()).resume(deferred.handle, caller=_READ).reason
        == "recovery_state_unavailable"
    )
    revoked = _READ.model_copy(
        update={"access": _READ.access.model_copy(update={"grant_epoch": "changed"})}
    )
    with pytest.raises(IntakeDeniedError):
        runner.resume(deferred.handle, caller=revoked)
    with pytest.raises(IntakeDeniedError):
        runner.observe(deferred.handle, caller=revoked)
    clock.now = 31
    expired = runner.resume(deferred.handle, caller=_READ)
    assert expired.terminal and expired.reason == "operation_deadline" and expired.wire_sends == 1
    assert _start(runner, _FACT).attempts == expired.attempts


def test_observe_rechecks_delegation_expiry_without_dispatching():
    clock = _Clock()
    script = _Script(_response())
    runner = _recovery(script, clock=clock)
    principal = _READ.principal.model_copy(
        update={
            "delegated_by_principal_id": "issuer:owner",
            "delegation_id": "test-delegation",
            "delegation_expires_at": _ORIGIN + timedelta(seconds=1),
        }
    )
    caller = _READ.model_copy(
        update={
            "principal": principal,
            "access": _READ.access.model_copy(update={"principal": principal}),
        }
    )
    evidence = replace(_verified(_FACT), scope_id=_SCOPE)
    completed = runner._start_verified(evidence, auth=_authorization(caller, _SCOPE), started=0)
    assert runner.observe(completed.handle, caller=caller).source_coverage == "complete_empty"
    clock.now = 1
    with pytest.raises(IntakeDeniedError, match="delegation expired"):
        runner.observe(completed.handle, caller=caller)
    assert len(script.calls) == 1


def test_shared_capacity_and_cancellation_hold_slot_until_inflight_transport_returns():
    clock = _Clock()
    entered, released = Event(), Event()
    gate = ProviderGate(f"{_ROUTE}:{next(_ROUTES)}", capacity=1)

    def slow(request, context):
        response = _response()(request, context)
        entered.set()
        assert released.wait(5)
        return response

    runner = _recovery(_Script(_rate("6"), slow, _response()), clock=clock, gate=gate)
    first = _start(runner, _FACT)
    clock.now = 6
    with ThreadPoolExecutor(1) as work:
        running = work.submit(runner.resume, first.handle, caller=_READ)
        try:
            assert entered.wait(5)
            assert runner.resume(first.handle, caller=_READ).status == "busy"
            assert runner.cancel(first.handle, caller=_READ).status == "busy"
            second = _start(runner, _PLAN, source="other-source", started=clock.now)
            assert second.status == "deferred" and second.reason == "provider_capacity"
        finally:
            released.set()
        cancelled = running.result(timeout=5)
    assert cancelled.status == "cancelled" and cancelled.reason == "cancelled_after_send"
    assert not cancelled.attempts[-1].usage_known and not cancelled.newly_eligible
    clock.now = 6.2
    assert runner.resume(second.handle, caller=_READ).status == "complete"


def test_circuit_allows_one_probe_and_late_prior_success_cannot_close_it():
    gate = ProviderGate(_ROUTE, capacity=2, failure_threshold=1)
    old = gate.acquire(0, retry=False)
    other = gate.acquire(0, retry=False)
    gate.finish(other, 0, availability="unavailable")
    gate.finish(old, 1, availability="healthy")
    assert gate.acquire(1, retry=False) == RouteWait("circuit_open", 5)
    probe = gate.acquire(5, retry=False)
    assert probe.probe and isinstance(gate.acquire(5, retry=False), RouteWait)
    gate.finish(probe, 5, availability="healthy")
    assert not gate.acquire(5, retry=False).probe


def test_provider_retry_rate_budget_is_shared_and_expires():
    clock = _Clock()
    gate = ProviderGate(f"{_ROUTE}:{next(_ROUTES)}", retry_capacity=1, failure_threshold=8)
    runner = _recovery(
        _Script(_overload(), _response(), _overload(), _response()), gate=gate, clock=clock
    )
    assert _start(runner, _FACT).status == "complete"
    second = _start(runner, _PLAN, source="another", started=clock.now)
    assert second.status == "deferred" and second.reason == "provider_retry_capacity"
    assert second.wire_sends == 1
    clock.now = 11
    assert runner.resume(second.handle, caller=_READ).status == "complete"


@pytest.mark.parametrize("failure", [RuntimeError, KeyboardInterrupt])
def test_interruption_after_send_retains_reservation_and_releases_capacity(failure):
    secret = "private provider response"

    def interrupted(request, context):
        context.mark_sent()
        raise failure(secret)

    gate = ProviderGate(f"{_ROUTE}:{next(_ROUTES)}", capacity=1)
    runner = _recovery(_Script(interrupted, _response()), gate=gate)
    result = _start(runner, _FACT)
    assert result.reason in {"unknown_after_send", "cancelled_after_send"}
    assert result.attempts[0].charged == result.attempts[0].reserved
    assert secret not in repr(result) and _FACT not in repr(result)
    assert _start(runner, _PLAN, source="other").status == "complete"


def test_windows_normal_intake_parser_recovery_and_candidate_validation(pipeline):
    intake, _ = pipeline
    raw = _turn(_FACT)
    receipt = _accept(intake, raw, filename="m7-turn.jsonl", media="application/jsonl")

    def candidate(request, context):
        (unit,) = request.units
        fact = _propose("fact_claim", _FACT, _fact_payload(), unit_id=unit.unit_id)
        return _response(body=_body(fact))(request, context)

    runner = _recovery(
        _Script(_response(FinishStatus.TIMEOUT, sent=False), candidate), evidence=_service(intake)
    )
    with pytest.raises(IntakeDeniedError):
        runner.start(caller=_WRITE, intake_id=receipt.intake_id, scope_id=_SCOPE)
    result = runner.start(caller=_READ, intake_id=receipt.intake_id, scope_id=_SCOPE)
    assert result.status == "complete" and result.handle.parser_run_id == receipt.processing_run_id
    assert len(result.attempts) == 2 and result.wire_sends == 1
    (eligible,) = result.newly_eligible
    (citation,) = eligible.candidate.citations
    location = citation.locator.coordinates
    assert raw[location["byte_start"] : location["byte_end"]] == _FACT.encode()


def test_second_coordinator_cannot_reset_a_configured_route_or_operation_budget():
    clock = _Clock()
    gate = ProviderGate(f"{_ROUTE}:{next(_ROUTES)}")
    runner = _recovery(
        _Script(_rate("6")), clock=clock, gate=gate, limits=RecoveryLimits(dispatches=1)
    )
    first = _start(runner, _FACT)
    with pytest.raises(ValueError, match="already configured"):
        _recovery(_Script(), gate=ProviderGate(gate.route))
    clock.now = 6
    resume = runner.resume(first.handle, caller=_READ)
    assert (
        resume.terminal and resume.reason == "dispatch_budget_exhausted" and resume.wire_sends == 1
    )


def test_incompatible_adapter_schema_is_blocked_before_dispatch():
    result = _start(_recovery(_Script(), schema_compatible=False), _FACT)
    assert (
        result.terminal and result.reason == "incompatible_adapter_schema" and not result.attempts
    )


def test_unknown_child_usage_reserves_budget_against_its_siblings():
    script = _Script(_response(FinishStatus.INCOMPLETE), _response(FinishStatus.TIMEOUT))
    result = _start(
        _recovery(
            script,
            limits=RecoveryLimits(output_tokens=520),
            independent=lambda _: frozenset({"u0", "u1"}),
        ),
        _FACT,
        _PLAN,
    )
    assert result.reason == "output_token_budget_exhausted" and result.remaining_units == (
        "u0",
        "u1",
    )
    assert result.wire_sends == 2 and result.attempts[-1].charged.output_tokens == 512


def test_result_that_expires_during_validation_is_not_handed_off(monkeypatch):
    clock = _Clock()
    fact = _propose("fact_claim", _FACT, _fact_payload())
    runner = _recovery(_Script(_response(body=_body(fact))), clock=clock)
    evaluate = runner._validator._evaluate_reply

    def slow_validation(*args):
        response = evaluate(*args)
        clock.now = 30
        return response

    monkeypatch.setattr(runner._validator, "_evaluate_reply", slow_validation)
    result = _start(runner, _FACT)
    assert result.terminal and result.reason == "operation_deadline_before_handoff"
    assert result.wire_sends == 1 and result.remaining_units == ("u0",) and not result.deliveries


def test_local_validation_crossing_active_window_is_resumed_without_resending(monkeypatch):
    clock = _Clock()
    fact = _propose("fact_claim", _FACT, _fact_payload())
    runner = _recovery(_Script(_response(body=_body(fact))), clock=clock)
    evaluate = runner._validator._evaluate_reply

    def slow_validation(*args):
        response = evaluate(*args)
        clock.now = 8
        return response

    monkeypatch.setattr(runner._validator, "_evaluate_reply", slow_validation)
    result = _start(runner, _FACT)
    assert result.status == "deferred" and result.reason == "active_window_elapsed_before_handoff"
    assert result.wire_sends == 1 and not result.deliveries
    resumed = runner.resume(result.handle, caller=_READ)
    assert resumed.status == "complete" and resumed.wire_sends == 1 and len(resumed.deliveries) == 1
