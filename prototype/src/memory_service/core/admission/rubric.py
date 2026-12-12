"""Deterministic, provisional, shadow-only value rubric for M9 Step 3.

Stage 2 value scoring runs only on candidates that already passed Stage 1 hard
safety, authorization, evidence, authorship, identity, lifecycle, and history
checks. All weights, priors, and thresholds are provisional, uncalibrated, and
shadow-only until calibrated and evaluated under P-15.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from math import isfinite
from types import MappingProxyType
from typing import Literal, Protocol

from memory_service.core.admission.contracts import (
    CandidateAdmission,
    HistoryAction,
    SourceRole,
)
from memory_service.core.contracts import CallerContext, TimePrecision
from memory_service.core.entity_resolution.mentions import candidate_roles
from memory_service.core.entity_resolution.models import ScopedGraph
from memory_service.core.entity_resolution.resolution import IdentityDecision, IdentityOutcome
from memory_service.core.extraction.service import CandidateOutcome
from memory_service.core.record_schemas import (
    EventPayload,
    FactClaimPayload,
    FactualityDegree,
    GenericRecordPayload,
    GoalOrPlanPayload,
    PlanStatus,
    Polarity,
    PreferencePayload,
    PreferencePersistence,
    RecordType,
    UnknownArgumentValue,
    WorldMode,
)

RUBRIC_POLICY_VERSION = "m9-value-rubric.v1"

AdmissionMode = Literal["hard_gates_only", "shadow"]
RubricOutcome = Literal["promote", "link_evidence", "hold", "source_only"]
ShadowAction = Literal[
    "promote_new",
    "promote_update_prior",
    "promote_extend_prior",
    "promote_historical",
    "preserve_disputed",
    "link_evidence",
    "hold",
    "source_only",
]
AdvisoryStatus = Literal["disabled_step3"]
ExplicitIntentKind = Literal["remember", "pin", "correction", "none"]

_DEFAULT_SOURCE_ROLE_PRIORS: Mapping[SourceRole, float] = MappingProxyType(
    {
        "user": 0.90,
        "imported": 0.70,
        "tool": 0.55,
        "quoted": 0.40,
        "assistant": 0.30,
        "summary": 0.25,
    }
)

_NOVELTY_BY_ACTION: Mapping[HistoryAction, float] = MappingProxyType(
    {
        "new_record": 0.90,
        "update_prior": 0.85,
        "extend_prior": 0.85,
        "historical_record": 0.85,
        "disputed_record": 0.85,
    }
)


def _is_valid_unit_float(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and isfinite(value)
        and 0.0 <= float(value) <= 1.0
    )


def _is_positive_finite_float(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and isfinite(value)
        and float(value) > 0.0
    )


@dataclass(frozen=True)
class ExplicitIntentKey:
    """Exact non-content binding for a shadow-only explicit-intent lookup."""

    scope_id: str
    source_id: str
    source_digest: str
    extraction_id: str
    candidate_id: str


@dataclass(frozen=True)
class ExplicitIntentSignal:
    """Verified non-content explicit remember/pin intent (shadow-only in Step 3)."""

    key: ExplicitIntentKey
    intent_kind: ExplicitIntentKind
    version: str


class ExplicitIntentProvider(Protocol):
    """Read-only authority returning explicit user remember/pin signals (shadow-only)."""

    def __call__(
        self,
        caller: CallerContext,
        target: ScopedGraph,
        key: ExplicitIntentKey,
        *,
        timeout: float,
    ) -> ExplicitIntentSignal | None: ...


@dataclass(frozen=True)
class ValueSignals:
    """Typed, bounded [0.0, 1.0] value signals; missing/inapplicable values stay None.

    `source_role_prior` is an uncalibrated provenance-role prior for shadow
    experiments reflecting who authored or originated a statement, NOT truth
    confidence. `future_utility` remains None in Step 3 (no LLM utility calls).
    """

    durability: float | None = None
    future_utility: float | None = None
    specificity: float | None = None
    novelty: float | None = None
    source_role_prior: float | None = None
    corroboration: float | None = None
    user_intent_and_salience: float | None = None


@dataclass(frozen=True)
class TypeRubricWeights:
    """Provisional, uncalibrated deterministic weights for one record family."""

    durability: float
    specificity: float
    source_role_prior: float
    novelty: float

    def __post_init__(self) -> None:
        for name in ("durability", "specificity", "source_role_prior", "novelty"):
            val = getattr(self, name)
            if not _is_positive_finite_float(val):
                raise ValueError(f"weight {name!r} must be a positive finite number")


_DEFAULT_WEIGHTS_BY_TYPE: Mapping[RecordType, TypeRubricWeights] = MappingProxyType(
    {
        RecordType.FACT_CLAIM: TypeRubricWeights(
            durability=0.35, specificity=0.30, source_role_prior=0.20, novelty=0.15
        ),
        RecordType.EVENT: TypeRubricWeights(
            durability=0.30, specificity=0.35, source_role_prior=0.20, novelty=0.15
        ),
        RecordType.PREFERENCE: TypeRubricWeights(
            durability=0.45, specificity=0.20, source_role_prior=0.20, novelty=0.15
        ),
        RecordType.GOAL_OR_PLAN: TypeRubricWeights(
            durability=0.40, specificity=0.25, source_role_prior=0.20, novelty=0.15
        ),
    }
)


@dataclass(frozen=True)
class RubricPolicy:
    """Provisional, uncalibrated, shadow-only deterministic rubric configuration."""

    policy_version: str = RUBRIC_POLICY_VERSION
    promote_threshold: float = 0.65
    hold_band_low: float = 0.45
    min_signal_coverage: float = 0.60
    explicit_intent_boost: float = 0.15
    source_role_priors: Mapping[SourceRole, float] = field(
        default_factory=lambda: _DEFAULT_SOURCE_ROLE_PRIORS
    )
    weights_by_type: Mapping[RecordType, TypeRubricWeights] = field(
        default_factory=lambda: _DEFAULT_WEIGHTS_BY_TYPE
    )
    protect_historical_records: bool = True
    protect_conflicts_and_disputes: bool = True
    one_time_preference_source_only: bool = True
    non_user_personal_guard: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.policy_version, str) or not self.policy_version.strip():
            raise ValueError("rubric policy_version must be a non-empty string")
        if not _is_valid_unit_float(self.hold_band_low) or not _is_valid_unit_float(
            self.promote_threshold
        ):
            raise ValueError("thresholds must be finite floats in [0.0, 1.0]")
        if self.hold_band_low > self.promote_threshold:
            raise ValueError("hold_band_low cannot exceed promote_threshold")
        if not _is_valid_unit_float(self.min_signal_coverage) or self.min_signal_coverage <= 0.0:
            raise ValueError("min_signal_coverage must be in (0.0, 1.0]")
        if not _is_valid_unit_float(self.explicit_intent_boost) or (
            self.explicit_intent_boost > 0.15
        ):
            raise ValueError("explicit_intent_boost must be in [0.0, 0.15]")
        priors = dict(self.source_role_priors)
        for role, val in priors.items():
            if not _is_valid_unit_float(val):
                raise ValueError(f"source_role_prior for {role!r} must be in [0.0, 1.0]")
        weights = dict(self.weights_by_type)
        required = {
            RecordType.FACT_CLAIM,
            RecordType.EVENT,
            RecordType.PREFERENCE,
            RecordType.GOAL_OR_PLAN,
        }
        if not required.issubset(weights.keys()):
            raise ValueError("weights_by_type must cover FactClaim, Event, Preference, GoalOrPlan")
        object.__setattr__(self, "source_role_priors", MappingProxyType(priors))
        object.__setattr__(self, "weights_by_type", MappingProxyType(weights))


@dataclass(frozen=True)
class ShadowBudget:
    """Deterministic runtime and candidate budget for Stage 2 shadow evaluation."""

    max_shadow_seconds: float = 2.0
    max_candidates_scored: int = 128

    def __post_init__(self) -> None:
        if not _is_positive_finite_float(self.max_shadow_seconds):
            raise ValueError("max_shadow_seconds must be a positive finite float")
        if type(self.max_candidates_scored) is not int or self.max_candidates_scored < 1:
            raise ValueError("max_candidates_scored must be a positive integer")


@dataclass(frozen=True)
class RubricAssessment:
    """Content-minimal, pseudonymized Stage 2 deterministic rubric output."""

    extraction_ref: str
    candidate_ref: str | None
    record_type: RecordType | None
    rubric_policy_version: str
    signals: ValueSignals
    missing_signals: tuple[str, ...]
    coverage_ratio: float | None
    deterministic_score: float | None
    outcome: RubricOutcome
    shadow_action: ShadowAction
    preserved_history_action: HistoryAction | None
    reason_codes: tuple[str, ...]
    advisory_status: AdvisoryStatus = "disabled_step3"


def evaluate_candidate_rubric(
    *,
    extraction_ref: str,
    candidate_ref: str | None,
    candidate: CandidateAdmission,
    outcome: CandidateOutcome | None,
    role_decisions: Mapping[int, IdentityDecision],
    snapshot_available: bool,
    policy: RubricPolicy,
    explicit_intent: ExplicitIntentSignal | None = None,
) -> RubricAssessment:
    """Deterministically score one candidate without altering Stage 1 results."""
    record_type = outcome.record_type if outcome is not None else None
    history_action = candidate.history.action if candidate.history is not None else None

    if candidate.disposition == "hold":
        return RubricAssessment(
            extraction_ref=extraction_ref,
            candidate_ref=candidate_ref,
            record_type=record_type,
            rubric_policy_version=policy.policy_version,
            signals=ValueSignals(),
            missing_signals=(),
            coverage_ratio=None,
            deterministic_score=None,
            outcome="hold",
            shadow_action="hold",
            preserved_history_action=None,
            reason_codes=("stage1_hold_preserved",),
        )

    if candidate.disposition == "source_only" or record_type is RecordType.GENERIC:
        reason = (
            "generic_record_source_only"
            if record_type is RecordType.GENERIC
            else "stage1_source_only_preserved"
        )
        return RubricAssessment(
            extraction_ref=extraction_ref,
            candidate_ref=candidate_ref,
            record_type=record_type,
            rubric_policy_version=policy.policy_version,
            signals=ValueSignals(),
            missing_signals=(),
            coverage_ratio=None,
            deterministic_score=None,
            outcome="source_only",
            shadow_action="source_only",
            preserved_history_action=None,
            reason_codes=(reason,),
        )

    if record_type is None or outcome is None or outcome.payload is None:
        return RubricAssessment(
            extraction_ref=extraction_ref,
            candidate_ref=candidate_ref,
            record_type=record_type,
            rubric_policy_version=policy.policy_version,
            signals=ValueSignals(),
            missing_signals=("durability", "specificity", "source_role_prior"),
            coverage_ratio=0.0,
            deterministic_score=None,
            outcome="hold",
            shadow_action="hold",
            preserved_history_action=history_action,
            reason_codes=("record_type_unavailable",),
        )

    if isinstance(outcome.payload, GenericRecordPayload):
        return RubricAssessment(
            extraction_ref=extraction_ref,
            candidate_ref=candidate_ref,
            record_type=RecordType.GENERIC,
            rubric_policy_version=policy.policy_version,
            signals=ValueSignals(),
            missing_signals=(),
            coverage_ratio=None,
            deterministic_score=None,
            outcome="source_only",
            shadow_action="source_only",
            preserved_history_action=None,
            reason_codes=("generic_record_source_only",),
        )

    source_role_prior: float | None = None
    if candidate.authorship is not None:
        source_role_prior = policy.source_role_priors.get(candidate.authorship.role)

    specificity = _compute_specificity(outcome, role_decisions)

    if (
        policy.non_user_personal_guard
        and isinstance(outcome.payload, (PreferencePayload, GoalOrPlanPayload))
        and (candidate.authorship is None or candidate.authorship.role != "user")
    ):
        return RubricAssessment(
            extraction_ref=extraction_ref,
            candidate_ref=candidate_ref,
            record_type=record_type,
            rubric_policy_version=policy.policy_version,
            signals=ValueSignals(specificity=specificity, source_role_prior=source_role_prior),
            missing_signals=(),
            coverage_ratio=None,
            deterministic_score=None,
            outcome="hold",
            shadow_action="hold",
            preserved_history_action=history_action,
            reason_codes=("non_user_personal_record_hold",),
        )

    if history_action == "link_evidence":
        corr_kind = candidate.history.corroboration_kind if candidate.history is not None else None
        if corr_kind == "independent_origin":
            signals = ValueSignals(
                specificity=specificity,
                source_role_prior=source_role_prior,
                corroboration=1.0,
            )
            return RubricAssessment(
                extraction_ref=extraction_ref,
                candidate_ref=candidate_ref,
                record_type=record_type,
                rubric_policy_version=policy.policy_version,
                signals=signals,
                missing_signals=(),
                coverage_ratio=None,
                deterministic_score=None,
                outcome="link_evidence",
                shadow_action="link_evidence",
                preserved_history_action="link_evidence",
                reason_codes=("independent_evidence_link",),
            )
        if corr_kind in {
            "same_origin_duplicate",
            "identical_bytes_unverified_origin",
            "summary_unverified_origin",
        }:
            signals = ValueSignals(
                specificity=specificity,
                source_role_prior=source_role_prior,
                corroboration=0.0,
            )
            return RubricAssessment(
                extraction_ref=extraction_ref,
                candidate_ref=candidate_ref,
                record_type=record_type,
                rubric_policy_version=policy.policy_version,
                signals=signals,
                missing_signals=(),
                coverage_ratio=None,
                deterministic_score=None,
                outcome="source_only",
                shadow_action="source_only",
                preserved_history_action="link_evidence",
                reason_codes=("non_independent_origin_source_only",),
            )
        return RubricAssessment(
            extraction_ref=extraction_ref,
            candidate_ref=candidate_ref,
            record_type=record_type,
            rubric_policy_version=policy.policy_version,
            signals=ValueSignals(specificity=specificity, source_role_prior=source_role_prior),
            missing_signals=("corroboration",),
            coverage_ratio=None,
            deterministic_score=None,
            outcome="hold",
            shadow_action="hold",
            preserved_history_action="link_evidence",
            reason_codes=("corroboration_kind_unverified",),
        )

    has_user_remember_pin = (
        explicit_intent is not None
        and explicit_intent.intent_kind in {"remember", "pin"}
        and candidate.authorship is not None
        and candidate.authorship.role == "user"
    )
    intent_boost_signal: float | None = (
        policy.explicit_intent_boost if has_user_remember_pin else None
    )

    novelty: float | None = None
    applicable: tuple[str, ...]
    if snapshot_available and history_action is not None:
        applicable = ("durability", "specificity", "source_role_prior", "novelty")
        novelty = _NOVELTY_BY_ACTION.get(history_action)
    else:
        applicable = ("durability", "specificity", "source_role_prior")

    durability, family_hold_reason, one_time_source_only = _compute_durability(
        outcome.payload,
        history_action=history_action,
        policy=policy,
        has_user_remember_pin=has_user_remember_pin,
    )

    signals = ValueSignals(
        durability=durability,
        future_utility=None,
        specificity=specificity,
        novelty=novelty,
        source_role_prior=source_role_prior,
        corroboration=None,
        user_intent_and_salience=intent_boost_signal,
    )
    missing = tuple(name for name in applicable if getattr(signals, name) is None)
    weights = policy.weights_by_type[record_type]
    total_w = sum(getattr(weights, name) for name in applicable)
    avail = tuple(name for name in applicable if getattr(signals, name) is not None)
    avail_w = sum(getattr(weights, name) for name in avail)
    coverage = round(avail_w / total_w, 6) if total_w > 0.0 else 0.0

    if family_hold_reason is not None:
        return RubricAssessment(
            extraction_ref=extraction_ref,
            candidate_ref=candidate_ref,
            record_type=record_type,
            rubric_policy_version=policy.policy_version,
            signals=signals,
            missing_signals=missing,
            coverage_ratio=coverage,
            deterministic_score=None,
            outcome="hold",
            shadow_action="hold",
            preserved_history_action=history_action,
            reason_codes=(family_hold_reason,),
        )

    if one_time_source_only and not (
        policy.protect_conflicts_and_disputes and history_action == "disputed_record"
    ):
        return RubricAssessment(
            extraction_ref=extraction_ref,
            candidate_ref=candidate_ref,
            record_type=record_type,
            rubric_policy_version=policy.policy_version,
            signals=signals,
            missing_signals=missing,
            coverage_ratio=coverage,
            deterministic_score=None,
            outcome="source_only",
            shadow_action="source_only",
            preserved_history_action=history_action,
            reason_codes=("one_time_preference_source_only",),
        )

    if coverage < policy.min_signal_coverage or avail_w <= 0.0:
        return RubricAssessment(
            extraction_ref=extraction_ref,
            candidate_ref=candidate_ref,
            record_type=record_type,
            rubric_policy_version=policy.policy_version,
            signals=signals,
            missing_signals=missing,
            coverage_ratio=coverage,
            deterministic_score=None,
            outcome="hold",
            shadow_action="hold",
            preserved_history_action=history_action,
            reason_codes=("insufficient_signal_coverage",),
        )

    base_score = sum(getattr(weights, name) * float(getattr(signals, name)) for name in avail) / (
        avail_w
    )
    boost = min(0.15, intent_boost_signal) if intent_boost_signal is not None else 0.0
    score = round(min(1.0, max(0.0, base_score + boost)), 6)

    if policy.protect_conflicts_and_disputes and history_action == "disputed_record":
        if score >= policy.promote_threshold:
            return RubricAssessment(
                extraction_ref=extraction_ref,
                candidate_ref=candidate_ref,
                record_type=record_type,
                rubric_policy_version=policy.policy_version,
                signals=signals,
                missing_signals=missing,
                coverage_ratio=coverage,
                deterministic_score=score,
                outcome="promote",
                shadow_action="preserve_disputed",
                preserved_history_action="disputed_record",
                reason_codes=("preserve_disputed_record_conflict_intact",),
            )
        return RubricAssessment(
            extraction_ref=extraction_ref,
            candidate_ref=candidate_ref,
            record_type=record_type,
            rubric_policy_version=policy.policy_version,
            signals=signals,
            missing_signals=missing,
            coverage_ratio=coverage,
            deterministic_score=score,
            outcome="hold",
            shadow_action="hold",
            preserved_history_action="disputed_record",
            reason_codes=("disputed_record_below_promote_threshold_hold",),
        )

    if score >= policy.promote_threshold:
        action, reason = _promote_action_for_history(
            history_action, protect_historical=policy.protect_historical_records
        )
        reasons = (
            (reason, "explicit_intent_shadow_boost")
            if intent_boost_signal is not None
            else (reason,)
        )
        return RubricAssessment(
            extraction_ref=extraction_ref,
            candidate_ref=candidate_ref,
            record_type=record_type,
            rubric_policy_version=policy.policy_version,
            signals=signals,
            missing_signals=missing,
            coverage_ratio=coverage,
            deterministic_score=score,
            outcome="promote",
            shadow_action=action,
            preserved_history_action=history_action,
            reason_codes=reasons,
        )

    if score >= policy.hold_band_low:
        return RubricAssessment(
            extraction_ref=extraction_ref,
            candidate_ref=candidate_ref,
            record_type=record_type,
            rubric_policy_version=policy.policy_version,
            signals=signals,
            missing_signals=missing,
            coverage_ratio=coverage,
            deterministic_score=score,
            outcome="hold",
            shadow_action="hold",
            preserved_history_action=history_action,
            reason_codes=("uncertain_value_band",),
        )

    return RubricAssessment(
        extraction_ref=extraction_ref,
        candidate_ref=candidate_ref,
        record_type=record_type,
        rubric_policy_version=policy.policy_version,
        signals=signals,
        missing_signals=missing,
        coverage_ratio=coverage,
        deterministic_score=score,
        outcome="source_only",
        shadow_action="source_only",
        preserved_history_action=history_action,
        reason_codes=("below_value_threshold",),
    )


def _promote_action_for_history(
    history_action: HistoryAction | None,
    *,
    protect_historical: bool = True,
) -> tuple[ShadowAction, str]:
    if history_action == "update_prior":
        return "promote_update_prior", "preserve_update_prior"
    if history_action == "extend_prior":
        return "promote_extend_prior", "preserve_extend_prior"
    if history_action == "historical_record" and protect_historical:
        return "promote_historical", "preserve_historical_record"
    if history_action == "disputed_record":
        return "preserve_disputed", "preserve_disputed_record_conflict_intact"
    return "promote_new", "deterministic_rubric_promote"


def _compute_durability(
    payload: object,
    *,
    history_action: HistoryAction | None,
    policy: RubricPolicy,
    has_user_remember_pin: bool,
) -> tuple[float | None, str | None, bool]:
    if isinstance(payload, FactClaimPayload):
        if payload.world_mode is WorldMode.UNKNOWN:
            return None, "uncertain_factuality_or_world_mode", False
        mapped: list[float] = []
        for assessment in payload.factuality_assessments:
            if (
                assessment.factuality_degree in {FactualityDegree.UNKNOWN, FactualityDegree.OTHER}
                or assessment.polarity is Polarity.UNDERSPECIFIED
            ):
                return None, "uncertain_factuality_or_world_mode", False
            if payload.world_mode is WorldMode.ACTUAL_WORLD:
                if assessment.factuality_degree is FactualityDegree.CERTAIN:
                    mapped.append(0.90)
                elif assessment.factuality_degree is FactualityDegree.PROBABLE:
                    mapped.append(0.80)
                else:
                    mapped.append(0.45)
            elif payload.world_mode is WorldMode.INTENDED:
                mapped.append(0.45)
            else:
                mapped.append(0.30)
        return min(mapped), None, False

    if isinstance(payload, EventPayload):
        if payload.occurrence_time.precision is TimePrecision.EXACT:
            return 0.85, None, False
        return 0.55, None, False

    if isinstance(payload, PreferencePayload):
        if payload.persistence is PreferencePersistence.UNKNOWN:
            return None, "unknown_preference_persistence", False
        if payload.persistence is PreferencePersistence.ONGOING:
            return 0.90, None, False
        if payload.persistence is PreferencePersistence.CONTEXTUAL:
            return 0.65, None, False
        if policy.one_time_preference_source_only and not has_user_remember_pin:
            return 0.15, None, True
        return 0.65, None, False

    if isinstance(payload, GoalOrPlanPayload):
        if payload.status is PlanStatus.UNKNOWN:
            return None, "unknown_plan_status", False
        if payload.status in {PlanStatus.IN_PROGRESS, PlanStatus.SCHEDULED, PlanStatus.COMPLETED}:
            return 0.85, None, False
        if payload.status is PlanStatus.INTENDED:
            return 0.80, None, False
        if payload.status is PlanStatus.PROPOSED:
            return 0.50, None, False
        if payload.status is PlanStatus.CANCELLED:
            return (0.80 if history_action == "update_prior" else 0.35), None, False

    return None, "record_type_unavailable", False


def _compute_specificity(
    outcome: CandidateOutcome,
    role_decisions: Mapping[int, IdentityDecision],
) -> float:
    roles = tuple(candidate_roles(outcome))
    if not roles:
        arg_ratio = 0.5
    else:
        known = sum(1 for _, val, _ in roles if not isinstance(val, UnknownArgumentValue))
        arg_ratio = known / len(roles)

    if role_decisions:
        mention_scores = [
            1.0 if dec.outcome is IdentityOutcome.MATCH_EXISTING else 0.7
            for dec in role_decisions.values()
        ]
        identity_score = sum(mention_scores) / len(mention_scores)
    else:
        identity_score = 0.85

    anchor_score = 0.5
    payload = outcome.payload
    if isinstance(payload, FactClaimPayload):
        has_time = (
            outcome.valid_time is not None and outcome.valid_time.precision is TimePrecision.EXACT
        )
        has_quals = bool(payload.proposition.qualifiers)
        anchor_score = 0.70 + (0.15 if has_time else 0.0) + (0.15 if has_quals else 0.0)
    elif isinstance(payload, EventPayload):
        has_time = payload.occurrence_time.precision is TimePrecision.EXACT
        has_loc = payload.location is not None
        has_links = bool(payload.claim_refs or payload.event_relations)
        anchor_score = (
            0.50
            + (0.25 if has_time else 0.0)
            + (0.15 if has_loc else 0.0)
            + (0.10 if has_links else 0.0)
        )
    elif isinstance(payload, PreferencePayload):
        has_ctx = payload.context is not None
        anchor_score = 0.75 + (0.25 if has_ctx else 0.0)
    elif isinstance(payload, GoalOrPlanPayload):
        has_target = payload.target is not None
        has_tf = payload.timeframe is not None
        has_comp = payload.completion_record_id is not None
        anchor_score = (
            0.55
            + (0.20 if has_target else 0.0)
            + (0.15 if has_tf else 0.0)
            + (0.10 if has_comp else 0.0)
        )

    combined = 0.40 * arg_ratio + 0.35 * identity_score + 0.25 * anchor_score
    return round(min(1.0, max(0.0, combined)), 6)
