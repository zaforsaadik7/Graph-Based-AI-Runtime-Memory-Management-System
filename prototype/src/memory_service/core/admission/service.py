"""Read-only, offline admission checks before a semantic graph write can be considered."""

from collections import Counter
from collections.abc import Callable, Collection
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from hashlib import sha256
from math import isfinite
from time import monotonic

from memory_service.core.admission.contracts import (
    ADMISSION_POLICY_VERSION,
    HISTORY_ADMISSION_POLICY_VERSION,
    AdmissionResult,
    AuthorizeAdmission,
    AuthorshipAuthority,
    AuthorshipDecision,
    AuthorshipKey,
    CandidateAdmission,
    HistoryReadSet,
    LifecyclePolicy,
    LifecycleSubject,
    PriorRecordAuthorship,
    ReviewMentions,
)
from memory_service.core.admission.dependencies import check_dependencies
from memory_service.core.admission.evidence import citations_match, verified_units
from memory_service.core.admission.guards import AdmissionChecks, AdmissionHold
from memory_service.core.admission.history import (
    CanonicalRecord,
    LineageGroups,
    PriorAuthorshipCheck,
    evaluate_history_candidate,
    resolve_intra_batch_siblings,
)
from memory_service.core.admission.rubric import (
    AdmissionMode,
    ExplicitIntentKey,
    ExplicitIntentProvider,
    ExplicitIntentSignal,
    RubricAssessment,
    RubricPolicy,
    ShadowBudget,
    ValueSignals,
    evaluate_candidate_rubric,
)
from memory_service.core.admission.shadow import (
    SHADOW_ADMISSION_POLICY_VERSION,
    SHADOW_SINK_PURPOSE,
    AuthorizeShadowSink,
    ShadowCandidateComparison,
    ShadowEvaluation,
    ShadowLogSink,
    ShadowPseudonymizer,
    ShadowRetentionPolicy,
    ShadowSinkAuthorization,
    build_candidate_comparison,
    compute_expiration,
    summarize_comparisons,
)
from memory_service.core.admission.snapshot import (
    SemanticSnapshot,
    SemanticSnapshotCatalog,
    SemanticSnapshotUnavailable,
    SnapshotLimits,
    record_version_digest,
)
from memory_service.core.contracts import (
    CallerContext,
    IntakeReceipt,
    LifecycleState,
    MemoryRecord,
    PrincipalContext,
    SourceItem,
    ValidationState,
)
from memory_service.core.entity_resolution.identity_evidence import MentionReview
from memory_service.core.entity_resolution.mentions import candidate_roles, mentions_from_report
from memory_service.core.entity_resolution.models import Mention, ScopedGraph
from memory_service.core.entity_resolution.resolution import (
    IdentityBatch,
    IdentityDecision,
    IdentityOutcome,
    IdentityResolver,
)
from memory_service.core.extraction.adapter import ExtractionLimits, FinishStatus
from memory_service.core.extraction.candidates import complete_unit
from memory_service.core.extraction.evidence import EvidenceIntegrityError, VerifiedText
from memory_service.core.extraction.recovery import (
    OfflineExtractionRecovery,
    RecoveryHandle,
    SourceCoverage,
)
from memory_service.core.extraction.service import (
    BoundCandidateSupport,
    CandidateOutcome,
    ExtractionReport,
    ExtractionService,
)
from memory_service.core.neo4j_storage import canonical_json, stable_application_id
from memory_service.core.parsing.models import ParserLimits
from memory_service.core.record_schemas import (
    EntityMentionValue,
    FactClaimPayload,
    HolderReference,
    LiteralValue,
    RecordReferenceValue,
    RecordType,
)
from memory_service.core.relation_registry import (
    EventKindRegistrySnapshot,
    RelationRegistrySnapshot,
)
from memory_service.core.source_intake import (
    IntakeDeniedError,
    IntakeIntegrityError,
    SourceIntakeService,
)
from memory_service.core.source_store import SourceStoreError


@dataclass(frozen=True)
class _Source:
    item: SourceItem = field(repr=False)
    digest: str
    data: bytes = field(repr=False)


class AdmissionService:
    def __init__(
        self,
        intake: SourceIntakeService,
        extractor: ExtractionService,
        resolver: IdentityResolver,
        *,
        authorize: AuthorizeAdmission,
        lifecycle: LifecyclePolicy,
        authorship: AuthorshipAuthority,
        review_mentions: ReviewMentions | None = None,
        recovery: OfflineExtractionRecovery | None = None,
        snapshot_catalog: SemanticSnapshotCatalog | None = None,
        snapshot_limits: SnapshotLimits | None = None,
        prior_authorship: PriorRecordAuthorship | None = None,
        relation_registry: RelationRegistrySnapshot | None = None,
        event_registry: EventKindRegistrySnapshot | None = None,
        admission_mode: AdmissionMode = "hard_gates_only",
        rubric_policy: RubricPolicy | None = None,
        shadow_budget: ShadowBudget | None = None,
        explicit_intent: ExplicitIntentProvider | None = None,
        shadow_pseudonymizer: ShadowPseudonymizer | None = None,
        shadow_retention_policy: ShadowRetentionPolicy | None = None,
        shadow_sink: ShadowLogSink | None = None,
        authorize_shadow_sink: AuthorizeShadowSink | None = None,
        max_source_bytes: int = ParserLimits().max_input_bytes,
        max_candidates: int = ExtractionLimits().candidate_count,
        seconds: float = 30,
        clock: Callable[[], float] = monotonic,
        utcnow: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if min(max_source_bytes, max_candidates) < 1 or not isfinite(seconds) or seconds <= 0:
            raise ValueError("admission limits must be positive and finite")
        if admission_mode not in {"hard_gates_only", "shadow"}:
            raise ValueError("admission_mode must be 'hard_gates_only' or 'shadow'")
        if admission_mode == "shadow" and shadow_pseudonymizer is None:
            raise ValueError("shadow mode requires a shadow_pseudonymizer")
        self._intake = intake
        self._extractor = extractor
        self._resolver = resolver
        self._authorize = authorize
        self._lifecycle = lifecycle
        self._authorship = authorship
        self._review_mentions = review_mentions
        self._recovery = recovery
        self._snapshot_catalog = snapshot_catalog
        self._snapshot_limits = snapshot_limits if snapshot_limits is not None else SnapshotLimits()
        self._prior_authorship = prior_authorship
        self._relation_registry = (
            relation_registry if relation_registry is not None else extractor._relation_registry
        )
        self._event_registry = (
            event_registry if event_registry is not None else extractor._event_registry
        )
        self._admission_mode: AdmissionMode = admission_mode
        self._rubric_policy = rubric_policy if rubric_policy is not None else RubricPolicy()
        self._shadow_budget = shadow_budget if shadow_budget is not None else ShadowBudget()
        self._explicit_intent = explicit_intent
        self._shadow_pseudonymizer = shadow_pseudonymizer
        self._shadow_retention_policy = shadow_retention_policy
        self._shadow_sink = shadow_sink
        self._authorize_shadow_sink = authorize_shadow_sink
        self._max_source_bytes = max_source_bytes
        self._max_candidates = max_candidates
        self._seconds = seconds
        self._clock = clock
        self._utcnow = utcnow

    def evaluate(
        self,
        *,
        caller: CallerContext,
        target: ScopedGraph,
        intake_id: str,
        attempt_number: int = 1,
        recovery_handle: RecoveryHandle | None = None,
    ) -> AdmissionResult:
        """Use only producer-owned extraction and identity results for an authorized receipt."""
        if type(attempt_number) is not int or attempt_number < 1:
            raise ValueError("attempt number must be a positive integer")
        checks = AdmissionChecks(
            caller,
            target,
            self._authorize,
            self._lifecycle,
            self._clock,
            self._utcnow,
            self._seconds,
        )
        policy_version = (
            HISTORY_ADMISSION_POLICY_VERSION
            if self._snapshot_catalog is not None
            else ADMISSION_POLICY_VERSION
        )
        reports: tuple[ExtractionReport, ...] = ()
        resolved_mentions: dict[str, IdentityDecision] = {}
        original: _Source | None = None
        stage1_result: AdmissionResult | None = None
        try:
            receipt = self._intake.read_receipt(
                caller=checks.read_context(), intake_id=intake_id, scope_id=target.scope_id
            )
            checks.require_active(LifecycleSubject("source", receipt.source_id))
            reports, coverage = self._reports(checks, receipt, attempt_number, recovery_handle)
            if not reports:
                raise AdmissionHold("extraction_result_unavailable")
            if sum(max(1, len(report.outcomes)) for report in reports) > self._max_candidates:
                raise AdmissionHold("admission_candidate_limit")
            original = self._read_original(checks, receipt)
            if any(report.evidence.source_digest.value != original.digest for report in reports):
                raise AdmissionHold("source_digest_mismatch")
            if self._snapshot_catalog is not None and any(
                report.versions.relation_registry != self._relation_registry.registry_version
                or report.versions.event_registry != self._event_registry.registry_version
                for report in reports
            ):
                raise AdmissionHold("registry_version_stale")
            decisions = tuple(
                decision
                for report in reports
                for decision in self._evaluate_report(
                    checks, report, original, coverage, recovery_handle, resolved_mentions
                )
            )
            read_set: HistoryReadSet | None = None
            snapshot_generation: int | None = None
            observed_prior_auth: tuple[PriorAuthorshipCheck, ...] = ()
            if self._snapshot_catalog is not None and any(
                item.disposition == "eligible" for item in decisions
            ):
                (
                    decisions,
                    read_set,
                    snapshot_generation,
                    observed_prior_auth,
                ) = self._evaluate_snapshot(checks, reports, decisions, original, resolved_mentions)
            self._recheck_authorship(checks, decisions)
            self._recheck_prior_authorship(checks, observed_prior_auth)
            checks.recheck()
            generations = {
                item.graph_generation for item in decisions if item.disposition == "eligible"
            }
            if generations:
                current_generation = self._resolver.graph_generation(
                    checks.read_context(), target, timeout=checks.remaining()
                )
                if current_generation is None or generations != {current_generation}:
                    raise AdmissionHold("graph_generation_changed")
                if snapshot_generation is not None and (
                    self._snapshot_catalog is None
                    or self._snapshot_catalog.generation(target, timeout=checks.remaining())
                    != snapshot_generation
                ):
                    raise AdmissionHold("semantic_snapshot_stale")
            elif snapshot_generation is not None and self._snapshot_catalog is not None:
                if (
                    self._snapshot_catalog.generation(target, timeout=checks.remaining())
                    != snapshot_generation
                ):
                    raise AdmissionHold("semantic_snapshot_stale")
            checks.read_context()
        except IntakeDeniedError:
            raise
        except AdmissionHold as exc:
            stage1_result = AdmissionResult("hold", str(exc), target, policy_version=policy_version)
        except SemanticSnapshotUnavailable as exc:
            stage1_result = AdmissionResult(
                "hold",
                str(exc) or "semantic_snapshot_unavailable",
                target,
                policy_version=policy_version,
            )
        except (EvidenceIntegrityError, IntakeIntegrityError, SourceStoreError):
            stage1_result = AdmissionResult(
                "hold", "source_integrity_unverified", target, policy_version=policy_version
            )
        except (LookupError, OSError):
            stage1_result = AdmissionResult(
                "hold", "admission_dependency_unavailable", target, policy_version=policy_version
            )

        if stage1_result is None:
            states = {item.disposition for item in decisions}
            if not states:
                status = "complete_empty" if coverage == "complete_empty" else "hold"
            elif len(states) == 1:
                (status,) = states
            else:
                status = "partial"
            if status == "eligible" and coverage == "incomplete":
                status = "partial"
            assert original is not None
            stage1_result = AdmissionResult(
                status,
                "preliminary_admission_evaluated",
                target,
                receipt.source_id,
                original.digest,
                coverage,
                decisions,
                tuple(checks.observed.values()),
                (caller.access.grant_epoch, caller.access.policy_version),
                policy_version,
                read_set,
            )

        if self._admission_mode == "shadow":
            try:
                shadow = self._evaluate_shadow(
                    caller=caller,
                    target=target,
                    stage1_result=stage1_result,
                    reports=reports,
                    resolved_mentions=resolved_mentions,
                    original=original,
                )
            except Exception:
                return stage1_result
            return replace(stage1_result, shadow=shadow)
        return stage1_result

    def _evaluate_shadow(
        self,
        *,
        caller: CallerContext,
        target: ScopedGraph,
        stage1_result: AdmissionResult,
        reports: tuple[ExtractionReport, ...],
        resolved_mentions: dict[str, IdentityDecision],
        original: _Source | None,
    ) -> ShadowEvaluation:
        """Run isolated Stage 2 deterministic shadow evaluation; never alters Stage 1."""
        assert self._shadow_pseudonymizer is not None
        pseudonymizer = self._shadow_pseudonymizer
        start_t = self._clock()
        deadline = start_t + self._shadow_budget.max_shadow_seconds
        recorded_at_utc = self._utcnow()
        expires_at_utc = compute_expiration(recorded_at_utc, self._shadow_retention_policy)
        scope_ref = pseudonymizer.scope_ref(target.scope_id)
        graph_ref = pseudonymizer.scoped_ref(target.scope_id, "graph", target.graph_id)
        source_ref = (
            pseudonymizer.scoped_ref(target.scope_id, "source", stage1_result.source_id)
            if stage1_result.source_id is not None
            else None
        )
        source_digest_ref = (
            pseudonymizer.scoped_ref(target.scope_id, "source_digest", stage1_result.source_digest)
            if stage1_result.source_digest is not None
            else None
        )
        ret_version = (
            self._shadow_retention_policy.policy_version
            if self._shadow_retention_policy is not None
            else None
        )
        ret_ref = (
            self._shadow_retention_policy.policy_approval_reference
            if self._shadow_retention_policy is not None
            else None
        )
        ret_ttl = (
            self._shadow_retention_policy.ttl_days
            if self._shadow_retention_policy is not None
            else None
        )
        stage1_hold_reason = (
            stage1_result.reason
            if stage1_result.status == "hold" and not stage1_result.decisions
            else None
        )

        comparisons: list[ShadowCandidateComparison] = []
        shadow_error_code: str | None = None
        try:
            if stage1_hold_reason is None and stage1_result.decisions:
                reports_by_id = {report.request_id: report for report in reports}
                outcomes_by_key = {
                    (report.request_id, outcome.candidate_id): outcome
                    for report in reports
                    for outcome in report.outcomes
                    if outcome.candidate_id is not None
                }
                outcomes_without_id: dict[str, list[CandidateOutcome]] = {}
                for report in reports:
                    for outcome in report.outcomes:
                        if outcome.candidate_id is None:
                            outcomes_without_id.setdefault(report.request_id, []).append(outcome)
                none_cursor: dict[str, int] = {}
                scored_count = 0
                snapshot_available = self._snapshot_catalog is not None

                for item in stage1_result.decisions:
                    ext_ref = pseudonymizer.scoped_ref(
                        target.scope_id, "extraction", item.extraction_id
                    )
                    cand_ref = (
                        pseudonymizer.scoped_ref(target.scope_id, "candidate", item.candidate_id)
                        if item.candidate_id is not None
                        else None
                    )
                    report = reports_by_id.get(item.extraction_id)
                    if item.candidate_id is not None:
                        outcome = outcomes_by_key.get((item.extraction_id, item.candidate_id))
                    else:
                        idx = none_cursor.get(item.extraction_id, 0)
                        bucket = outcomes_without_id.get(item.extraction_id, [])
                        outcome = bucket[idx] if idx < len(bucket) else None
                        none_cursor[item.extraction_id] = idx + 1

                    if item.disposition == "eligible":
                        remaining = deadline - self._clock()
                        if (
                            scored_count >= self._shadow_budget.max_candidates_scored
                            or remaining <= 0.0
                        ):
                            history_action = (
                                item.history.action if item.history is not None else None
                            )
                            assessment = RubricAssessment(
                                extraction_ref=ext_ref,
                                candidate_ref=cand_ref,
                                record_type=(outcome.record_type if outcome is not None else None),
                                rubric_policy_version=self._rubric_policy.policy_version,
                                signals=ValueSignals(),
                                missing_signals=(),
                                coverage_ratio=None,
                                deterministic_score=None,
                                outcome="hold",
                                shadow_action="hold",
                                preserved_history_action=history_action,
                                reason_codes=("deferred_budget",),
                            )
                            comparisons.append(build_candidate_comparison(item, assessment))
                            continue
                        scored_count += 1
                        role_decisions = (
                            _role_decisions_for_outcome(report, outcome, resolved_mentions)
                            if report is not None and outcome is not None
                            else {}
                        )
                        intent_signal = self._lookup_explicit_intent(
                            caller=caller,
                            target=target,
                            item=item,
                            original=original,
                            timeout=max(0.001, remaining),
                        )
                        assessment = evaluate_candidate_rubric(
                            extraction_ref=ext_ref,
                            candidate_ref=cand_ref,
                            candidate=item,
                            outcome=outcome,
                            role_decisions=role_decisions,
                            snapshot_available=snapshot_available,
                            policy=self._rubric_policy,
                            explicit_intent=intent_signal,
                        )
                    else:
                        assessment = evaluate_candidate_rubric(
                            extraction_ref=ext_ref,
                            candidate_ref=cand_ref,
                            candidate=item,
                            outcome=outcome,
                            role_decisions={},
                            snapshot_available=snapshot_available,
                            policy=self._rubric_policy,
                            explicit_intent=None,
                        )
                    comparisons.append(build_candidate_comparison(item, assessment))
        except Exception:
            shadow_error_code = "shadow_evaluation_error"

        comp_tuple = tuple(comparisons)
        elapsed_ms = round(max(0.0, (self._clock() - start_t) * 1000.0), 3)
        evaluation = ShadowEvaluation(
            shadow_policy_version=SHADOW_ADMISSION_POLICY_VERSION,
            rubric_policy_version=self._rubric_policy.policy_version,
            pseudonym_key_id=pseudonymizer.active_key_id,
            scope_ref=scope_ref,
            graph_ref=graph_ref,
            source_ref=source_ref,
            source_digest_ref=source_digest_ref,
            recorded_at_utc=recorded_at_utc,
            expires_at_utc=expires_at_utc,
            retention_policy_version=ret_version,
            retention_approval_reference=ret_ref,
            retention_ttl_days=ret_ttl,
            stage1_hold_reason=stage1_hold_reason,
            comparisons=comp_tuple,
            summary_counts=summarize_comparisons(comp_tuple),
            elapsed_ms=elapsed_ms,
            shadow_error_code=shadow_error_code,
        )
        return self._emit_shadow(
            caller=caller,
            target=target,
            evaluation=evaluation,
            timeout=max(0.001, deadline - self._clock()),
        )

    def _lookup_explicit_intent(
        self,
        *,
        caller: CallerContext,
        target: ScopedGraph,
        item: CandidateAdmission,
        original: _Source | None,
        timeout: float,
    ) -> ExplicitIntentSignal | None:
        if (
            self._explicit_intent is None
            or original is None
            or item.candidate_id is None
            or item.authorship is None
            or item.authorship.role != "user"
        ):
            return None
        key = ExplicitIntentKey(
            scope_id=target.scope_id,
            source_id=original.item.source_id,
            source_digest=original.digest,
            extraction_id=item.extraction_id,
            candidate_id=item.candidate_id,
        )
        try:
            signal = self._explicit_intent(caller, target, key, timeout=timeout)
        except Exception:
            return None
        if (
            isinstance(signal, ExplicitIntentSignal)
            and signal.key == key
            and isinstance(signal.version, str)
            and bool(signal.version.strip())
            and signal.intent_kind in {"remember", "pin", "correction", "none"}
        ):
            return signal
        return None

    def _emit_shadow(
        self,
        *,
        caller: CallerContext,
        target: ScopedGraph,
        evaluation: ShadowEvaluation,
        timeout: float,
    ) -> ShadowEvaluation:
        if self._shadow_sink is None:
            return evaluation
        if self._shadow_retention_policy is None or evaluation.expires_at_utc is None:
            return replace(
                evaluation,
                sink_authorized=False,
                sink_emitted=False,
                sink_denied_reason="retention_policy_unconfigured",
            )
        if self._authorize_shadow_sink is None:
            return replace(
                evaluation,
                sink_authorized=False,
                sink_emitted=False,
                sink_denied_reason="sink_authorization_unconfigured",
            )
        try:
            now = self._utcnow()
            delegation_exp = (
                caller.principal.delegation_expires_at if caller.principal is not None else None
            )
            if delegation_exp is not None and delegation_exp <= now:
                return replace(
                    evaluation,
                    sink_authorized=False,
                    sink_emitted=False,
                    sink_denied_reason="caller_access_expired",
                )
            auth = self._authorize_shadow_sink(
                caller,
                target,
                SHADOW_SINK_PURPOSE,
                self._shadow_sink.sink_id,
                timeout=timeout,
            )
        except Exception:
            return replace(
                evaluation,
                sink_authorized=False,
                sink_emitted=False,
                sink_denied_reason="sink_authorization_error",
            )
        if not isinstance(auth, ShadowSinkAuthorization):
            return replace(
                evaluation,
                sink_authorized=False,
                sink_emitted=False,
                sink_denied_reason="sink_authorization_denied",
            )
        if auth.authorized is not True:
            denied_reason = (
                auth.reason.strip()
                if isinstance(auth.reason, str)
                and auth.reason.strip()
                and auth.reason.strip() != "authorized"
                else "sink_authorization_denied"
            )
            return replace(
                evaluation,
                sink_authorized=False,
                sink_emitted=False,
                sink_denied_reason=denied_reason,
            )
        if not (
            auth.purpose == SHADOW_SINK_PURPOSE
            and auth.sink_id == self._shadow_sink.sink_id
            and auth.scope_id == target.scope_id
            and auth.grant_epoch == (caller.access.grant_epoch or "")
            and auth.policy_version == (caller.access.policy_version or "")
        ):
            return replace(
                evaluation,
                sink_authorized=False,
                sink_emitted=False,
                sink_denied_reason="sink_authorization_binding_mismatch",
            )
        try:
            if auth.expires_at_utc is not None and auth.expires_at_utc <= self._utcnow():
                return replace(
                    evaluation,
                    sink_authorized=False,
                    sink_emitted=False,
                    sink_denied_reason="sink_authorization_expired",
                )
        except Exception:
            return replace(
                evaluation,
                sink_authorized=False,
                sink_emitted=False,
                sink_denied_reason="sink_authorization_error",
            )
        authorized_eval = replace(
            evaluation,
            sink_authorized=True,
            sink_emitted=True,
            sink_denied_reason=None,
        )
        try:
            self._shadow_sink.record(authorized_eval)
        except Exception:
            return replace(
                evaluation,
                sink_authorized=True,
                sink_emitted=False,
                sink_error_occurred=True,
            )
        return authorized_eval

    def _read_original(self, checks: AdmissionChecks, receipt: IntakeReceipt) -> _Source:
        checks.require_active(LifecycleSubject("source", receipt.source_id))
        original = self._intake.read_receipted_source(caller=checks.read_context(), receipt=receipt)
        with original.stream as stream:
            data = stream.read(self._max_source_bytes + 1)
        checks.remaining()
        if len(data) > self._max_source_bytes:
            raise AdmissionHold("admission_source_byte_limit")
        digest = sha256(data).hexdigest()
        if original.item.content_digest is None or digest != original.item.content_digest.value:
            raise AdmissionHold("source_digest_mismatch")
        return _Source(original.item, digest, data)

    def _reports(
        self,
        checks: AdmissionChecks,
        receipt: IntakeReceipt,
        attempt_number: int,
        handle: RecoveryHandle | None,
    ) -> tuple[tuple[ExtractionReport, ...], SourceCoverage]:
        run_id = (
            receipt.processing_run_id
            if attempt_number == 1
            else stable_application_id(
                "processing-run-attempt", receipt.processing_run_id, str(attempt_number)
            )
        )
        read = checks.read_context()
        if handle is None:

            def recheck_source() -> None:
                checks.require_active(LifecycleSubject("source", receipt.source_id))

            report = self._extractor.extract_receipt(
                caller=read,
                receipt=receipt,
                attempt_number=attempt_number,
                before_adapter=recheck_source,
            )
            if (
                report.evidence.parser_run.run_id != run_id
                or not self._extractor.recognizes_direct_report(report)
            ):
                raise AdmissionHold("extraction_run_unverified")
            coverage = "incomplete"
            if report.evidence.status == "verified" and report.finish is FinishStatus.COMPLETE:
                if report.status == "complete_empty" and not report.outcomes:
                    coverage = "complete_empty"
                elif report.status == "eligible" and report.outcomes:
                    coverage = "complete"
            return (report,), coverage
        if (
            self._recovery is None
            or not isinstance(handle, RecoveryHandle)
            or (handle.scope_id, handle.source_id, handle.parser_run_id)
            != (receipt.scope_id, receipt.source_id, run_id)
        ):
            raise AdmissionHold("recovery_binding_unverified")
        observed = self._recovery.observe(handle, caller=read)
        reports = tuple(item.report for item in observed.results if item.report is not None)
        if any(not observed.contains_report(report) for report in reports):
            raise AdmissionHold("recovery_binding_unverified")
        return reports, observed.source_coverage

    def _evaluate_report(
        self,
        checks: AdmissionChecks,
        report: ExtractionReport,
        original: _Source,
        coverage: SourceCoverage,
        handle: RecoveryHandle | None,
        resolved_mentions: dict[str, IdentityDecision],
    ) -> tuple[CandidateAdmission, ...]:
        units = verified_units(report, original.item, original.data)
        if units is None:
            raise AdmissionHold("extraction_evidence_unverified")
        counts = Counter(
            item.candidate_id for item in report.outcomes if item.candidate_id is not None
        )
        decisions = []
        support: dict[int, BoundCandidateSupport] = {}
        roles: dict[str, int] = {}
        for index, outcome in enumerate(report.outcomes):
            checks.remaining()
            try:
                if outcome.candidate_id is not None and counts[outcome.candidate_id] > 1:
                    raise AdmissionHold("duplicate_candidate_id")
                if outcome.status in {"eligible", "source_only"} and citations_match(
                    outcome.citations, units, original.data
                ):
                    proof = self._extractor.revalidate_bound_candidate(report, outcome, units)
                    if proof is not None:
                        support[index] = proof
                decision = self._precheck(
                    checks, report, outcome, original, units, support.get(index)
                )
            except AdmissionHold as exc:
                decision = CandidateAdmission(
                    report.request_id, outcome.candidate_id, "hold", str(exc)
                )
            if decision.disposition == "eligible":
                assert decision.candidate_id is not None
                roles[decision.candidate_id] = sum(
                    isinstance(value, EntityMentionValue)
                    or (isinstance(value, HolderReference) and value.kind == "entity_mention")
                    for _, value, _ in candidate_roles(outcome)
                )
            decisions.append(decision)
        checked = tuple(decisions)
        if roles:
            checked = self._semantic_checks(
                checks, report, checked, roles, coverage, handle, resolved_mentions
            )
        return check_dependencies(
            report.outcomes,
            checked,
            support,
            allow_durable_record_references=self._snapshot_catalog is not None,
        )

    def _precheck(
        self,
        checks: AdmissionChecks,
        report: ExtractionReport,
        outcome: CandidateOutcome,
        original: _Source,
        units: dict[str, VerifiedText],
        proof: BoundCandidateSupport | None,
    ) -> CandidateAdmission:
        result = CandidateAdmission(
            report.request_id, outcome.candidate_id, "hold", "extraction_not_eligible"
        )
        if outcome.status not in {"eligible", "source_only"}:
            return result
        if proof is None:
            return replace(result, reason="candidate_support_unverified")
        if outcome.status == "source_only":
            return replace(result, disposition="source_only", reason="original_source_preserved")
        if (
            not outcome.candidate_id
            or outcome.interpretation_kind != "direct"
            or report.finish is not FinishStatus.COMPLETE
            or report.status not in {"eligible", "partial"}
            or report.evidence.status not in {"verified", "partial"}
        ):
            return result
        if not _payload_roles_verified(
            outcome,
            original.item.source_id,
            allow_durable_record_references=self._snapshot_catalog is not None,
        ):
            return replace(result, reason="payload_role_unverified")
        checks.require_active(LifecycleSubject("graph", checks.target.graph_id))
        anchor = complete_unit(outcome.citations, units)
        assert anchor is not None
        key = AuthorshipKey(
            original.item.scope_id,
            original.item.source_id,
            original.digest,
            anchor.locator,
            anchor.selector_version,
        )
        authorship = self._source_role(checks, key)
        if not _source_role_supported(authorship, original.item, outcome):
            return replace(result, reason="source_authorship_unverified")
        return replace(
            result,
            disposition="eligible",
            reason="evidence_and_authorship_verified",
            authorship=authorship,
        )

    def _source_role(
        self, checks: AdmissionChecks, key: AuthorshipKey
    ) -> AuthorshipDecision | None:
        checks.require_active(LifecycleSubject("source", key.source_id))
        try:
            result = self._authorship(checks.read_context(), key, timeout=checks.remaining())
        except IntakeDeniedError:
            raise
        except (LookupError, OSError):
            return None
        checks.remaining()
        if (
            isinstance(result, AuthorshipDecision)
            and result.key == key
            and isinstance(result.version, str)
            and result.version.strip()
        ):
            return result
        return None

    def _recheck_authorship(
        self, checks: AdmissionChecks, decisions: tuple[CandidateAdmission, ...]
    ) -> None:
        for decision in decisions:
            if decision.disposition == "eligible" and decision.authorship is not None:
                if self._source_role(checks, decision.authorship.key) != decision.authorship:
                    raise AdmissionHold("source_authorship_changed")

    def _semantic_checks(
        self,
        checks: AdmissionChecks,
        report: ExtractionReport,
        decisions: tuple[CandidateAdmission, ...],
        roles: dict[str, int],
        coverage: SourceCoverage,
        handle: RecoveryHandle | None,
        resolved_mentions: dict[str, IdentityDecision],
    ) -> tuple[CandidateAdmission, ...]:
        try:
            checks.require_active(LifecycleSubject("graph", checks.target.graph_id))
            generation = self._resolver.graph_generation(
                checks.read_context(), checks.target, timeout=checks.remaining()
            )
            if generation is None:
                raise AdmissionHold("graph_generation_unavailable")
        except AdmissionHold as exc:
            return _hold_candidates(decisions, roles.keys(), str(exc))

        ready = frozenset(candidate_id for candidate_id, count in roles.items() if count)
        decisions = tuple(
            replace(item, graph_generation=generation)
            if item.disposition == "eligible" and roles[item.candidate_id] == 0
            else item
            for item in decisions
        )
        if not ready:
            return decisions
        try:
            return self._identity_checks(
                checks,
                report,
                decisions,
                ready,
                roles,
                generation,
                coverage,
                handle,
                resolved_mentions,
            )
        except AdmissionHold as exc:
            return _hold_candidates(decisions, ready, str(exc))

    def _identity_checks(
        self,
        checks: AdmissionChecks,
        report: ExtractionReport,
        decisions: tuple[CandidateAdmission, ...],
        ready: frozenset[str],
        roles: dict[str, int],
        generation: int,
        coverage: SourceCoverage,
        handle: RecoveryHandle | None,
        resolved_mentions: dict[str, IdentityDecision],
    ) -> tuple[CandidateAdmission, ...]:
        mentions = tuple(
            item for item in mentions_from_report(report) if item.candidate_id in ready
        )
        if not mentions:
            return _hold_candidates(decisions, ready, "identity_evidence_unverified")
        reviews = (
            self._review_mentions(
                checks.read_context(), checks.target, mentions, timeout=checks.remaining()
            )
            if self._review_mentions is not None
            else None
        )
        read = checks.read_context()
        batch = self._resolver.resolve(
            caller=read,
            target=checks.target,
            report=report,
            recovery_handle=handle,
            candidate_ids=ready,
            reviewed_mentions=reviews,
            read_guard=checks.identity_reads,
            timeout=checks.remaining(),
        )
        if not _identity_batch_bound(checks, read, report, batch):
            raise AdmissionHold("identity_binding_unverified")
        if batch.fence.generation != generation or not self._resolver.is_current(
            checks.read_context(), batch.fence, timeout=checks.remaining()
        ):
            raise AdmissionHold("identity_snapshot_stale")
        by_mention: dict[str, list[IdentityDecision]] = {}
        for item in batch.decisions:
            by_mention.setdefault(item.mention.mention_id, []).append(item)
        if set(by_mention) - {mention.mention_id for mention in mentions}:
            raise AdmissionHold("identity_binding_unverified")
        resolved = {
            mention.mention_id: _verified_identity(
                mention,
                by_mention.get(mention.mention_id, []),
                batch,
                coverage,
                checks,
                review=reviews.get(mention.mention_id) if reviews is not None else None,
            )
            for mention in mentions
        }
        for mention_id, decision_id in resolved.items():
            if decision_id is not None:
                resolved_mentions[mention_id] = by_mention[mention_id][0]
        return tuple(
            _finish_candidate(item, mentions, resolved, generation, roles[item.candidate_id])
            if item.disposition == "eligible" and item.candidate_id in ready
            else item
            for item in decisions
        )

    def _recheck_prior_authorship(
        self,
        checks: AdmissionChecks,
        observed: tuple[PriorAuthorshipCheck, ...],
    ) -> None:
        if not observed or self._prior_authorship is None:
            return
        seen: set[tuple[str, str, str, str]] = set()
        for entry in observed:
            loc_key = (
                canonical_json(entry.evidence.locator.model_dump(mode="json"))
                if entry.evidence.locator is not None
                else ""
            )
            dedup_key = (
                entry.record.memory_id,
                entry.evidence.source_id,
                entry.source_digest,
                loc_key,
            )
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            try:
                fresh = self._prior_authorship.verify_record_authorship(
                    checks.read_context(),
                    checks.target,
                    entry.record,
                    entry.evidence,
                    entry.source_digest,
                    timeout=checks.remaining(),
                )
            except IntakeDeniedError:
                raise
            except (LookupError, OSError) as exc:
                raise AdmissionHold("prior_authorship_stale") from exc
            if fresh != entry.decision:
                raise AdmissionHold("prior_authorship_stale")

    def _evaluate_snapshot(
        self,
        checks: AdmissionChecks,
        reports: tuple[ExtractionReport, ...],
        decisions: tuple[CandidateAdmission, ...],
        original: _Source,
        resolved_mentions: dict[str, IdentityDecision],
    ) -> tuple[
        tuple[CandidateAdmission, ...], HistoryReadSet, int, tuple[PriorAuthorshipCheck, ...]
    ]:
        assert self._snapshot_catalog is not None
        checks.read_context()
        snapshot = self._snapshot_catalog.fetch(
            checks.target,
            candidate_source_id=original.item.source_id,
            candidate_source_digest=original.digest,
            limits=self._snapshot_limits,
            timeout=checks.remaining(),
        )
        checks.read_context()
        _validate_snapshot_integrity(snapshot, checks.target, self._snapshot_limits)
        assert snapshot is not None
        step1_generations = {
            item.graph_generation for item in decisions if item.disposition == "eligible"
        }
        if step1_generations and step1_generations != {snapshot.graph_generation}:
            raise AdmissionHold("semantic_snapshot_stale")

        records_by_id = {record.memory_id: record for record in snapshot.records}
        sources_by_id = {source.source_id: source for source in snapshot.sources}
        lineage_sources = (
            snapshot.sources
            if original.item.source_id in sources_by_id
            else (*snapshot.sources, original.item)
        )
        lineage = LineageGroups(lineage_sources, snapshot.records)
        reports_by_id = {report.request_id: report for report in reports}
        outcomes_by_key = {
            (report.request_id, outcome.candidate_id): outcome
            for report in reports
            for outcome in report.outcomes
            if outcome.candidate_id is not None
        }
        referenced_versions: dict[str, str] = {}
        canonicals: dict[tuple[str, str], CanonicalRecord] = {}
        consulted_by_key: dict[tuple[str, str], set[str]] = {}
        prior_auth_by_key: dict[tuple[str, str], list[PriorAuthorshipCheck]] = {}
        updated = []
        for item in decisions:
            if item.disposition != "eligible" or item.candidate_id is None:
                updated.append(item)
                continue
            cand_key = (item.extraction_id, item.candidate_id)
            outcome = outcomes_by_key.get(cand_key)
            report = reports_by_id.get(item.extraction_id)
            if outcome is None or report is None:
                updated.append(replace(item, disposition="hold", reason="extraction_not_eligible"))
                continue
            checked_item = _validate_durable_references(
                checks, item, outcome, records_by_id, sources_by_id, referenced_versions
            )
            if checked_item.disposition != "eligible":
                updated.append(checked_item)
                continue
            role_decisions = _role_decisions_for_outcome(report, outcome, resolved_mentions)
            cand_consulted: set[str] = set()
            cand_prior_auth: list[PriorAuthorshipCheck] = []
            evaluated, canonical = evaluate_history_candidate(
                checks=checks,
                candidate=checked_item,
                outcome=outcome,
                role_decisions=role_decisions,
                candidate_source=original.item,
                snapshot=snapshot,
                lineage=lineage,
                relation_registry=self._relation_registry,
                event_registry=self._event_registry,
                matched_versions=referenced_versions,
                consulted_record_ids=cand_consulted,
                prior_authorship=self._prior_authorship,
                observed_prior_auth=cand_prior_auth,
                extraction_relation_version=report.versions.relation_registry,
                extraction_event_version=report.versions.event_registry,
            )
            if canonical is not None:
                canonicals[cand_key] = canonical
            consulted_by_key[cand_key] = cand_consulted
            prior_auth_by_key[cand_key] = cand_prior_auth
            updated.append(evaluated)

        sibling_checked = resolve_intra_batch_siblings(tuple(updated), canonicals)
        final_decisions = _propagate_step2_holds(sibling_checked)

        surviving_keys = {
            (item.extraction_id, item.candidate_id)
            for item in final_decisions
            if item.disposition == "eligible" and item.candidate_id is not None
        }
        retained_ids: set[str] = set()
        for item in final_decisions:
            if item.disposition != "eligible":
                continue
            retained_ids.update(item.durable_reference_ids)
            if item.history is not None:
                if item.history.target_memory_id:
                    retained_ids.add(item.history.target_memory_id)
                retained_ids.update(item.history.conflict_memory_ids)
            if item.candidate_id is not None:
                retained_ids.update(
                    consulted_by_key.get((item.extraction_id, item.candidate_id), ())
                )

        filtered_versions = tuple(
            sorted(
                (record_id, version)
                for record_id, version in referenced_versions.items()
                if record_id in retained_ids
            )
        )
        filtered_domains = tuple(
            sorted(
                {canonicals[key].conflict_domain_key for key in surviving_keys if key in canonicals}
            )
        )
        surviving_prior_auth = tuple(
            entry for key in sorted(surviving_keys) for entry in prior_auth_by_key.get(key, ())
        )
        prior_auth_versions = tuple(
            sorted(
                {
                    (entry.record.memory_id, entry.evidence.source_id, entry.decision.version)
                    for entry in surviving_prior_auth
                }
            )
        )
        registry_versions = tuple(sorted(asdict(reports[0].versions).items()))
        lifecycle_versions = tuple(
            sorted(
                (subject.kind, subject.item_id, decision.version)
                for subject, decision in checks.observed.items()
            )
        )
        source_lineage = tuple(
            sorted(
                (
                    source.source_id,
                    source.content_digest.value if source.content_digest else None,
                )
                for source in snapshot.sources
            )
        )
        read_set = HistoryReadSet(
            target=checks.target,
            graph_generation=snapshot.graph_generation,
            access_versions=(
                checks.caller.access.grant_epoch or "",
                checks.caller.access.policy_version or "",
            ),
            lifecycle_versions=lifecycle_versions,
            registry_versions=registry_versions,
            admission_policy_version=HISTORY_ADMISSION_POLICY_VERSION,
            source_digest=original.digest,
            snapshot_digest=snapshot.digest(),
            record_versions=filtered_versions,
            source_lineage_versions=source_lineage,
            conflict_domain_keys=filtered_domains,
            prior_authorship_versions=prior_auth_versions,
        )
        return final_decisions, read_set, snapshot.graph_generation, surviving_prior_auth


def _validate_snapshot_integrity(
    snapshot: SemanticSnapshot | None,
    target: ScopedGraph,
    limits: SnapshotLimits,
) -> None:
    if snapshot is None:
        raise AdmissionHold("semantic_snapshot_unavailable")
    if snapshot.target != target:
        raise AdmissionHold("semantic_snapshot_scope_mismatch")
    if snapshot.records_capped or len(snapshot.records) > limits.max_records:
        raise AdmissionHold("semantic_snapshot_record_limit")
    if snapshot.history_edges_capped or len(snapshot.history_edges) > limits.max_history_edges:
        raise AdmissionHold("semantic_snapshot_history_edge_limit")
    if snapshot.mentions_capped or len(snapshot.mentions) > limits.max_mentions:
        raise AdmissionHold("semantic_snapshot_mention_limit")
    if snapshot.sources_capped or len(snapshot.sources) > limits.max_sources:
        raise AdmissionHold("semantic_snapshot_source_limit")
    if snapshot.lineage_depth_exceeded:
        raise AdmissionHold("source_lineage_depth_limit")
    if snapshot.lineage_cycle_detected:
        raise AdmissionHold("source_lineage_cycle")
    if snapshot.lineage_incomplete:
        raise AdmissionHold("source_lineage_incomplete")
    if not snapshot.complete:
        raise AdmissionHold("semantic_snapshot_incomplete")
    if any(record.scope_id != target.scope_id for record in snapshot.records):
        raise AdmissionHold("semantic_snapshot_scope_mismatch")
    if any(source.scope_id != target.scope_id for source in snapshot.sources):
        raise AdmissionHold("semantic_snapshot_scope_mismatch")
    record_ids = {record.memory_id for record in snapshot.records}
    for edge in snapshot.history_edges:
        if edge.prior_memory_id == edge.newer_memory_id:
            raise AdmissionHold("history_chain_cycle")
        if edge.prior_memory_id not in record_ids or edge.newer_memory_id not in record_ids:
            raise AdmissionHold("semantic_snapshot_incomplete")


def _validate_durable_references(
    checks: AdmissionChecks,
    item: CandidateAdmission,
    outcome: CandidateOutcome,
    records_by_id: dict[str, MemoryRecord],
    sources_by_id: dict[str, SourceItem],
    referenced_versions: dict[str, str],
) -> CandidateAdmission:
    ref_ids = tuple(
        dict.fromkeys(
            value.record_id
            for _, value, _ in candidate_roles(outcome)
            if isinstance(value, RecordReferenceValue)
        )
    )
    if not ref_ids:
        return item
    for record_id in ref_ids:
        target_record = records_by_id.get(record_id)
        if target_record is None:
            return replace(item, disposition="hold", reason="durable_reference_not_found")
        if target_record.scope_id != checks.target.scope_id:
            return replace(item, disposition="hold", reason="durable_reference_scope_mismatch")
        if target_record.record_type == RecordType.GENERIC.value:
            return replace(item, disposition="hold", reason="durable_reference_type_invalid")
        if target_record.validation_state is not ValidationState.VALIDATED:
            return replace(item, disposition="hold", reason="durable_reference_not_validated")
        decision = checks.inspect_lifecycle(LifecycleSubject("record", target_record.memory_id))
        if decision.coverage != "complete":
            return replace(item, disposition="hold", reason="lifecycle_coverage_incomplete")
        if (
            decision.suppressed is not False
            or decision.readable is not True
            or decision.retainable is not True
        ):
            return replace(
                item, disposition="hold", reason="durable_reference_lifecycle_restricted"
            )
        if decision.state is not target_record.lifecycle_state:
            return replace(item, disposition="hold", reason="durable_reference_lifecycle_mismatch")
        if decision.state is not LifecycleState.ACTIVE:
            return replace(item, disposition="hold", reason="durable_reference_inactive")
        for evidence_ref in target_record.source_refs:
            if evidence_ref.source_id not in sources_by_id:
                return replace(item, disposition="hold", reason="durable_reference_source_missing")
            source_decision = checks.inspect_lifecycle(
                LifecycleSubject("source", evidence_ref.source_id)
            )
            if source_decision.coverage != "complete":
                return replace(item, disposition="hold", reason="lifecycle_coverage_incomplete")
            if (
                source_decision.suppressed is not False
                or source_decision.readable is not True
                or source_decision.retainable is not True
                or source_decision.state is not LifecycleState.ACTIVE
            ):
                return replace(
                    item, disposition="hold", reason="durable_reference_source_restricted"
                )
        referenced_versions[target_record.memory_id] = record_version_digest(target_record)
    return replace(item, durable_reference_ids=ref_ids)


def _propagate_step2_holds(
    decisions: tuple[CandidateAdmission, ...],
) -> tuple[CandidateAdmission, ...]:
    items = list(decisions)
    changed = True
    while changed:
        changed = False
        held_keys = {
            (item.extraction_id, item.candidate_id)
            for item in items
            if item.candidate_id is not None and item.disposition != "eligible"
        }
        for idx, item in enumerate(items):
            if item.disposition == "eligible" and item.dependency_ids:
                if any((item.extraction_id, dep_id) in held_keys for dep_id in item.dependency_ids):
                    items[idx] = replace(
                        item,
                        disposition="hold",
                        reason="dependency_target_held",
                        dependency_ids=(),
                        durable_reference_ids=(),
                        history=None,
                    )
                    changed = True
    return tuple(items)


def _role_decisions_for_outcome(
    report: ExtractionReport,
    outcome: CandidateOutcome,
    resolved_mentions: dict[str, IdentityDecision],
) -> dict[int, IdentityDecision]:
    if not outcome.candidate_id:
        return {}
    evidence = report.evidence
    result: dict[int, IdentityDecision] = {}
    for index, (role, value, _) in enumerate(candidate_roles(outcome)):
        if (isinstance(value, EntityMentionValue) and value.entity_id is None) or (
            isinstance(value, HolderReference)
            and value.kind == "entity_mention"
            and value.entity_id is None
        ):
            mention_id = stable_application_id(
                "m8-mention",
                evidence.scope_id,
                evidence.source_id,
                evidence.source_digest.value,
                evidence.parser_run.run_id,
                report.request_id,
                outcome.candidate_id,
                str(index),
                role,
            )
            if mention_id in resolved_mentions:
                result[index] = resolved_mentions[mention_id]
    return result


def _hold_candidates(
    decisions: tuple[CandidateAdmission, ...], candidate_ids: Collection[str], reason: str
) -> tuple[CandidateAdmission, ...]:
    return tuple(
        replace(item, disposition="hold", reason=reason)
        if item.disposition == "eligible" and item.candidate_id in candidate_ids
        else item
        for item in decisions
    )


def _payload_roles_verified(
    outcome: CandidateOutcome,
    source_id: str,
    *,
    allow_durable_record_references: bool = False,
) -> bool:
    for _, value, _ in candidate_roles(outcome):
        if value is None or isinstance(value, LiteralValue):
            continue
        if allow_durable_record_references and isinstance(value, RecordReferenceValue):
            continue
        if isinstance(value, EntityMentionValue) and value.entity_id is None:
            continue
        if isinstance(value, HolderReference) and (
            (value.kind == "source" and value.source_id == source_id)
            or (value.kind == "entity_mention" and value.entity_id is None)
        ):
            continue
        return False
    return True


def _source_role_supported(
    decision: AuthorshipDecision | None, source: SourceItem, outcome: CandidateOutcome
) -> bool:
    if decision is None:
        return False
    provenance = source.provenance
    if (provenance.turn_id is not None and provenance.turn_id != decision.turn_id) or (
        provenance.source_system is not None and provenance.source_system != decision.source_system
    ):
        return False
    if decision.role == "user":
        return isinstance(decision.author, PrincipalContext) and provenance.actor_id in (
            None,
            decision.author.principal_id,
        )
    return (
        decision.role in {"imported", "tool", "assistant", "quoted"}
        and isinstance(outcome.payload, FactClaimPayload)
        and isinstance(decision.source_system, str)
        and bool(decision.source_system.strip())
        and decision.author is None
    )


def _identity_batch_bound(
    checks: AdmissionChecks, read: CallerContext, report: ExtractionReport, batch: IdentityBatch
) -> bool:
    fence = batch.fence
    evidence = report.evidence
    return (
        fence.target == checks.target
        and fence.principal == read.principal
        and fence.grant_epoch == read.access.grant_epoch
        and fence.access_policy_version == read.access.policy_version
        and (fence.source_id, fence.source_digest)
        == (evidence.source_id, evidence.source_digest.value)
        and fence.parser_run_id == evidence.parser_run.run_id
        and fence.parser_configuration_version == evidence.parser_run.configuration_version
        and fence.extraction_id == report.request_id
        and fence.extraction_versions == tuple(sorted(asdict(report.versions).items()))
        and fence.extraction_adapter
        == (report.adapter_name, report.adapter_version, report.adapter_model)
        and fence.extraction_response_sha256 == report.response_sha256
    )


def _verified_identity(
    mention: Mention,
    decisions: list[IdentityDecision],
    batch: IdentityBatch,
    coverage: SourceCoverage,
    checks: AdmissionChecks,
    *,
    review: MentionReview | None = None,
) -> str | None:
    if len(decisions) != 1:
        return None
    (item,) = decisions
    expected_mention = (
        replace(mention, identifier=review.identifier)
        if review is not None and review.identifier is not None
        else mention
    )
    if (
        item.mention != expected_mention
        or item.issues
        or not item.source_anchors
        or not item.decision_id
    ):
        return None
    if item.outcome is IdentityOutcome.PROPOSE_NEW and (
        coverage != "complete"
        or batch.issues
        or item.entity_id is not None
        or item.entity_type not in batch.fence.covered_entity_types
    ):
        return None
    if item.outcome is IdentityOutcome.MATCH_EXISTING and (
        not item.entity_id
        or not item.candidate_snapshot
        or set(batch.issues) - {"extraction_coverage_incomplete"}
    ):
        return None
    if item.outcome not in {IdentityOutcome.MATCH_EXISTING, IdentityOutcome.PROPOSE_NEW}:
        return None
    return (
        item.decision_id
        if checks.identity_reads((item.entity_id,) if item.entity_id else (), item.source_anchors)
        else None
    )


def _finish_candidate(
    candidate: CandidateAdmission,
    mentions: tuple[Mention, ...],
    resolved: dict[str, str | None],
    generation: int,
    expected_roles: int,
) -> CandidateAdmission:
    ids = tuple(
        resolved[item.mention_id]
        for item in mentions
        if item.candidate_id == candidate.candidate_id
    )
    if len(ids) != expected_roles or any(key is None for key in ids):
        return replace(candidate, disposition="hold", reason="identity_evidence_unverified")
    return replace(candidate, identities=ids, graph_generation=generation)
