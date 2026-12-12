"""Content-minimal, pseudonymized shadow evaluation and P-09/P-14 sink controls."""

from __future__ import annotations

import hmac
import threading
from collections import Counter
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from math import isfinite
from types import MappingProxyType
from typing import Literal, Protocol

from memory_service.core.admission.contracts import (
    CandidateAdmission,
    Disposition,
    HistoryAction,
)
from memory_service.core.admission.rubric import (
    RubricAssessment,
    RubricOutcome,
    ShadowAction,
)
from memory_service.core.contracts import CallerContext
from memory_service.core.entity_resolution.models import ScopedGraph
from memory_service.core.record_schemas import RecordType

SHADOW_ADMISSION_POLICY_VERSION = "m9-shadow-admission.v1"
SHADOW_SINK_PURPOSE = "memory-write-admission-shadow-telemetry"
MAX_SHADOW_SWEEP_INTERVAL_SECONDS = 300.0


def _require_aware_datetime(value: datetime, label: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{label} must be a timezone-aware datetime")
    return value


@dataclass(frozen=True)
class PseudonymKeyRing:
    """Injected key ring for scope-bound HMAC pseudonymization across rotations.

    Keys are never hardcoded, never stored in ShadowEvaluation or ShadowLogSink,
    and hidden from repr. Prior keys remain in the ring until records written
    under them expire or are purged under P-09.
    """

    active_key_id: str
    keys: Mapping[str, bytes] = field(repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.active_key_id, str) or not self.active_key_id.strip():
            raise ValueError("active_key_id must be a non-empty string")
        copied = dict(self.keys)
        if not copied or self.active_key_id not in copied:
            raise ValueError("active_key_id must exist in keys")
        for key_id, raw in copied.items():
            if not isinstance(key_id, str) or not key_id.strip():
                raise ValueError("every pseudonym key_id must be a non-empty string")
            if not isinstance(raw, bytes) or len(raw) < 32:
                raise ValueError("every pseudonym key must be at least 32 random bytes")
        object.__setattr__(self, "keys", MappingProxyType(copied))


class ShadowPseudonymizer(Protocol):
    """Scope-bound pseudonymizer for P-14 shadow telemetry."""

    @property
    def active_key_id(self) -> str: ...

    def scope_ref(self, scope_id: str) -> str: ...

    def scoped_ref(self, scope_id: str, label: str, value: str) -> str: ...

    def all_scope_refs(self, scope_id: str) -> tuple[tuple[str, str], ...]: ...

    def all_source_refs(self, scope_id: str, source_id: str) -> tuple[tuple[str, str], ...]: ...


class HmacShadowPseudonymizer:
    """Length-prefixed, scope-bound HMAC-SHA256 pseudonymizer supporting rotation."""

    def __init__(self, key_ring: PseudonymKeyRing) -> None:
        if not isinstance(key_ring, PseudonymKeyRing):
            raise TypeError("key_ring must be a PseudonymKeyRing")
        self._ring = key_ring

    @property
    def active_key_id(self) -> str:
        return self._ring.active_key_id

    def scope_ref(self, scope_id: str) -> str:
        return self._derive_scope(self._ring.keys[self._ring.active_key_id], scope_id)

    def scoped_ref(self, scope_id: str, label: str, value: str) -> str:
        return self._derive_scoped(
            self._ring.keys[self._ring.active_key_id], scope_id, label, value
        )

    def all_scope_refs(self, scope_id: str) -> tuple[tuple[str, str], ...]:
        return tuple(
            (key_id, self._derive_scope(key, scope_id))
            for key_id, key in sorted(self._ring.keys.items())
        )

    def all_source_refs(self, scope_id: str, source_id: str) -> tuple[tuple[str, str], ...]:
        return tuple(
            (key_id, self._derive_scoped(key, scope_id, "source", source_id))
            for key_id, key in sorted(self._ring.keys.items())
        )

    @staticmethod
    def _derive_scope(key: bytes, scope_id: str) -> str:
        msg = f"v1|l:5:scope|v:{len(scope_id)}:{scope_id}".encode()
        return hmac.new(key, msg, sha256).hexdigest()

    @staticmethod
    def _derive_scoped(key: bytes, scope_id: str, label: str, value: str) -> str:
        msg = (
            f"v1|s:{len(scope_id)}:{scope_id}|l:{len(label)}:{label}|v:{len(value)}:{value}"
        ).encode()
        return hmac.new(key, msg, sha256).hexdigest()


@dataclass(frozen=True)
class ShadowRetentionPolicy:
    """Trusted-configuration P-09/P-14 shadow telemetry retention policy.

    Has no default instance and no default TTL. `policy_approval_reference` is
    audit metadata (a reference label, not cryptographic proof of approval); the
    policy object itself must come from trusted configuration.
    """

    policy_version: str
    policy_approval_reference: str
    ttl_days: int
    retention_class: Literal["p09_shadow_telemetry"] = "p09_shadow_telemetry"

    def __post_init__(self) -> None:
        if not isinstance(self.policy_version, str) or not self.policy_version.strip():
            raise ValueError("retention policy_version must be a non-empty string")
        if (
            not isinstance(self.policy_approval_reference, str)
            or not self.policy_approval_reference.strip()
        ):
            raise ValueError("policy_approval_reference must be a non-empty string")
        if type(self.ttl_days) is not int or self.ttl_days < 1:
            raise ValueError("ttl_days must be a positive integer")
        if self.retention_class != "p09_shadow_telemetry":
            raise ValueError("retention_class must be 'p09_shadow_telemetry'")


@dataclass(frozen=True)
class ShadowSinkAuthorization:
    """P-10.1 / P-14 recipient and purpose authorization result for a shadow sink."""

    authorized: bool
    purpose: str
    sink_id: str
    scope_id: str
    grant_epoch: str
    policy_version: str
    reason: str = "authorized"
    expires_at_utc: datetime | None = None

    def __post_init__(self) -> None:
        if self.expires_at_utc is not None:
            _require_aware_datetime(self.expires_at_utc, "expires_at_utc")


class AuthorizeShadowSink(Protocol):
    """P-10.1 / P-14 recipient and purpose check before emitting to a shadow sink."""

    def __call__(
        self,
        caller: CallerContext,
        target: ScopedGraph,
        purpose: str,
        sink_id: str,
        *,
        timeout: float,
    ) -> ShadowSinkAuthorization | None: ...


@dataclass(frozen=True)
class ShadowCandidateComparison:
    """Content-minimal, pseudonymized active-vs-shadow comparison for one candidate."""

    extraction_ref: str
    candidate_ref: str | None
    record_type: RecordType | None
    active_disposition: Disposition
    active_history_action: HistoryAction | None
    active_reason: str
    shadow_outcome: RubricOutcome
    shadow_action: ShadowAction
    preserved_history_action: HistoryAction | None
    shadow_reason_codes: tuple[str, ...]
    agrees_with_active: bool
    disagreement_kind: str | None
    assessment: RubricAssessment


@dataclass(frozen=True)
class ShadowSummaryCounts:
    """Aggregate shadow metrics including per-family downgrade/omission tracking."""

    total_candidates: int = 0
    scored_candidates: int = 0
    agreements: int = 0
    disagreements: int = 0
    disagreements_by_kind: tuple[tuple[str, int], ...] = ()
    shadow_outcomes_by_type: tuple[tuple[str, str, int], ...] = ()
    downgrades_by_type: tuple[tuple[str, str, int], ...] = ()
    deferred_budget_count: int = 0


@dataclass(frozen=True)
class ShadowEvaluation:
    """Content-minimal, pseudonymized Stage 2 shadow evaluation result."""

    shadow_policy_version: str
    rubric_policy_version: str
    pseudonym_key_id: str
    scope_ref: str
    graph_ref: str
    source_ref: str | None
    source_digest_ref: str | None
    recorded_at_utc: datetime
    expires_at_utc: datetime | None
    retention_policy_version: str | None
    retention_approval_reference: str | None
    retention_ttl_days: int | None
    retention_class: Literal["p09_shadow_telemetry"] = "p09_shadow_telemetry"
    content_captured: Literal[False] = False
    stage1_hold_reason: str | None = None
    comparisons: tuple[ShadowCandidateComparison, ...] = ()
    summary_counts: ShadowSummaryCounts = field(default_factory=ShadowSummaryCounts)
    elapsed_ms: float = 0.0
    sink_authorized: bool = False
    sink_emitted: bool = False
    sink_denied_reason: str | None = None
    sink_error_occurred: bool = False
    shadow_error_code: Literal["shadow_evaluation_error"] | None = None

    def __post_init__(self) -> None:
        _require_aware_datetime(self.recorded_at_utc, "recorded_at_utc")
        if self.expires_at_utc is not None:
            _require_aware_datetime(self.expires_at_utc, "expires_at_utc")


@dataclass(frozen=True)
class ShadowSinkAggregateReport:
    """Aggregate-only summary captured before closing an ephemeral shadow sink."""

    sink_id: str
    retained_evaluations: int
    summary: ShadowSummaryCounts
    expired_purged_count: int
    scope_purged_count: int
    source_purged_count: int
    closed_cleared_count: int


class ShadowLogSink(Protocol):
    """P-14 / P-09 retention-controlled shadow telemetry sink."""

    @property
    def sink_id(self) -> str: ...

    def record(self, evaluation: ShadowEvaluation) -> None: ...

    def purge_expired(self, now: datetime | None = None) -> int: ...

    def purge_for_scope(self, scope_refs: Collection[tuple[str, str]], *, reason: str) -> int: ...

    def purge_for_source(
        self,
        scope_refs: Collection[tuple[str, str]],
        source_refs: Collection[tuple[str, str]],
        *,
        reason: str,
    ) -> int: ...


class InMemoryShadowLogSink:
    """Ephemeral, process-local prototype shadow sink with mandatory idle sweeper.

    Not a durable production telemetry store. Requires a positive finite
    `sweep_interval_seconds <= max_sweep_interval_seconds` from trusted
    configuration so expired entries are actively purged even while idle.
    Callers should capture aggregate measurements via `aggregate_summary()`
    before `close()` / context exit clears retained entries.
    """

    def __init__(
        self,
        sink_id: str,
        *,
        sweep_interval_seconds: float,
        max_sweep_interval_seconds: float = MAX_SHADOW_SWEEP_INTERVAL_SECONDS,
        utcnow: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if not isinstance(sink_id, str) or not sink_id.strip():
            raise ValueError("sink_id must be a non-empty string")
        if (
            isinstance(max_sweep_interval_seconds, bool)
            or not isinstance(max_sweep_interval_seconds, (int, float))
            or not isfinite(max_sweep_interval_seconds)
            or float(max_sweep_interval_seconds) <= 0.0
        ):
            raise ValueError("max_sweep_interval_seconds must be a positive finite float")
        if (
            isinstance(sweep_interval_seconds, bool)
            or not isinstance(sweep_interval_seconds, (int, float))
            or not isfinite(sweep_interval_seconds)
            or float(sweep_interval_seconds) <= 0.0
            or float(sweep_interval_seconds) > float(max_sweep_interval_seconds)
        ):
            raise ValueError("sweep_interval_seconds must be in (0, max_sweep_interval_seconds]")
        self._sink_id = sink_id
        self._sweep_interval = float(sweep_interval_seconds)
        self._utcnow = utcnow
        self._lock = threading.RLock()
        self._sweep_cond = threading.Condition(self._lock)
        self._sweep_cycles = 0
        self._entries: list[ShadowEvaluation] = []
        self._closed = False
        self._expired_purged = 0
        self._scope_purged = 0
        self._source_purged = 0
        self._closed_cleared = 0
        self._stop_event = threading.Event()
        self._sweeper = threading.Thread(
            target=self._sweep_loop,
            name=f"shadow-sink-sweeper-{sink_id}",
            daemon=True,
        )
        self._sweeper.start()

    @property
    def sink_id(self) -> str:
        return self._sink_id

    @property
    def sweep_interval_seconds(self) -> float:
        return self._sweep_interval

    @property
    def expired_purged_count(self) -> int:
        with self._lock:
            return self._expired_purged

    @property
    def scope_purged_count(self) -> int:
        with self._lock:
            return self._scope_purged

    @property
    def source_purged_count(self) -> int:
        with self._lock:
            return self._source_purged

    @property
    def closed_cleared_count(self) -> int:
        with self._lock:
            return self._closed_cleared

    @property
    def sweep_cycles(self) -> int:
        with self._lock:
            return self._sweep_cycles

    def wait_for_sweep_cycles(
        self,
        min_cycles: int = 1,
        *,
        after_cycle: int = 0,
        timeout: float,
    ) -> int:
        """Deterministically wait for at least `min_cycles` sweeps after `after_cycle`."""
        if type(min_cycles) is not int or min_cycles < 1:
            raise ValueError("min_cycles must be a positive integer")
        if type(after_cycle) is not int or after_cycle < 0:
            raise ValueError("after_cycle must be a non-negative integer")
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not isfinite(timeout)
            or float(timeout) <= 0.0
        ):
            raise ValueError("timeout must be a positive finite float")
        target = after_cycle + min_cycles
        with self._sweep_cond:
            self._sweep_cond.wait_for(
                lambda: self._closed or self._sweep_cycles >= target,
                timeout=float(timeout),
            )
            return self._sweep_cycles

    def __enter__(self) -> InMemoryShadowLogSink:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def close(self) -> None:
        self._stop_event.set()
        with self._sweep_cond:
            if not self._closed:
                self._closed = True
                self._closed_cleared += len(self._entries)
                self._entries.clear()
            self._sweep_cond.notify_all()
        if self._sweeper.is_alive() and threading.current_thread() is not self._sweeper:
            self._sweeper.join(timeout=max(1.0, self._sweep_interval * 2.0))

    def record(self, evaluation: ShadowEvaluation) -> None:
        if evaluation.expires_at_utc is None:
            raise ValueError("shadow evaluation must carry an explicit expires_at_utc")
        _require_aware_datetime(evaluation.expires_at_utc, "expires_at_utc")
        with self._lock:
            if self._closed:
                raise RuntimeError("shadow_sink_closed")
            now = _require_aware_datetime(self._utcnow(), "now")
            self._purge_expired_locked(now)
            if evaluation.expires_at_utc <= now:
                self._expired_purged += 1
                return
            self._entries.append(evaluation)

    def records(self) -> tuple[ShadowEvaluation, ...]:
        with self._lock:
            self._purge_expired_locked(_require_aware_datetime(self._utcnow(), "now"))
            return tuple(self._entries)

    def count(self) -> int:
        with self._lock:
            self._purge_expired_locked(_require_aware_datetime(self._utcnow(), "now"))
            return len(self._entries)

    def raw_entry_count_without_sweep(self) -> int:
        """Inspect retained count without triggering a read-side sweep (for idle-sweep tests)."""
        with self._lock:
            return len(self._entries)

    def purge_expired(self, now: datetime | None = None) -> int:
        check_now = _require_aware_datetime(self._utcnow() if now is None else now, "now")
        with self._lock:
            return self._purge_expired_locked(check_now)

    def purge_for_scope(self, scope_refs: Collection[tuple[str, str]], *, reason: str) -> int:
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("purge reason must be a non-empty string")
        targets = set(scope_refs)
        with self._lock:
            before = len(self._entries)
            self._entries = [
                item
                for item in self._entries
                if (item.pseudonym_key_id, item.scope_ref) not in targets
            ]
            removed = before - len(self._entries)
            self._scope_purged += removed
            return removed

    def purge_for_source(
        self,
        scope_refs: Collection[tuple[str, str]],
        source_refs: Collection[tuple[str, str]],
        *,
        reason: str,
    ) -> int:
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("purge reason must be a non-empty string")
        scope_set = set(scope_refs)
        source_set = set(source_refs)
        with self._lock:
            before = len(self._entries)
            self._entries = [
                item
                for item in self._entries
                if not (
                    (item.pseudonym_key_id, item.scope_ref) in scope_set
                    and item.source_ref is not None
                    and (item.pseudonym_key_id, item.source_ref) in source_set
                )
            ]
            removed = before - len(self._entries)
            self._source_purged += removed
            return removed

    def aggregate_summary(self) -> ShadowSinkAggregateReport:
        """Capture aggregate-only metrics before `close()` without exporting per-candidate rows."""
        with self._lock:
            self._purge_expired_locked(_require_aware_datetime(self._utcnow(), "now"))
            all_comparisons = tuple(comp for entry in self._entries for comp in entry.comparisons)
            return ShadowSinkAggregateReport(
                sink_id=self._sink_id,
                retained_evaluations=len(self._entries),
                summary=summarize_comparisons(all_comparisons),
                expired_purged_count=self._expired_purged,
                scope_purged_count=self._scope_purged,
                source_purged_count=self._source_purged,
                closed_cleared_count=self._closed_cleared,
            )

    def _purge_expired_locked(self, now: datetime) -> int:
        before = len(self._entries)
        self._entries = [
            item
            for item in self._entries
            if item.expires_at_utc is not None and item.expires_at_utc > now
        ]
        removed = before - len(self._entries)
        self._expired_purged += removed
        return removed

    def _sweep_loop(self) -> None:
        while not self._stop_event.wait(self._sweep_interval):
            with self._sweep_cond:
                if self._closed:
                    return
                try:
                    now = _require_aware_datetime(self._utcnow(), "now")
                    self._purge_expired_locked(now)
                except Exception:
                    continue
                self._sweep_cycles += 1
                self._sweep_cond.notify_all()


def build_candidate_comparison(
    candidate: CandidateAdmission,
    assessment: RubricAssessment,
) -> ShadowCandidateComparison:
    """Compare one Stage 1 candidate decision against its Stage 2 shadow assessment."""
    active_action = candidate.history.action if candidate.history is not None else None
    agrees, disagreement_kind = _compare_active_and_shadow(
        candidate.disposition,
        active_action,
        assessment.outcome,
        assessment.shadow_action,
        assessment.preserved_history_action,
    )
    return ShadowCandidateComparison(
        extraction_ref=assessment.extraction_ref,
        candidate_ref=assessment.candidate_ref,
        record_type=assessment.record_type,
        active_disposition=candidate.disposition,
        active_history_action=active_action,
        active_reason=candidate.reason,
        shadow_outcome=assessment.outcome,
        shadow_action=assessment.shadow_action,
        preserved_history_action=assessment.preserved_history_action,
        shadow_reason_codes=assessment.reason_codes,
        agrees_with_active=agrees,
        disagreement_kind=disagreement_kind,
        assessment=assessment,
    )


def summarize_comparisons(
    comparisons: Collection[ShadowCandidateComparison],
) -> ShadowSummaryCounts:
    total = len(comparisons)
    scored = sum(1 for item in comparisons if item.assessment.deterministic_score is not None)
    agreements = sum(1 for item in comparisons if item.agrees_with_active)
    disagreements = total - agreements
    disagree_counter: Counter[str] = Counter()
    outcome_counter: Counter[tuple[str, str]] = Counter()
    downgrade_counter: Counter[tuple[str, str]] = Counter()
    deferred_budget = 0
    for item in comparisons:
        rtype = item.record_type.value if item.record_type is not None else "unknown"
        outcome_counter[(rtype, item.shadow_outcome)] += 1
        if item.disagreement_kind is not None:
            disagree_counter[item.disagreement_kind] += 1
        if item.active_disposition == "eligible" and item.shadow_outcome in {
            "hold",
            "source_only",
        }:
            downgrade_counter[(rtype, item.shadow_outcome)] += 1
        if "deferred_budget" in item.shadow_reason_codes:
            deferred_budget += 1
    return ShadowSummaryCounts(
        total_candidates=total,
        scored_candidates=scored,
        agreements=agreements,
        disagreements=disagreements,
        disagreements_by_kind=tuple(sorted(disagree_counter.items())),
        shadow_outcomes_by_type=tuple(
            sorted((rtype, out, cnt) for (rtype, out), cnt in outcome_counter.items())
        ),
        downgrades_by_type=tuple(
            sorted((rtype, out, cnt) for (rtype, out), cnt in downgrade_counter.items())
        ),
        deferred_budget_count=deferred_budget,
    )


def compute_expiration(
    recorded_at_utc: datetime,
    retention_policy: ShadowRetentionPolicy | None,
) -> datetime | None:
    if retention_policy is None:
        return None
    _require_aware_datetime(recorded_at_utc, "recorded_at_utc")
    return recorded_at_utc + timedelta(days=retention_policy.ttl_days)


def _compare_active_and_shadow(
    active_disposition: Disposition,
    active_action: HistoryAction | None,
    shadow_outcome: RubricOutcome,
    shadow_action: ShadowAction,
    preserved_history_action: HistoryAction | None,
) -> tuple[bool, str | None]:
    if active_disposition == "hold":
        if shadow_outcome == "hold":
            return True, None
        return False, f"active_hold_vs_shadow_{shadow_outcome}"
    if active_disposition == "source_only":
        if shadow_outcome == "source_only":
            return True, None
        return False, f"active_source_only_vs_shadow_{shadow_outcome}"

    if active_action == "link_evidence":
        if shadow_outcome == "link_evidence" and preserved_history_action == "link_evidence":
            return True, None
        return False, f"active_link_vs_shadow_{shadow_outcome}"

    expected_shadow_action = {
        None: "promote_new",
        "new_record": "promote_new",
        "update_prior": "promote_update_prior",
        "extend_prior": "promote_extend_prior",
        "historical_record": "promote_historical",
        "disputed_record": "preserve_disputed",
    }.get(active_action)

    if (
        shadow_outcome == "promote"
        and shadow_action == expected_shadow_action
        and preserved_history_action == active_action
    ):
        return True, None
    active_label = active_action if active_action is not None else "promote"
    return False, f"active_{active_label}_vs_shadow_{shadow_outcome}"
