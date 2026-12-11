"""Bounded provider policy for scripted, single-send extraction calls."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from enum import StrEnum
from math import isfinite
from threading import Event, Lock

from memory_service.core.extraction.adapter import AdapterReply, ExtractionRequest, FinishStatus


class ProviderCode(StrEnum):
    RATE_LIMIT = "request_rate_limit"
    SPEND_CAP = "spend_cap"
    AUTHENTICATION = "authentication"
    PERMISSION = "permission"
    INVALID_REQUEST = "invalid_request"
    OVERLOAD = "temporary_overload"
    CONNECTION = "connection_failure"
    CONTEXT_LIMIT = "context_limit"


@dataclass(frozen=True)
class ProviderReply:
    reply: AdapterReply
    http_status: int | None = None
    code: ProviderCode | None = None
    retry_after: str | None = field(default=None, repr=False)
    completed_unit_ids: tuple[str, ...] | None = None


@dataclass(frozen=True)
class RecoveryLimits:
    dispatches: int = 8
    retries_per_unit: int = 2
    input_tokens: int = 16_384
    output_tokens: int = 4_096
    output_tokens_per_call: int = 512
    cost_units: int = 65_536
    # Fixture-only upper rates. A live adapter must supply a reviewed rate/usage policy.
    input_cost: int = 1
    output_cost: int = 2
    call_seconds: float = 3.0
    active_seconds: float = 8.0
    operation_seconds: float = 30.0
    backoff_seconds: float = 0.2
    max_backoff_seconds: float = 2.0
    retained_operations: int = 32

    def __post_init__(self) -> None:
        for value in (
            self.dispatches,
            self.input_tokens,
            self.output_tokens,
            self.output_tokens_per_call,
            self.cost_units,
            self.input_cost,
            self.output_cost,
            self.retained_operations,
        ):
            if type(value) is not int or value < 1:
                raise ValueError("provider limits require positive integer ceilings and rates")
        if type(self.retries_per_unit) is not int or self.retries_per_unit < 0:
            raise ValueError("invalid transient retry limit")
        if (
            not all(
                isfinite(value) and value > 0
                for value in (
                    self.call_seconds,
                    self.active_seconds,
                    self.operation_seconds,
                    self.backoff_seconds,
                    self.max_backoff_seconds,
                )
            )
            or not self.call_seconds <= self.active_seconds <= self.operation_seconds
            or self.backoff_seconds > self.max_backoff_seconds
        ):
            raise ValueError("provider time ceilings must be positive, finite and ordered")


@dataclass(frozen=True)
class CallCharge:
    input_tokens: int
    output_tokens: int
    cost_units: int


class OperationBudget:
    """Reservations mutate only under the owning operation's advancement lock."""

    def __init__(self, limits: RecoveryLimits) -> None:
        self.limits = limits
        self.dispatches = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.cost_units = 0

    def estimate(self, input_tokens: int) -> CallCharge:
        output = self.limits.output_tokens_per_call
        return CallCharge(input_tokens, output, self._cost(input_tokens, output))

    def limit(self, charge: CallCharge) -> str | None:
        if self.dispatches >= self.limits.dispatches:
            return "dispatch_budget_exhausted"
        if self.input_tokens + charge.input_tokens > self.limits.input_tokens:
            return "input_token_budget_exhausted"
        if self.output_tokens + charge.output_tokens > self.limits.output_tokens:
            return "output_token_budget_exhausted"
        if self.cost_units + charge.cost_units > self.limits.cost_units:
            return "cost_budget_exhausted"
        return None

    def reserve(self, charge: CallCharge) -> None:
        self.dispatches += 1
        self.input_tokens += charge.input_tokens
        self.output_tokens += charge.output_tokens
        self.cost_units += charge.cost_units

    def settle(
        self,
        reserved: CallCharge,
        *,
        sent: bool,
        reply: AdapterReply | None,
    ) -> tuple[CallCharge, bool, bool]:
        known = True
        if not sent:
            actual = CallCharge(0, 0, 0)
        else:
            reported_in = reply.input_tokens if reply is not None else None
            reported_out = reply.output_tokens if reply is not None else None
            known_in = type(reported_in) is int and reported_in >= 0
            known_out = type(reported_out) is int and reported_out >= 0
            inputs = reported_in if known_in else reserved.input_tokens
            outputs = reported_out if known_out else reserved.output_tokens
            actual = CallCharge(inputs, outputs, self._cost(inputs, outputs))
            known = known_in and known_out
        self.input_tokens += actual.input_tokens - reserved.input_tokens
        self.output_tokens += actual.output_tokens - reserved.output_tokens
        self.cost_units += actual.cost_units - reserved.cost_units
        breach = (
            actual.input_tokens > reserved.input_tokens
            or actual.output_tokens > reserved.output_tokens
        )
        return actual, known, breach

    def _cost(self, inputs: int, outputs: int) -> int:
        return inputs * self.limits.input_cost + outputs * self.limits.output_cost


class TransportContractError(RuntimeError):
    pass


class TransportStopped(RuntimeError):
    pass


class CallContext:
    """Offline send permit. Closing the permit fences all later sends."""

    def __init__(
        self,
        *,
        deadline: float,
        max_output_tokens: int,
        now: Callable[[], float],
        cancelled: Event,
        repair_code: str | None,
    ) -> None:
        self.deadline = deadline
        self.max_output_tokens = max_output_tokens
        self.repair_code = repair_code
        self._now = now
        self._cancelled = cancelled
        self._lock = Lock()
        self._closed = False
        self._sent = False
        self._violated = False

    def mark_sent(self) -> None:
        with self._lock:
            if self._closed or self._cancelled.is_set() or self._now() >= self.deadline:
                raise TransportStopped
            if self._sent:
                self._violated = True
                raise TransportContractError("only one simulated send is permitted")
            self._sent = True

    def close(self) -> tuple[bool, bool]:
        with self._lock:
            self._closed = True
            return self._sent, self._violated


@dataclass(frozen=True)
class OfflineProvider:
    """Trusted in-process test script with a one-send permit and fixed route identity."""

    route: str
    script: Callable[[ExtractionRequest, CallContext], ProviderReply] = field(repr=False)
    version: str = "offline.v1"
    schema_compatible: bool = True


@dataclass(frozen=True)
class FailureDecision:
    kind: str
    reason: str
    unavailable: bool = False


def classify(reply: ProviderReply | None, *, sent: bool) -> FailureDecision:
    if reply is None:
        return FailureDecision("terminal", "unclassified_transport_error")
    finish, code, status = reply.reply.finish, reply.code, reply.http_status
    if code is not None and not isinstance(code, ProviderCode):
        return FailureDecision("terminal", "unclassified_provider_reply")
    if code in {
        ProviderCode.SPEND_CAP,
        ProviderCode.AUTHENTICATION,
        ProviderCode.PERMISSION,
        ProviderCode.INVALID_REQUEST,
    }:
        return FailureDecision("terminal", code.value)
    if status in (401, 403):
        return FailureDecision("terminal", "provider_access_denied")
    if finish == FinishStatus.REFUSAL:
        return FailureDecision("terminal", "provider_refusal")
    if finish == FinishStatus.TOOL_ONLY:
        return FailureDecision("terminal", "provider_tool_only")
    if finish == FinishStatus.CANCELLED:
        return FailureDecision("cancelled", "provider_cancelled")
    if finish == FinishStatus.TIMEOUT:
        return FailureDecision(
            "hold" if sent else "retry",
            "unknown_after_send" if sent else "timeout_before_send",
            True,
        )
    if code == ProviderCode.CONNECTION and finish == FinishStatus.ERROR and status is None:
        return FailureDecision(
            "hold" if sent else "retry",
            "unknown_after_send" if sent else "connection_before_send",
            True,
        )
    if code == ProviderCode.RATE_LIMIT and status == 429 and finish == FinishStatus.ERROR and sent:
        return FailureDecision("retry", "temporary_rate_limit", True)
    if (
        code == ProviderCode.OVERLOAD
        and status in (502, 503, 504)
        and finish == FinishStatus.ERROR
        and sent
    ):
        return FailureDecision("retry", "temporary_overload", True)
    if (finish == FinishStatus.INCOMPLETE and sent and code is None and status in (200, None)) or (
        code == ProviderCode.CONTEXT_LIMIT
        and status in (400, 413)
        and finish == FinishStatus.ERROR
        and sent
    ):
        return FailureDecision("split", "provider_input_or_output_limit")
    if finish == FinishStatus.COMPLETE and sent and code is None and status in (None, 200):
        return FailureDecision("validate", "provider_complete")
    return FailureDecision("terminal", "unclassified_provider_reply")


def retry_delay(header: str | None, now: datetime) -> float | None:
    if not isinstance(header, str) or not 0 < len(header) <= 128:
        return None
    header = header.strip()
    if header.isascii() and header.isdecimal():
        # Large valid values exceed any reasonable operation deadline. Do not retry early.
        return float(int(header))
    try:
        date = parsedate_to_datetime(header)
        if date.tzinfo is not None:
            return max(0.0, (date.astimezone(UTC) - now).total_seconds())
    except (ValueError, OverflowError, TypeError):
        pass
    return None


@dataclass(frozen=True)
class RoutePermit:
    epoch: int
    probe: bool


@dataclass(frozen=True)
class RouteWait:
    reason: str
    until: float


class ProviderGate:
    """One synchronized process-local capacity and breaker per configured offline route."""

    def __init__(
        self,
        route: str,
        *,
        capacity: int = 2,
        retry_capacity: int = 3,
        retry_window: float = 10.0,
        failure_threshold: int = 3,
        open_seconds: float = 5.0,
    ) -> None:
        if any(
            type(value) is not int or value < 1
            for value in (capacity, retry_capacity, failure_threshold)
        ) or not all(isfinite(value) and value > 0 for value in (retry_window, open_seconds)):
            raise ValueError("invalid route gate policy")
        self.route = route
        self._capacity = capacity
        self._retry_capacity = retry_capacity
        self._retry_window = retry_window
        self._threshold = failure_threshold
        self._open_seconds = open_seconds
        self._lock = Lock()
        self._inflight = 0
        self._epoch = 0
        self._probe = False
        self._failures = 0
        self._open_until: float | None = None
        self._cooldown = 0.0
        self._retry_starts: deque[float] = deque()
        self._disabled = False

    def acquire(self, now: float, *, retry: bool) -> RoutePermit | RouteWait:
        with self._lock:
            if self._disabled:
                return RouteWait("route_quarantined", float("inf"))
            if self._cooldown > now:
                return RouteWait("provider_cooldown", self._cooldown)
            if self._open_until is not None and self._open_until > now:
                return RouteWait("circuit_open", self._open_until)
            if self._probe or self._inflight >= self._capacity:
                return RouteWait("provider_capacity", now + 0.1)
            if retry:
                starts = self._retry_starts
                while starts and starts[0] + self._retry_window <= now:
                    starts.popleft()
                if len(starts) >= self._retry_capacity:
                    return RouteWait("provider_retry_capacity", starts[0] + self._retry_window)
                starts.append(now)
            self._inflight += 1
            self._probe = self._open_until is not None
            return RoutePermit(self._epoch, self._probe)

    def finish(
        self,
        permit: RoutePermit,
        now: float,
        *,
        availability: str,
        cooldown: float | None = None,
        quarantine: bool = False,
    ) -> None:
        with self._lock:
            self._inflight -= 1
            if quarantine:
                self._disabled = True
            if cooldown is not None:
                self._cooldown = max(self._cooldown, cooldown)
            if permit.epoch != self._epoch:
                return
            if permit.probe:
                self._probe = False
                self._failures = 0
                self._epoch += 1
                self._open_until = None if availability == "healthy" else now + self._open_seconds
            elif availability == "healthy":
                self._failures = 0
            elif availability == "unavailable":
                self._failures += 1
                if self._failures >= self._threshold:
                    self._epoch += 1
                    self._open_until = now + self._open_seconds
