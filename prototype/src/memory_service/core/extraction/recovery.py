"""In-process offline extraction with bounded retries and resumable work manifests."""

from __future__ import annotations

import json
import random
from collections import deque
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
from threading import Event, Lock
from time import monotonic
from typing import Literal

from memory_service.core.contracts import CallerContext, Operation
from memory_service.core.extraction.adapter import (
    AdapterReply,
    ExtractionRequest,
    ExtractionUnit,
    ExtractionVersions,
    FinishStatus,
)
from memory_service.core.extraction.evidence import EvidenceVerification, VerifiedText
from memory_service.core.extraction.provider_policy import (
    CallCharge,
    CallContext,
    FailureDecision,
    OfflineProvider,
    OperationBudget,
    ProviderGate,
    ProviderReply,
    RecoveryLimits,
    RouteWait,
    TransportContractError,
    TransportStopped,
    classify,
    retry_delay,
)
from memory_service.core.extraction.service import (
    CandidateOutcome,
    ExtractionReport,
    ExtractionService,
)
from memory_service.core.neo4j_storage import stable_application_id
from memory_service.core.source_intake import IntakeDeniedError

# Only ordinary syntax/envelope errors from a complete, compatible response may be repaired.
_REPAIRABLE = {"invalid_json_response", "invalid_response_envelope"}
_ROUTE_LOCK = Lock()
_REGISTERED_ROUTES: dict[str, OfflineExtractionRecovery] = {}
_MAX_REGISTERED_ROUTES = 128
_FINISHED_WORK = {"eligible", "work_empty", "source_only"}

SourceCoverage = Literal["incomplete", "complete", "complete_empty"]


@dataclass(frozen=True)
class RecoveryClock:
    monotonic: Callable[[], float] = monotonic
    utcnow: Callable[[], datetime] = lambda: datetime.now(UTC)
    wait: Callable[[Event, float], bool] = Event.wait


@dataclass(frozen=True)
class RecoveryHandle:
    operation_id: str
    source_id: str
    scope_id: str
    source_digest: str
    parser_run_id: str
    versions: ExtractionVersions
    parser_contract: tuple[str, str, str]
    evidence_manifest: tuple[tuple[str, str | None], ...]
    evidence_status: str


@dataclass(frozen=True)
class Attempt:
    attempt_id: str
    work_id: str
    phase: str
    sent: bool
    outcome: str
    elapsed_seconds: float
    reserved: CallCharge
    charged: CallCharge
    usage_known: bool


@dataclass(frozen=True)
class WorkResult:
    work_id: str
    unit_ids: tuple[str, ...]
    outcome: str
    report: ExtractionReport | None = field(default=None, repr=False)


@dataclass(frozen=True)
class Handoff:
    delivery_id: str
    candidate: CandidateOutcome = field(repr=False)


@dataclass(frozen=True)
class RecoveryResult:
    handle: RecoveryHandle
    status: str
    reason: str
    next_attempt_at: datetime | None = None
    attempts: tuple[Attempt, ...] = ()
    results: tuple[WorkResult, ...] = ()
    newly_eligible: tuple[Handoff, ...] = ()
    remaining_units: tuple[str, ...] = ()
    unverified_source_coverage: bool = False
    terminal: bool = False
    deliveries: tuple[Handoff, ...] = ()

    def contains_report(self, report: ExtractionReport) -> bool:
        """Check that this trusted snapshot contains the exact report being consumed."""
        inventory = dict(self.handle.evidence_manifest)
        return any(
            work.report is report and _work_matches_handle(self.handle, work, inventory)
            for work in self.results
        )

    @property
    def source_coverage(self) -> SourceCoverage:
        """Establish semantic coverage for the source, independently of job completion."""
        if (
            not self.terminal
            or self.status != "complete"
            or self.handle.evidence_status != "verified"
            or self.unverified_source_coverage
            or self.remaining_units
        ):
            return "incomplete"
        inventory = dict(self.handle.evidence_manifest)
        if (
            not inventory
            or len(inventory) != len(self.handle.evidence_manifest)
            or None in inventory.values()
        ):
            return "incomplete"
        covered: set[str] = set()
        empty = True
        for work in self.results:
            report = work.report
            if (
                report is None
                or report.status not in {"eligible", "work_empty"}
                or not work.unit_ids
                or not _work_matches_handle(self.handle, work, inventory)
                or covered.intersection(work.unit_ids)
                or (report.status == "work_empty" and report.outcomes)
                or (report.status == "eligible" and not report.eligible)
            ):
                return "incomplete"
            covered.update(work.unit_ids)
            empty = empty and report.status == "work_empty"
        if covered != inventory.keys():
            return "incomplete"
        return "complete_empty" if empty else "complete"

    @property
    def wire_sends(self) -> int:
        return sum(attempt.sent for attempt in self.attempts)

    @property
    def logical_attempts(self) -> int:
        return sum(attempt.phase != "retry" for attempt in self.attempts)

    @property
    def repair_attempts(self) -> int:
        return sum(attempt.phase == "repair" for attempt in self.attempts)


def _work_id(handle: RecoveryHandle, units: tuple[str, ...]) -> str:
    return stable_application_id("m7-work", handle.operation_id, *units)


def _work_matches_handle(
    handle: RecoveryHandle, work: WorkResult, inventory: dict[str, str | None]
) -> bool:
    report = work.report
    if report is None:
        return False
    evidence = report.evidence
    run = evidence.parser_run
    return (
        report.recovery_operation_id == handle.operation_id
        and report.request_id == work.work_id == _work_id(handle, work.unit_ids)
        and report.versions == handle.versions
        and evidence.scope_id == handle.scope_id
        and evidence.source_id == run.source_id == handle.source_id
        and evidence.source_digest.value == handle.source_digest
        and evidence.source_bytes_verified
        and run.run_id == handle.parser_run_id
        and (run.tool_name, run.tool_version, run.configuration_version) == handle.parser_contract
        and tuple(block.unit_id for block in evidence.blocks) == work.unit_ids
        and len(set(work.unit_ids)) == len(work.unit_ids)
        and all(
            block.evidence is not None
            and inventory.get(block.unit_id) == block.evidence.selector_version
            for block in evidence.blocks
        )
    )


@dataclass
class _Work:
    work_id: str
    units: tuple[str, ...]
    phase: str = "initial"
    repair_code: str | None = None
    prepared_report: ExtractionReport | None = field(default=None, repr=False)


@dataclass
class _Operation:
    handle: RecoveryHandle
    report: ExtractionReport = field(repr=False)
    units: dict[str, VerifiedText] = field(repr=False)
    authorization: tuple = field(repr=False)
    started: float
    deadline: float
    budget: OperationBudget = field(repr=False)
    work: deque[_Work]
    attempts: list[Attempt] = field(default_factory=list)
    results: list[WorkResult] = field(default_factory=list)
    deliveries: list[Handoff] = field(default_factory=list)
    retries: dict[str, int] = field(default_factory=dict)
    repaired: set[str] = field(default_factory=set)
    lock: Lock = field(default_factory=Lock, repr=False)
    publication: Lock = field(default_factory=Lock, repr=False)
    cancelled: Event = field(default_factory=Event, repr=False)
    status: str = "pending"
    reason: str = "not_started"
    due: float | None = None
    closed: bool = False


@dataclass(frozen=True)
class _CallResult:
    decision: FailureDecision
    response: ProviderReply | None = field(repr=False)
    delay_hint: float | None = None


def _authorization(caller: CallerContext, scope_id: str) -> tuple:
    if not caller.access.permits(Operation.RECORD_READ, scope_id):
        raise IntakeDeniedError("caller cannot read this recovery scope")
    return caller.principal, caller.access.policy_version, caller.access.grant_epoch


class OfflineExtractionRecovery:
    """One retained, offline recovery coordinator for a configured route and provider gate."""

    def __init__(
        self,
        validator: ExtractionService,
        provider: OfflineProvider,
        gate: ProviderGate,
        *,
        limits: RecoveryLimits | None = None,
        clock: RecoveryClock | None = None,
        jitter: Callable[[], float] = random.random,
        independently_extractable: Callable[[EvidenceVerification], frozenset[str]] | None = None,
    ) -> None:
        if not isinstance(provider, OfflineProvider) or provider.route != gate.route:
            raise ValueError("offline provider and route gate must match")
        self._validator = validator
        self._provider = provider
        self._gate = gate
        self._limits = limits if limits is not None else RecoveryLimits()
        self._clock = clock if clock is not None else RecoveryClock()
        self._jitter = jitter
        # The deployment has no default independence assertion for Step 1 blocks.
        self._independence = independently_extractable
        self._operations: dict[str, _Operation] = {}
        self._lock = Lock()
        with _ROUTE_LOCK:
            if provider.route in _REGISTERED_ROUTES:
                raise ValueError(
                    "an offline recovery coordinator is already configured for this route"
                )
            if len(_REGISTERED_ROUTES) >= _MAX_REGISTERED_ROUTES:
                raise ValueError("offline recovery route capacity exhausted")
            _REGISTERED_ROUTES[provider.route] = self

    def start(
        self,
        *,
        caller: CallerContext,
        intake_id: str,
        scope_id: str,
        attempt_number: int = 1,
    ) -> RecoveryResult:
        started = self._clock.monotonic()
        auth = _authorization(caller, scope_id)
        verified = self._validator._evidence.verify_accepted_source(
            caller=caller,
            intake_id=intake_id,
            scope_id=scope_id,
            attempt_number=attempt_number,
        )
        return self._start_verified(verified, auth=auth, started=started)

    def _start_verified(
        self,
        verified: EvidenceVerification,
        *,
        auth: tuple,
        started: float,
    ) -> RecoveryResult:
        report, units = self._validator._prepare_verified(verified)
        operation_id = stable_application_id(
            "m7-recovery", report.request_id, self._provider.route, self._provider.version
        )
        handle = RecoveryHandle(
            operation_id,
            verified.source_id,
            verified.scope_id,
            verified.source_digest.value,
            verified.parser_run.run_id,
            report.versions,
            (
                verified.parser_run.tool_name,
                verified.parser_run.tool_version,
                verified.parser_run.configuration_version,
            ),
            tuple(
                (block.unit_id, block.evidence.selector_version if block.evidence else None)
                for block in verified.blocks
            ),
            verified.status,
        )
        report = replace(
            report,
            request_id=operation_id,
            adapter_name=self._provider.route,
            adapter_version=self._provider.version,
            adapter_model="offline-scripted",
            recovery_operation_id=operation_id,
        )
        with self._lock:
            existing = self._operations.get(operation_id)
            if existing is None:
                if len(self._operations) >= self._limits.retained_operations:
                    return RecoveryResult(handle, "pending", "recovery_capacity")
                root = self._work(handle, tuple(units))
                operation = _Operation(
                    handle,
                    report,
                    units,
                    auth,
                    started,
                    started + self._limits.operation_seconds,
                    OperationBudget(self._limits),
                    deque([root]) if units else deque(),
                )
                if not units:
                    operation.closed = True
                    operation.status, operation.reason = report.status, report.reason
                    work_report = replace(report, request_id=root.work_id)
                    operation.results.append(
                        WorkResult(root.work_id, (), report.reason, work_report)
                    )
                self._operations[operation_id] = operation
            else:
                operation = existing
        if existing is not None:
            if auth != operation.authorization:
                raise IntakeDeniedError("recovery authorization no longer matches the operation")
            if operation.handle != handle:
                return RecoveryResult(handle, "pending", "recovery_state_unavailable")
            return self._observe(operation)
        return self._advance(operation, started + self._limits.active_seconds)

    def resume(self, handle: RecoveryHandle, *, caller: CallerContext) -> RecoveryResult:
        operation = self._lookup(handle, caller)
        if operation is None:
            return RecoveryResult(handle, "pending", "recovery_state_unavailable")
        return self._advance(operation, self._clock.monotonic() + self._limits.active_seconds)

    def observe(self, handle: RecoveryHandle, *, caller: CallerContext) -> RecoveryResult:
        """Read the current handoff without dispatching provider work."""
        expiry = caller.principal.delegation_expires_at if caller.principal else None
        if expiry is not None and expiry <= self._clock.utcnow():
            raise IntakeDeniedError("recovery observation delegation expired")
        operation = self._lookup(handle, caller)
        if operation is None:
            return RecoveryResult(handle, "pending", "recovery_state_unavailable")
        return self._observe(operation)

    def cancel(self, handle: RecoveryHandle, *, caller: CallerContext) -> RecoveryResult:
        operation = self._lookup(handle, caller)
        if operation is None:
            return RecoveryResult(handle, "pending", "recovery_state_unavailable")
        with operation.publication:
            operation.cancelled.set()
        return self._advance(operation, self._clock.monotonic() + self._limits.active_seconds)

    def _lookup(self, handle: RecoveryHandle, caller: CallerContext) -> _Operation | None:
        auth = _authorization(caller, handle.scope_id)
        with self._lock:
            operation = self._operations.get(handle.operation_id)
        if operation is None or operation.handle != handle:
            return None
        if auth != operation.authorization:
            raise IntakeDeniedError("recovery authorization no longer matches the operation")
        return operation

    def _observe(self, operation: _Operation) -> RecoveryResult:
        if not operation.lock.acquire(blocking=False):
            return RecoveryResult(operation.handle, "busy", "operation_in_progress")
        try:
            return self._snapshot(operation, ())
        finally:
            operation.lock.release()

    def _advance(self, operation: _Operation, active_until: float) -> RecoveryResult:
        if not operation.lock.acquire(blocking=False):
            return RecoveryResult(operation.handle, "busy", "operation_in_progress")
        try:
            first_delivery = len(operation.deliveries)
            if not operation.closed:
                try:
                    self._drive(operation, min(active_until, operation.deadline))
                except BaseException:
                    self._stop(operation, "pending", "interrupted_operation_requires_review")
                    raise
            return self._snapshot(operation, tuple(operation.deliveries[first_delivery:]))
        finally:
            operation.lock.release()

    def _drive(self, operation: _Operation, active_until: float) -> None:
        if not self._provider.schema_compatible:
            self._stop(operation, "pending", "incompatible_adapter_schema")
            return
        while operation.work:
            now = self._clock.monotonic()
            if operation.cancelled.is_set():
                self._stop(operation, "cancelled", "operation_cancelled")
                return
            work = operation.work[0]
            if now >= operation.deadline:
                self._stop(operation, "pending", "operation_deadline")
                return
            if operation.due is not None and now < operation.due:
                return
            if work.prepared_report is not None:
                operation.due = None
                self._publish_validated(operation, work, work.prepared_report, active_until)
                if operation.closed or operation.status == "deferred":
                    return
                continue
            if now + self._limits.call_seconds > operation.deadline:
                self._stop(operation, "pending", "operation_deadline")
                return
            if now + self._limits.call_seconds > active_until:
                self._defer(operation, now, "active_window_elapsed")
                return

            request = self._request(operation, work)
            text_bytes = sum(len(unit.text.encode("utf-8")) for unit in request.units)
            if text_bytes > request.limits.input_bytes:
                self._split_or_hold(operation, work, "adapter_input_byte_limit")
                continue
            reserved = operation.budget.estimate(self._input_size(request, work.repair_code))
            limit = operation.budget.limit(reserved)
            if limit:
                self._stop(operation, "pending", limit)
                return
            now = self._clock.monotonic()
            if now + self._limits.call_seconds > active_until:
                self._defer(operation, now, "active_window_elapsed")
                return
            permit = self._gate.acquire(now, retry=work.phase != "initial")
            if isinstance(permit, RouteWait):
                self._defer(operation, permit.until, permit.reason)
                return

            operation.due = None
            availability, quarantine, cooldown = "neutral", False, None
            try:
                call, availability, quarantine = self._dispatch(
                    operation, work, request, reserved, now
                )
                current = self._clock.monotonic()
                if call.delay_hint is not None and call.decision.reason == "temporary_rate_limit":
                    cooldown = current + call.delay_hint
            finally:
                self._gate.finish(
                    permit,
                    self._clock.monotonic(),
                    availability=availability,
                    cooldown=cooldown,
                    quarantine=quarantine,
                )
            self._apply(operation, work, call, current, active_until)
            if operation.closed or operation.status == "deferred":
                return
        self._finish(operation)

    def _dispatch(
        self,
        operation: _Operation,
        work: _Work,
        request: ExtractionRequest,
        reserved: CallCharge,
        now: float,
    ) -> tuple[_CallResult, str, bool]:
        operation.budget.reserve(reserved)
        if work.phase == "retry":
            for unit in work.units:
                operation.retries[unit] = operation.retries.get(unit, 0) + 1
        if work.phase == "repair":
            operation.repaired.update(work.units)
        context = CallContext(
            deadline=now + self._limits.call_seconds,
            max_output_tokens=reserved.output_tokens,
            now=self._clock.monotonic,
            cancelled=operation.cancelled,
            repair_code=work.repair_code,
        )
        response, contract_error, interrupted = None, False, False
        try:
            response = self._provider.script(request, context)
            if (
                not isinstance(response, ProviderReply)
                or not isinstance(response.reply, AdapterReply)
                or not isinstance(response.reply.finish, FinishStatus)
                or (response.reply.body is not None and not isinstance(response.reply.body, bytes))
            ):
                response = None
                contract_error = True
        except TransportContractError:
            contract_error = True
        except TransportStopped:
            pass
        except (KeyboardInterrupt, SystemExit):
            interrupted = True
        except Exception:
            # Script/provider exception messages are deliberately excluded from diagnostics.
            pass
        finally:
            sent, duplicate = context.close()
        elapsed = max(0.0, self._clock.monotonic() - now)
        adapter_reply = response.reply if response else None
        if adapter_reply is not None and (
            type(adapter_reply.transport_retries) is not int or adapter_reply.transport_retries != 0
        ):
            contract_error = True
        if contract_error or duplicate:
            decision = FailureDecision("terminal", "transport_contract_violation")
        elif interrupted or operation.cancelled.is_set():
            decision = FailureDecision(
                "cancelled", "cancelled_after_send" if sent else "operation_cancelled"
            )
        elif elapsed >= self._limits.call_seconds:
            decision = FailureDecision(
                "hold" if sent else "retry",
                "unknown_after_send" if sent else "timeout_before_send",
                True,
            )
        elif sent and response is None:
            decision = FailureDecision("hold", "unknown_after_send", True)
        else:
            decision = classify(response, sent=sent)
        trusted_reply = adapter_reply
        if contract_error or duplicate or decision.kind in {"hold", "cancelled"}:
            trusted_reply = None
        charged, known, breach = operation.budget.settle(reserved, sent=sent, reply=trusted_reply)
        if breach:
            decision = FailureDecision("terminal", "provider_reservation_breach")
        attempt_id = stable_application_id(
            "m7-attempt", operation.handle.operation_id, str(operation.budget.dispatches)
        )
        operation.attempts.append(
            Attempt(
                attempt_id,
                work.work_id,
                work.phase,
                sent,
                decision.reason,
                elapsed,
                reserved,
                charged,
                known,
            )
        )
        availability = (
            "unavailable"
            if decision.unavailable
            else ("healthy" if decision.kind == "validate" else "neutral")
        )
        hint = retry_delay(response.retry_after, self._clock.utcnow()) if response else None
        return (
            _CallResult(decision, response, hint),
            availability,
            contract_error or duplicate or breach,
        )

    def _apply(
        self,
        operation: _Operation,
        work: _Work,
        call: _CallResult,
        now: float,
        active_until: float,
    ) -> None:
        decision = call.decision
        if decision.kind == "validate":
            assert call.response is not None
            if call.response.completed_unit_ids != work.units:
                operation.attempts[-1] = replace(
                    operation.attempts[-1], outcome="incomplete_unit_manifest"
                )
                self._finish_work(operation, work, "incomplete_unit_manifest")
                return
            report = self._validate(operation, work, call.response)
            operation.attempts[-1] = replace(operation.attempts[-1], outcome=report.reason)
            self._publish_validated(operation, work, report, active_until)
        elif (
            decision.kind == "retry"
            and work.phase != "repair"
            and all(
                operation.retries.get(unit, 0) < self._limits.retries_per_unit
                for unit in work.units
            )
        ):
            number = max(operation.retries.get(unit, 0) for unit in work.units)
            maximum = min(
                self._limits.max_backoff_seconds,
                self._limits.backoff_seconds * (2 ** min(number, 30)),
            )
            delay = (
                call.delay_hint
                if call.delay_hint is not None
                else maximum * max(0.0, min(1.0, self._jitter()))
            )
            work.phase = "retry"
            due = now + delay
            self._defer(operation, due, decision.reason)
            if not operation.closed and due + self._limits.call_seconds <= active_until:
                self._clock.wait(operation.cancelled, delay)
                if operation.cancelled.is_set() or self._clock.monotonic() >= due:
                    operation.status = "pending"
        elif decision.kind == "split" and work.phase != "repair":
            self._split_or_hold(operation, work, decision.reason)
        elif decision.kind == "cancelled":
            self._stop(operation, "cancelled", decision.reason)
        else:
            reason = (
                "transient_retry_exhausted"
                if decision.kind == "retry" and work.phase != "repair"
                else decision.reason
            )
            self._finish_work(operation, work, reason)

    def _publish_validated(
        self,
        operation: _Operation,
        work: _Work,
        report: ExtractionReport,
        active_until: float,
    ) -> None:
        with operation.publication:
            now = self._clock.monotonic()
            if operation.cancelled.is_set():
                self._stop(operation, "cancelled", "cancelled_before_handoff")
                return
            if now >= operation.deadline:
                self._stop(operation, "pending", "operation_deadline_before_handoff")
                return
            if now >= active_until:
                work.prepared_report = report
                operation.due = now
                operation.status, operation.reason = (
                    "deferred",
                    "active_window_elapsed_before_handoff",
                )
                return
            work.prepared_report = None
            if (
                report.structural_repairable
                and report.reason in _REPAIRABLE
                and work.phase != "repair"
                and not operation.repaired.intersection(work.units)
            ):
                work.phase, work.repair_code = "repair", report.reason
                operation.status = "pending"
                return
            self._finish_work(operation, work, report.reason, report)
            for candidate in report.eligible:
                assert candidate.candidate_id is not None
                delivery = stable_application_id("m7-handoff", work.work_id, candidate.candidate_id)
                operation.deliveries.append(Handoff(delivery, candidate))

    def _split_or_hold(self, operation: _Operation, work: _Work, reason: str) -> None:
        independent = (
            self._independence(operation.report.evidence) if self._independence else frozenset()
        )
        if len(work.units) <= 1 or not set(work.units).issubset(independent):
            self._finish_work(operation, work, reason + "_unsplit")
            return
        operation.work.popleft()
        operation.work.extendleft(
            self._work(operation.handle, (key,)) for key in reversed(work.units)
        )
        operation.status = "pending"

    def _validate(
        self, operation: _Operation, work: _Work, response: ProviderReply
    ) -> ExtractionReport:
        verified_blocks = {block.unit_id: block for block in operation.report.evidence.blocks}
        # The narrowed report describes this work item. The parent retains the source inventory.
        evidence = replace(
            operation.report.evidence,
            status="verified",
            blocks=tuple(verified_blocks[key] for key in work.units),
        )
        report = replace(operation.report, request_id=work.work_id, evidence=evidence)
        report = self._validator._evaluate_reply(
            report, response.reply, {key: operation.units[key] for key in work.units}
        )
        if report.status == "complete_empty":
            return replace(report, status="work_empty", reason="no_candidates_in_work")
        return report

    def _request(self, operation: _Operation, work: _Work) -> ExtractionRequest:
        return ExtractionRequest(
            work.work_id,
            tuple(ExtractionUnit(key, operation.units[key].text) for key in work.units),
            operation.handle.versions,
            self._validator._limits,
        )

    @staticmethod
    def _input_size(request: ExtractionRequest, repair_code: str | None) -> int:
        # The scripted transport charges a conservative synthetic token per rendered UTF-8 byte.
        rendered = {
            "request": request.extraction_id,
            "versions": asdict(request.versions),
            "units": [asdict(unit) for unit in request.units],
            "repair": repair_code,
        }
        return len(json.dumps(rendered, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

    @staticmethod
    def _work(handle: RecoveryHandle, units: tuple[str, ...]) -> _Work:
        return _Work(_work_id(handle, units), units)

    def _defer(self, operation: _Operation, due: float, reason: str) -> None:
        if due + self._limits.call_seconds > operation.deadline:
            self._stop(
                operation,
                "pending",
                reason if reason == "route_quarantined" else "operation_deadline",
            )
        else:
            operation.due = due
            operation.status, operation.reason = "deferred", reason

    @staticmethod
    def _finish_work(
        operation: _Operation, work: _Work, reason: str, report: ExtractionReport | None = None
    ) -> None:
        operation.work.popleft()
        operation.results.append(WorkResult(work.work_id, work.units, reason, report))
        operation.status, operation.reason = "pending", reason

    @staticmethod
    def _stop(operation: _Operation, status: str, reason: str) -> None:
        operation.closed = True
        operation.due = None
        completed = any(item.report and item.report.eligible for item in operation.results)
        operation.status = "partial" if status == "pending" and completed else status
        operation.reason = reason

    @staticmethod
    def _completed_units(operation: _Operation) -> set[str]:
        return {
            unit
            for result in operation.results
            if result.report and result.report.status in _FINISHED_WORK
            for unit in result.unit_ids
        }

    def _finish(self, operation: _Operation) -> None:
        covered = self._completed_units(operation)
        complete = (
            operation.report.evidence.status == "verified" and covered == operation.units.keys()
        )
        some_eligible = any(item.report and item.report.eligible for item in operation.results)
        status = "complete" if complete else "partial" if some_eligible or covered else "pending"
        self._stop(operation, status, "all_units_processed" if complete else operation.reason)

    def _snapshot(self, operation: _Operation, handoffs: tuple[Handoff, ...]) -> RecoveryResult:
        due = operation.due
        next_attempt = (
            self._clock.utcnow() + timedelta(seconds=max(0.0, due - self._clock.monotonic()))
            if due is not None
            else None
        )
        covered = self._completed_units(operation)
        return RecoveryResult(
            operation.handle,
            operation.status,
            operation.reason,
            next_attempt,
            tuple(operation.attempts),
            tuple(operation.results),
            handoffs,
            tuple(key for key in operation.units if key not in covered),
            operation.report.evidence.status == "partial",
            operation.closed,
            tuple(operation.deliveries),
        )
