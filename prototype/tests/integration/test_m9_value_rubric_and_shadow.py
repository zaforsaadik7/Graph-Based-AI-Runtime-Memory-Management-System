"""Integration tests for M9 Step 3: deterministic value rubric, shadow mode, P-14/P-09."""

from __future__ import annotations

import json
import os
import threading
from dataclasses import asdict
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from neo4j import GraphDatabase

from memory_service.core.admission.contracts import (
    AuthorshipDecision,
    AuthorshipKey,
    CandidateAdmission,
    HistoryProposal,
    LifecycleDecision,
)
from memory_service.core.admission.rubric import (
    RUBRIC_POLICY_VERSION,
    ExplicitIntentKey,
    ExplicitIntentSignal,
    RubricPolicy,
    ShadowBudget,
    evaluate_candidate_rubric,
)
from memory_service.core.admission.service import AdmissionService
from memory_service.core.admission.shadow import (
    SHADOW_ADMISSION_POLICY_VERSION,
    HmacShadowPseudonymizer,
    InMemoryShadowLogSink,
    PseudonymKeyRing,
    ShadowEvaluation,
    ShadowRetentionPolicy,
    ShadowSinkAuthorization,
)
from memory_service.core.admission.snapshot import (
    Neo4jSemanticSnapshotCatalog,
    SemanticSnapshot,
    SnapshotLimits,
)
from memory_service.core.contracts import (
    LifecycleState,
    Locator,
    Operation,
    Provenance,
    TimePrecision,
    ValidTime,
)
from memory_service.core.entity_resolution.models import Mention, ScopedGraph
from memory_service.core.entity_resolution.resolution import IdentityDecision, IdentityOutcome
from memory_service.core.extraction.evidence import EvidenceVerificationService
from memory_service.core.extraction.service import CandidateOutcome, ExtractionService
from memory_service.core.neo4j_intake import Neo4jIntakeRepository
from memory_service.core.neo4j_storage import (
    EntityNode,
    MemoryGraphNode,
    entity_node_properties,
    memory_graph_properties,
)
from memory_service.core.neo4j_target import is_local_bolt_uri
from memory_service.core.parsing.registry import build_default_registry
from memory_service.core.parsing.service import ParserService
from memory_service.core.record_schemas import (
    DiscourseAct,
    EntityMentionValue,
    FactClaimPayload,
    FactualityAssessment,
    FactualityDegree,
    FrameKind,
    GoalOrPlanPayload,
    HolderReference,
    LiteralValue,
    NamedArgument,
    PlanStatus,
    Polarity,
    PreferencePayload,
    PreferencePersistence,
    RecordType,
    SemanticFrame,
    UnknownArgumentValue,
    WorldMode,
)
from memory_service.core.source_intake import IntakeDeniedError, SourceIntakeService
from memory_service.core.source_store import ContentAddressedFileStore

from .test_m7_evidence_verification import _SCOPE, _turn
from .test_m7_evidence_verification import pipeline as pipeline
from .test_m7_offline_extraction import (
    _EXACT,
    _FACT,
    _PREFERENCE,
    _TRANSFER_REGISTRY,
    _event,
    _fact_payload,
    _plan,
    _preference,
    _propose,
    _transfer_fact,
)
from .test_m8_candidate_search import _TARGET
from .test_m9_dependency_and_graph_checks import _COMPLETED
from .test_m9_history_snapshot import _StubSnapshotCatalog
from .test_m9_preliminary_admission import _AUTHOR, _NOW, _Adapter, _Scenario
from .test_m9_step2_live_handoff import _transfer_resolver
from .test_neo4j_source_intake import _caller

_KEY_V1 = b"k1-test-shadow-pseudonym-key-32b!"
_KEY_V2 = b"k2-rotated-shadow-pseudonym-32by!"
_LOC = Locator(kind="utf8_byte_range", coordinates={"byte_start": 0, "byte_end": 10})

_RETENTION_POLICY = ShadowRetentionPolicy(
    policy_version="p09-p14-test-retention.v1",
    policy_approval_reference="test-fixture:trusted-config-approval-ref",
    ttl_days=7,
)


def _pseudonymizer(active: str = "key-v1", *, include_v2: bool = False) -> HmacShadowPseudonymizer:
    keys = {"key-v1": _KEY_V1}
    if include_v2 or active == "key-v2":
        keys["key-v2"] = _KEY_V2
    return HmacShadowPseudonymizer(PseudonymKeyRing(active_key_id=active, keys=keys))


def _test_caller(scope_id: str = _SCOPE, operation: Operation = Operation.MEMORY_WRITE):
    return _caller(frozenset({scope_id}), operation=operation)


def _allow_sink(*, now: datetime = _NOW):
    def _auth(caller, target, purpose, req_sink_id, *, timeout):
        return ShadowSinkAuthorization(
            authorized=True,
            purpose=purpose,
            sink_id=req_sink_id,
            scope_id=target.scope_id,
            grant_epoch=caller.access.grant_epoch or "",
            policy_version=caller.access.policy_version or "",
            expires_at_utc=now + timedelta(hours=1),
        )

    return _auth


def _shadow_json(evaluation) -> str:
    return json.dumps(asdict(evaluation), default=str, sort_keys=True)


def _make_authorship(role: str = "user") -> AuthorshipDecision:
    key = AuthorshipKey(_SCOPE, "src-unit", "a" * 64, _LOC, "v1")
    return AuthorshipDecision(
        key=key,
        role=role,  # type: ignore[arg-type]
        version="auth.v1",
        author=_AUTHOR if role == "user" else None,
        source_system="chat-app" if role != "user" else None,
        turn_id="turn-1" if role == "user" else None,
    )


def _make_candidate(
    *,
    disposition: str = "eligible",
    reason: str = "evidence_and_authorship_verified",
    role: str = "user",
    history: HistoryProposal | None = None,
) -> CandidateAdmission:
    return CandidateAdmission(
        extraction_id="ext-1",
        candidate_id="cand-1",
        disposition=disposition,  # type: ignore[arg-type]
        reason=reason,
        authorship=_make_authorship(role),
        identities=("id-1",),
        graph_generation=7,
        history=history,
    )


def _make_outcome(
    record_type: RecordType,
    payload: object,
    *,
    status: str = "eligible",
    valid_time: ValidTime | None = None,
) -> CandidateOutcome:
    return CandidateOutcome(
        candidate_id="cand-1",
        record_type=record_type,
        status=status,  # type: ignore[arg-type]
        reason="ok",
        interpretation_kind="direct",
        payload=payload,
        valid_time=valid_time,
    )


def _fact_claim_payload(
    *,
    world_mode: WorldMode = WorldMode.ACTUAL_WORLD,
    degree: FactualityDegree = FactualityDegree.CERTAIN,
    polarity: Polarity = Polarity.POSITIVE,
    discourse_act: DiscourseAct | None = DiscourseAct.ASSERTION,
    extra_assessment: FactualityAssessment | None = None,
) -> FactClaimPayload:
    assessments = [
        FactualityAssessment(
            holder_ref=HolderReference(kind="entity_mention", text="Maya"),
            factuality_degree=degree,
            polarity=polarity,
        )
    ]
    if extra_assessment is not None:
        assessments.append(extra_assessment)
    return FactClaimPayload(
        proposition=SemanticFrame(
            kind=FrameKind.BINARY_RELATION,
            predicate_text="USES",
            arguments=(
                NamedArgument(role="subject", value=EntityMentionValue(text="Project Atlas")),
                NamedArgument(role="object", value=EntityMentionValue(text="Python")),
            ),
        ),
        factuality_assessments=tuple(assessments),
        world_mode=world_mode,
        discourse_act=discourse_act,
    )


def _make_scenario(
    intake: SourceIntakeService,
    *,
    text: str,
    proposals,
    use_transfer_registry: bool = False,
) -> _Scenario:
    scenario = _Scenario(intake, text=text, proposals=proposals, real_windows=False)
    if use_transfer_registry:
        parser = ParserService(
            intake,
            build_default_registry(),
            test_adapter_executor=lambda adapter, body, context: adapter.parse(body, context),
        )
        scenario.extractor = ExtractionService(
            EvidenceVerificationService(intake, parser),
            scenario.adapter,
            relation_registry=_TRANSFER_REGISTRY,
        )
    return scenario


def _completed_plan_payload(completion_record_id: str = "c1") -> dict:
    return {
        "owner_ref": {"kind": "entity_mention", "text": "Maya"},
        "action": "transfer 100 taka to Rafi",
        "target": {"kind": "entity_mention", "text": "Rafi"},
        "status": "completed",
        "completion_record_id": completion_record_id,
    }


def _fresh_intake(tmp_path: Path, tag: str) -> SourceIntakeService:
    from .test_m6_source_intake_integration import _MemoryRepository

    return SourceIntakeService(
        ContentAddressedFileStore(
            tmp_path / f"blobs-{tag}", repository_root=Path(__file__).parents[3]
        ),
        _MemoryRepository(),
    )


# ---------------------------------------------------------------------------
# 1. All 5 record families, complete_empty, & Step-1-only shadow mode
# ---------------------------------------------------------------------------


def test_shadow_all_five_record_families_complete_empty_and_step1_only(
    tmp_path: Path,
) -> None:
    resolver, reviews = _transfer_resolver()
    snapshot = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(),
        history_edges=(),
        mentions=(),
        sources=(),
        complete=True,
    )
    catalog = _StubSnapshotCatalog(snapshot)

    def _run(
        tag: str,
        text: str,
        proposals,
        *,
        use_snapshot: bool = True,
        use_transfer_registry: bool = False,
    ):
        intake = _fresh_intake(tmp_path, tag)
        scenario = _make_scenario(
            intake, text=text, proposals=proposals, use_transfer_registry=use_transfer_registry
        )
        reg = _TRANSFER_REGISTRY if use_transfer_registry else None
        pseudo = _pseudonymizer()
        with InMemoryShadowLogSink(
            "sink-step3", sweep_interval_seconds=60.0, utcnow=lambda: _NOW
        ) as sink:
            base_kwargs = dict(
                authorize=scenario.authorize,
                lifecycle=scenario.lifecycle,
                authorship=scenario.authorship,
                review_mentions=reviews,
                snapshot_catalog=catalog if use_snapshot else None,
                relation_registry=reg,
                utcnow=lambda: _NOW,
            )
            active_only = AdmissionService(intake, scenario.extractor, resolver, **base_kwargs)
            shadow_svc = AdmissionService(
                intake,
                scenario.extractor,
                resolver,
                admission_mode="shadow",
                shadow_pseudonymizer=pseudo,
                shadow_retention_policy=_RETENTION_POLICY,
                shadow_sink=sink,
                authorize_shadow_sink=_allow_sink(),
                **base_kwargs,
            )
            caller = _test_caller(_SCOPE)
            r_active = active_only.evaluate(
                caller=caller, target=_TARGET, intake_id=scenario.receipt.intake_id
            )
            r_shadow = shadow_svc.evaluate(
                caller=caller, target=_TARGET, intake_id=scenario.receipt.intake_id
            )
            summary = sink.aggregate_summary()
            # Active Stage 1 result must be 100% identical
            assert r_active.shadow is None
            assert r_shadow.status == r_active.status
            assert r_shadow.reason == r_active.reason
            assert r_shadow.decisions == r_active.decisions
            assert r_shadow.policy_version == r_active.policy_version
            assert r_shadow.read_set == r_active.read_set
            return r_shadow, summary

    # 1. FactClaim (with Step 2 snapshot)
    r_fact, _ = _run(
        "fact",
        _FACT,
        lambda units: (
            _propose(
                "fact_claim",
                units[0].text,
                _fact_payload("Project Atlas", "Python", "USES"),
                candidate_id="c-fact",
                unit_id=units[0].unit_id,
            ),
        ),
    )
    assert r_fact.status == "eligible"
    assert r_fact.shadow is not None
    assert r_fact.shadow.sink_emitted is True
    c_fact = r_fact.shadow.comparisons[0]
    assert c_fact.record_type is RecordType.FACT_CLAIM
    assert c_fact.shadow_outcome == "promote"
    assert c_fact.shadow_action == "promote_new"
    assert c_fact.preserved_history_action == "new_record"
    assert c_fact.assessment.advisory_status == "disabled_step3"
    assert c_fact.assessment.signals.future_utility is None
    assert c_fact.agrees_with_active is True

    # 2. Event + 4. GoalOrPlan (COMPLETED linked to verified transfer fact)
    r_evt_plan, _ = _run(
        "event_plan",
        _COMPLETED,
        lambda units: (
            _transfer_fact(units[0].text, valid_time=_EXACT, unit_id=units[0].unit_id),
            _event(units[0].text, unit_id=units[0].unit_id),
            _plan(units[0].text, completed=True, unit_id=units[0].unit_id),
        ),
        use_transfer_registry=True,
    )
    assert r_evt_plan.status == "eligible"
    assert r_evt_plan.shadow is not None
    evt_comp = [c for c in r_evt_plan.shadow.comparisons if c.record_type is RecordType.EVENT][0]
    assert evt_comp.shadow_outcome == "promote"
    assert evt_comp.shadow_action == "promote_new"
    assert evt_comp.agrees_with_active is True
    plan_comp = [
        c for c in r_evt_plan.shadow.comparisons if c.record_type is RecordType.GOAL_OR_PLAN
    ][0]
    assert plan_comp.shadow_outcome == "promote"
    assert plan_comp.agrees_with_active is True

    # 3. Preference (CONTEXTUAL)
    r_pref, _ = _run(
        "pref",
        _PREFERENCE,
        lambda units: (
            _propose(
                "preference",
                units[0].text,
                _preference()["payload"],
                candidate_id="c-pref",
                unit_id=units[0].unit_id,
            ),
        ),
    )
    assert r_pref.status == "eligible"
    assert r_pref.shadow is not None
    c_pref = r_pref.shadow.comparisons[0]
    assert c_pref.record_type is RecordType.PREFERENCE
    assert c_pref.shadow_outcome == "promote"
    assert c_pref.agrees_with_active is True

    # 5. GenericRecord (source_only pass-through, never scored)
    r_gen, _ = _run(
        "generic",
        _FACT,
        lambda units: (
            _propose(
                "generic",
                units[0].text,
                {"reason": "source_only", "candidate_type": None, "interpreted_content": None},
                candidate_id="c-gen",
                unit_id=units[0].unit_id,
            ),
        ),
    )
    assert r_gen.status == "source_only"
    assert r_gen.shadow is not None
    c_gen = r_gen.shadow.comparisons[0]
    assert c_gen.shadow_outcome == "source_only"
    assert c_gen.shadow_action == "source_only"
    assert c_gen.assessment.deterministic_score is None
    assert "generic_record_source_only" in c_gen.shadow_reason_codes
    assert c_gen.agrees_with_active is True

    # 6. complete_empty (0 candidates)
    r_empty, sum_empty = _run("empty", _FACT, lambda units: ())
    assert r_empty.status == "complete_empty"
    assert r_empty.shadow is not None
    assert r_empty.shadow.comparisons == ()
    assert r_empty.shadow.summary_counts.total_candidates == 0
    assert sum_empty.retained_evaluations == 1

    # 7. Step-1-only (snapshot_catalog=None): novelty excluded, no spurious low-coverage hold
    r_step1, _ = _run(
        "step1",
        _FACT,
        lambda units: (
            _propose(
                "fact_claim",
                units[0].text,
                _fact_payload("Project Atlas", "Python", "USES"),
                candidate_id="c-s1",
                unit_id=units[0].unit_id,
            ),
        ),
        use_snapshot=False,
    )
    assert r_step1.status == "eligible"
    assert r_step1.shadow is not None
    c_s1 = r_step1.shadow.comparisons[0]
    assert c_s1.assessment.signals.novelty is None
    assert c_s1.assessment.coverage_ratio == 1.0
    assert c_s1.shadow_outcome == "promote"
    assert c_s1.shadow_action == "promote_new"
    assert c_s1.preserved_history_action is None
    assert c_s1.agrees_with_active is True


# ---------------------------------------------------------------------------
# 2. Cross-scope unlinkability & key rotation P-09 purge
# ---------------------------------------------------------------------------


def test_cross_scope_unlinkability_and_key_rotation_p09_purge() -> None:
    p1 = _pseudonymizer("key-v1")
    for label, val in (
        ("graph", "shared-graph-id"),
        ("source", "shared-source-id"),
        ("source_digest", "f" * 64),
        ("extraction", "shared-ext-id"),
        ("candidate", "shared-cand-id"),
    ):
        assert p1.scoped_ref("scope-alpha", label, val) != p1.scoped_ref("scope-beta", label, val)
    assert p1.scope_ref("scope-alpha") != p1.scope_ref("scope-beta")

    p_rot = _pseudonymizer("key-v2", include_v2=True)
    assert "k1-test" not in repr(p_rot._ring)

    def _eval(pseudo: HmacShadowPseudonymizer, scope_id: str, source_id: str) -> ShadowEvaluation:
        return ShadowEvaluation(
            shadow_policy_version=SHADOW_ADMISSION_POLICY_VERSION,
            rubric_policy_version=RUBRIC_POLICY_VERSION,
            pseudonym_key_id=pseudo.active_key_id,
            scope_ref=pseudo.scope_ref(scope_id),
            graph_ref=pseudo.scoped_ref(scope_id, "graph", "g1"),
            source_ref=pseudo.scoped_ref(scope_id, "source", source_id),
            source_digest_ref=pseudo.scoped_ref(scope_id, "source_digest", "d" * 64),
            recorded_at_utc=_NOW,
            expires_at_utc=_NOW + timedelta(days=7),
            retention_policy_version=_RETENTION_POLICY.policy_version,
            retention_approval_reference=_RETENTION_POLICY.policy_approval_reference,
            retention_ttl_days=_RETENTION_POLICY.ttl_days,
        )

    with InMemoryShadowLogSink(
        "sink-rot", sweep_interval_seconds=60.0, utcnow=lambda: _NOW
    ) as sink:
        sink.record(_eval(p1, "scope-alpha", "src-1"))
        sink.record(_eval(p1, "scope-alpha", "src-2"))
        sink.record(_eval(p1, "scope-beta", "src-1"))
        sink.record(_eval(p_rot, "scope-alpha", "src-1"))
        sink.record(_eval(p_rot, "scope-beta", "src-1"))
        assert sink.count() == 5

        removed_src = sink.purge_for_source(
            p_rot.all_scope_refs("scope-alpha"),
            p_rot.all_source_refs("scope-alpha", "src-1"),
            reason="p09_source_delete",
        )
        assert removed_src == 2
        assert sink.source_purged_count == 2
        assert sink.count() == 3

        removed_scope = sink.purge_for_scope(
            p_rot.all_scope_refs("scope-alpha"), reason="p09_scope_delete"
        )
        assert removed_scope == 1
        assert sink.scope_purged_count == 1
        assert sink.count() == 2


# ---------------------------------------------------------------------------
# 3. Retention policy fail-closed & mandatory idle-expiry sweeper
# ---------------------------------------------------------------------------


def test_shadow_retention_policy_fail_closed_and_mandatory_idle_expiry_sweep(
    pipeline: tuple[SourceIntakeService, object],
) -> None:
    with pytest.raises(TypeError):
        InMemoryShadowLogSink("s1")  # type: ignore[call-arg]
    for bad in (None, 0, -1.0, True, float("nan"), float("inf"), 301.0):
        with pytest.raises(ValueError):
            InMemoryShadowLogSink("s1", sweep_interval_seconds=bad)  # type: ignore[arg-type]

    with pytest.raises(TypeError):
        ShadowRetentionPolicy()  # type: ignore[call-arg]
    with pytest.raises(ValueError):
        ShadowRetentionPolicy("v1", "ref", True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        ShadowRetentionPolicy("v1", " ", 7)

    intake, _ = pipeline
    resolver, reviews = _transfer_resolver()
    scenario = _make_scenario(
        intake,
        text=_FACT,
        proposals=lambda units: (
            _propose(
                "fact_claim",
                units[0].text,
                _fact_payload("Project Atlas", "Python", "USES"),
                candidate_id="c-ret",
                unit_id=units[0].unit_id,
            ),
        ),
    )
    caller = _test_caller(_SCOPE)

    with InMemoryShadowLogSink(
        "sink-no-ret", sweep_interval_seconds=60.0, utcnow=lambda: _NOW
    ) as sink:
        svc = AdmissionService(
            intake,
            scenario.extractor,
            resolver,
            authorize=scenario.authorize,
            lifecycle=scenario.lifecycle,
            authorship=scenario.authorship,
            review_mentions=reviews,
            admission_mode="shadow",
            shadow_pseudonymizer=_pseudonymizer(),
            shadow_retention_policy=None,
            shadow_sink=sink,
            authorize_shadow_sink=_allow_sink(),
            utcnow=lambda: _NOW,
        )
        res = svc.evaluate(caller=caller, target=_TARGET, intake_id=scenario.receipt.intake_id)
        assert res.status == "eligible"
        assert res.shadow is not None
        assert res.shadow.sink_authorized is False
        assert res.shadow.sink_emitted is False
        assert res.shadow.sink_denied_reason == "retention_policy_unconfigured"
        assert sink.count() == 0

    current_time = [_NOW]
    with InMemoryShadowLogSink(
        "sink-idle",
        sweep_interval_seconds=0.05,
        utcnow=lambda: current_time[0],
    ) as sink:
        svc_ok = AdmissionService(
            intake,
            scenario.extractor,
            resolver,
            authorize=scenario.authorize,
            lifecycle=scenario.lifecycle,
            authorship=scenario.authorship,
            review_mentions=reviews,
            admission_mode="shadow",
            shadow_pseudonymizer=_pseudonymizer(),
            shadow_retention_policy=_RETENTION_POLICY,
            shadow_sink=sink,
            authorize_shadow_sink=_allow_sink(),
            utcnow=lambda: current_time[0],
        )
        res_ok = svc_ok.evaluate(
            caller=caller, target=_TARGET, intake_id=scenario.receipt.intake_id
        )
        assert res_ok.shadow is not None and res_ok.shadow.sink_emitted is True
        assert sink.raw_entry_count_without_sweep() == 1

        agg_before = sink.aggregate_summary()
        assert agg_before.retained_evaluations == 1
        assert agg_before.summary.total_candidates == 1

        # Deterministic pre-expiry sweep: entry remains retained before TTL expires
        pre_baseline = sink.sweep_cycles
        pre_done = sink.wait_for_sweep_cycles(1, after_cycle=pre_baseline, timeout=2.0)
        assert pre_done >= pre_baseline + 1
        assert sink.raw_entry_count_without_sweep() == 1
        assert sink.expired_purged_count == 0

        # Advance clock past TTL, then capture post_baseline under lock (no pre-advance race)
        current_time[0] = _NOW + timedelta(days=8)
        post_baseline = sink.sweep_cycles
        post_done = sink.wait_for_sweep_cycles(1, after_cycle=post_baseline, timeout=2.0)
        assert post_done >= post_baseline + 1
        assert sink.raw_entry_count_without_sweep() == 0
        assert sink.expired_purged_count == 1

    # Post-close: idempotent close(), rejects record()
    sink.close()
    with pytest.raises(RuntimeError, match="shadow_sink_closed"):
        sink.record(res_ok.shadow)

    # wait_for_sweep_cycles argument validation, timeout return, and close() early wakeup
    with InMemoryShadowLogSink(
        "sink-wait-tests", sweep_interval_seconds=60.0, utcnow=lambda: _NOW
    ) as slow_sink:
        with pytest.raises(ValueError, match="min_cycles"):
            slow_sink.wait_for_sweep_cycles(0, timeout=0.1)
        with pytest.raises(ValueError, match="min_cycles"):
            slow_sink.wait_for_sweep_cycles(True, timeout=0.1)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="after_cycle"):
            slow_sink.wait_for_sweep_cycles(1, after_cycle=-1, timeout=0.1)
        with pytest.raises(ValueError, match="timeout"):
            slow_sink.wait_for_sweep_cycles(1, timeout=0.0)
        assert slow_sink.wait_for_sweep_cycles(1, after_cycle=0, timeout=0.02) == 0

        woke = threading.Event()

        def _waiter() -> None:
            slow_sink.wait_for_sweep_cycles(10, after_cycle=0, timeout=30.0)
            woke.set()

        t = threading.Thread(target=_waiter, daemon=True)
        t.start()
        slow_sink.close()
        assert woke.wait(timeout=2.0) is True
        t.join(timeout=2.0)


# ---------------------------------------------------------------------------
# 4. Sink authorization fail-closed & content-minimal privacy
# ---------------------------------------------------------------------------


def test_shadow_sink_authorization_and_content_minimal_privacy(
    pipeline: tuple[SourceIntakeService, object],
) -> None:
    intake, _ = pipeline
    resolver, reviews = _transfer_resolver()
    pref_dict = _preference()["payload"]
    scenario = _make_scenario(
        intake,
        text=_PREFERENCE,
        proposals=lambda units: (
            _propose(
                "preference",
                units[0].text,
                pref_dict,
                candidate_id="c-priv",
                unit_id=units[0].unit_id,
            ),
        ),
    )
    caller = _test_caller(_SCOPE)

    with pytest.raises(ValueError, match="shadow_pseudonymizer"):
        AdmissionService(
            intake,
            scenario.extractor,
            resolver,
            authorize=scenario.authorize,
            lifecycle=scenario.lifecycle,
            authorship=scenario.authorship,
            admission_mode="shadow",
        )
    with pytest.raises(ValueError, match="admission_mode"):
        AdmissionService(
            intake,
            scenario.extractor,
            resolver,
            authorize=scenario.authorize,
            lifecycle=scenario.lifecycle,
            authorship=scenario.authorship,
            admission_mode="enforced",  # type: ignore[arg-type]
        )

    with InMemoryShadowLogSink(
        "sink-auth", sweep_interval_seconds=60.0, utcnow=lambda: _NOW
    ) as sink:
        svc_unauth = AdmissionService(
            intake,
            scenario.extractor,
            resolver,
            authorize=scenario.authorize,
            lifecycle=scenario.lifecycle,
            authorship=scenario.authorship,
            review_mentions=reviews,
            admission_mode="shadow",
            shadow_pseudonymizer=_pseudonymizer(),
            shadow_retention_policy=_RETENTION_POLICY,
            shadow_sink=sink,
            authorize_shadow_sink=None,
            utcnow=lambda: _NOW,
        )
        res_u = svc_unauth.evaluate(
            caller=caller, target=_TARGET, intake_id=scenario.receipt.intake_id
        )
        assert res_u.status == "eligible"
        assert res_u.shadow is not None
        assert res_u.shadow.sink_emitted is False
        assert res_u.shadow.sink_denied_reason == "sink_authorization_unconfigured"
        assert sink.count() == 0

        def _deny(c, t, purpose, sink_id, *, timeout):
            return ShadowSinkAuthorization(
                authorized=False,
                purpose=purpose,
                sink_id=sink_id,
                scope_id=t.scope_id,
                grant_epoch=c.access.grant_epoch or "",
                policy_version=c.access.policy_version or "",
                reason="sink_not_approved_for_scope",
            )

        svc_denied = AdmissionService(
            intake,
            scenario.extractor,
            resolver,
            authorize=scenario.authorize,
            lifecycle=scenario.lifecycle,
            authorship=scenario.authorship,
            review_mentions=reviews,
            admission_mode="shadow",
            shadow_pseudonymizer=_pseudonymizer(),
            shadow_retention_policy=_RETENTION_POLICY,
            shadow_sink=sink,
            authorize_shadow_sink=_deny,
            utcnow=lambda: _NOW,
        )
        res_d = svc_denied.evaluate(
            caller=caller, target=_TARGET, intake_id=scenario.receipt.intake_id
        )
        assert res_d.status == "eligible"
        assert res_d.shadow is not None
        assert res_d.shadow.sink_emitted is False
        assert res_d.shadow.sink_denied_reason == "sink_not_approved_for_scope"
        assert sink.count() == 0

        svc_ok = AdmissionService(
            intake,
            scenario.extractor,
            resolver,
            authorize=scenario.authorize,
            lifecycle=scenario.lifecycle,
            authorship=scenario.authorship,
            review_mentions=reviews,
            admission_mode="shadow",
            shadow_pseudonymizer=_pseudonymizer(),
            shadow_retention_policy=_RETENTION_POLICY,
            shadow_sink=sink,
            authorize_shadow_sink=_allow_sink(),
            utcnow=lambda: _NOW,
        )
        res_ok = svc_ok.evaluate(
            caller=caller, target=_TARGET, intake_id=scenario.receipt.intake_id
        )
        assert res_ok.shadow is not None and res_ok.shadow.sink_emitted is True
        blob = _shadow_json(sink.records()[0])
        for forbidden in (
            _TARGET.scope_id,
            _TARGET.graph_id,
            scenario.receipt.source_id,
            res_ok.source_digest,
            res_ok.decisions[0].extraction_id,
            res_ok.decisions[0].candidate_id,
            _AUTHOR.principal_id,
            _PREFERENCE,
            pref_dict["source_wording"],
            "Maya",
        ):
            assert forbidden not in blob

    class _FailingSink:
        sink_id = "sink-boom"

        def record(self, evaluation) -> None:
            raise RuntimeError("RAW_SECRET_EXCEPTION_TEXT_8822")

        def purge_expired(self, now=None) -> int:
            return 0

        def purge_for_scope(self, scope_refs, *, reason: str) -> int:
            return 0

        def purge_for_source(self, scope_refs, source_refs, *, reason: str) -> int:
            return 0

    svc_boom = AdmissionService(
        intake,
        scenario.extractor,
        resolver,
        authorize=scenario.authorize,
        lifecycle=scenario.lifecycle,
        authorship=scenario.authorship,
        review_mentions=reviews,
        admission_mode="shadow",
        shadow_pseudonymizer=_pseudonymizer(),
        shadow_retention_policy=_RETENTION_POLICY,
        shadow_sink=_FailingSink(),
        authorize_shadow_sink=_allow_sink(),
        utcnow=lambda: _NOW,
    )
    res_b = svc_boom.evaluate(caller=caller, target=_TARGET, intake_id=scenario.receipt.intake_id)
    assert res_b.status == "eligible"
    assert res_b.shadow is not None
    assert res_b.shadow.sink_error_occurred is True
    assert res_b.shadow.sink_emitted is False
    assert "RAW_SECRET_EXCEPTION_TEXT_8822" not in _shadow_json(res_b.shadow)


# ---------------------------------------------------------------------------
# 5. Ordinary ASSERTION/INSTRUCTION vs shadow-only ExplicitIntentSignal
# ---------------------------------------------------------------------------


def test_ordinary_assertion_instruction_no_boost_and_explicit_intent_shadow_only(
    pipeline: tuple[SourceIntakeService, object],
) -> None:
    policy = RubricPolicy()
    for act in (DiscourseAct.ASSERTION, DiscourseAct.INSTRUCTION, None):
        payload = _fact_claim_payload(discourse_act=act)
        assmt = evaluate_candidate_rubric(
            extraction_ref="ext-ref",
            candidate_ref="cand-ref",
            candidate=_make_candidate(),
            outcome=_make_outcome(RecordType.FACT_CLAIM, payload),
            role_decisions={},
            snapshot_available=False,
            policy=policy,
            explicit_intent=None,
        )
        assert assmt.signals.user_intent_and_salience is None

    one_time_pref = PreferencePayload(
        holder_ref=HolderReference(kind="entity_mention", text="Maya"),
        target=NamedArgument(role="target", value=LiteralValue(value="beverage")),
        preferred_value=LiteralValue(value="iced_tea"),
        source_wording="I want iced tea today",
        persistence=PreferencePersistence.ONE_TIME,
    )
    assmt_no_intent = evaluate_candidate_rubric(
        extraction_ref="ext-ref",
        candidate_ref="cand-ref",
        candidate=_make_candidate(),
        outcome=_make_outcome(RecordType.PREFERENCE, one_time_pref),
        role_decisions={},
        snapshot_available=False,
        policy=policy,
        explicit_intent=None,
    )
    assert assmt_no_intent.outcome == "source_only"
    assert "one_time_preference_source_only" in assmt_no_intent.reason_codes

    assmt_with_intent = evaluate_candidate_rubric(
        extraction_ref="ext-ref",
        candidate_ref="cand-ref",
        candidate=_make_candidate(),
        outcome=_make_outcome(RecordType.PREFERENCE, one_time_pref),
        role_decisions={},
        snapshot_available=False,
        policy=policy,
        explicit_intent=ExplicitIntentSignal(
            key=ExplicitIntentKey(_SCOPE, "src-unit", "a" * 64, "ext-1", "cand-1"),
            intent_kind="remember",
            version="intent.v1",
        ),
    )
    assert assmt_with_intent.outcome == "promote"
    assert assmt_with_intent.signals.user_intent_and_salience == 0.15

    # Full M5->M9 pipeline: explicit remember boosts shadow outcome (from uncertain hold -> promote
    # under stricter threshold) while active M9 stays identical, and never rescues Stage 1 hold.
    intake, _ = pipeline
    resolver, reviews = _transfer_resolver()
    pref_dict = _preference()["payload"]
    scenario = _make_scenario(
        intake,
        text=_PREFERENCE,
        proposals=lambda units: (
            _propose(
                "preference",
                units[0].text,
                pref_dict,
                candidate_id="c-ot",
                unit_id=units[0].unit_id,
            ),
        ),
    )
    caller = _test_caller(_SCOPE)
    strict_policy = RubricPolicy(promote_threshold=0.80, hold_band_low=0.50)

    def _remember_provider(c, t, key: ExplicitIntentKey, *, timeout):
        return ExplicitIntentSignal(key=key, intent_kind="remember", version="intent.v1")

    base = AdmissionService(
        intake,
        scenario.extractor,
        resolver,
        authorize=scenario.authorize,
        lifecycle=scenario.lifecycle,
        authorship=scenario.authorship,
        review_mentions=reviews,
        utcnow=lambda: _NOW,
    )
    shadow_no_intent = AdmissionService(
        intake,
        scenario.extractor,
        resolver,
        authorize=scenario.authorize,
        lifecycle=scenario.lifecycle,
        authorship=scenario.authorship,
        review_mentions=reviews,
        admission_mode="shadow",
        rubric_policy=strict_policy,
        shadow_pseudonymizer=_pseudonymizer(),
        utcnow=lambda: _NOW,
    )
    shadow_with_intent = AdmissionService(
        intake,
        scenario.extractor,
        resolver,
        authorize=scenario.authorize,
        lifecycle=scenario.lifecycle,
        authorship=scenario.authorship,
        review_mentions=reviews,
        admission_mode="shadow",
        rubric_policy=strict_policy,
        shadow_pseudonymizer=_pseudonymizer(),
        explicit_intent=_remember_provider,
        utcnow=lambda: _NOW,
    )
    r_base = base.evaluate(caller=caller, target=_TARGET, intake_id=scenario.receipt.intake_id)
    r_no = shadow_no_intent.evaluate(
        caller=caller, target=_TARGET, intake_id=scenario.receipt.intake_id
    )
    r_sh = shadow_with_intent.evaluate(
        caller=caller, target=_TARGET, intake_id=scenario.receipt.intake_id
    )
    assert r_sh.status == r_no.status == r_base.status == "eligible"
    assert r_sh.decisions == r_no.decisions == r_base.decisions
    assert r_no.shadow is not None and r_no.shadow.comparisons[0].shadow_outcome == "hold"
    assert r_sh.shadow is not None
    assert r_sh.shadow.comparisons[0].shadow_outcome == "promote"
    assert r_sh.shadow.comparisons[0].assessment.signals.user_intent_and_salience == 0.15

    # Stage 1 hold + explicit remember -> stays HOLD in active & shadow!
    shadow_held = AdmissionService(
        intake,
        scenario.extractor,
        resolver,
        authorize=scenario.authorize,
        lifecycle=scenario.lifecycle,
        authorship=lambda c, k, *, timeout: None,
        review_mentions=reviews,
        admission_mode="shadow",
        rubric_policy=strict_policy,
        shadow_pseudonymizer=_pseudonymizer(),
        explicit_intent=_remember_provider,
        utcnow=lambda: _NOW,
    )
    r_held = shadow_held.evaluate(
        caller=caller, target=_TARGET, intake_id=scenario.receipt.intake_id
    )
    assert r_held.status == "hold"
    assert r_held.shadow is not None
    assert r_held.shadow.comparisons[0].shadow_outcome == "hold"
    assert "stage1_hold_preserved" in r_held.shadow.comparisons[0].shadow_reason_codes

    # Binding mismatch fails closed (ignored -> stays shadow hold under strict_policy)
    def _bad_binding(c, t, key: ExplicitIntentKey, *, timeout):
        wrong = ExplicitIntentKey(
            key.scope_id, key.source_id, "0" * 64, key.extraction_id, key.candidate_id
        )
        return ExplicitIntentSignal(key=wrong, intent_kind="remember", version="intent.v1")

    shadow_bad = AdmissionService(
        intake,
        scenario.extractor,
        resolver,
        authorize=scenario.authorize,
        lifecycle=scenario.lifecycle,
        authorship=scenario.authorship,
        review_mentions=reviews,
        admission_mode="shadow",
        rubric_policy=strict_policy,
        shadow_pseudonymizer=_pseudonymizer(),
        explicit_intent=_bad_binding,
        utcnow=lambda: _NOW,
    )
    r_bad = shadow_bad.evaluate(caller=caller, target=_TARGET, intake_id=scenario.receipt.intake_id)
    assert r_bad.shadow is not None
    assert r_bad.shadow.comparisons[0].shadow_outcome == "hold"
    assert r_bad.shadow.comparisons[0].assessment.signals.user_intent_and_salience is None


# ---------------------------------------------------------------------------
# 6. History action preservation & disputed_record < 0.45 precedence
# ---------------------------------------------------------------------------


def test_history_action_preservation_and_disputed_record_below_045_holds() -> None:
    policy = RubricPolicy()
    strong_fact = _fact_claim_payload()

    for hist_action, expected_shadow_action in (
        ("update_prior", "promote_update_prior"),
        ("extend_prior", "promote_extend_prior"),
        ("historical_record", "promote_historical"),
        ("disputed_record", "preserve_disputed"),
    ):
        assmt = evaluate_candidate_rubric(
            extraction_ref="ext-ref",
            candidate_ref="cand-ref",
            candidate=_make_candidate(
                role="user",
                history=HistoryProposal(action=hist_action, reason="test"),  # type: ignore[arg-type]
            ),
            outcome=_make_outcome(RecordType.FACT_CLAIM, strong_fact),
            role_decisions={},
            snapshot_available=True,
            policy=policy,
        )
        assert assmt.outcome == "promote"
        assert assmt.shadow_action == expected_shadow_action
        assert assmt.preserved_history_action == hist_action
        if hist_action == "disputed_record":
            assert assmt.shadow_action != "promote_new"

    # Disputed record scoring < 0.45 MUST produce shadow HOLD (never source_only or promote_new)
    weak_fact = FactClaimPayload(
        proposition=SemanticFrame(
            kind=FrameKind.BINARY_RELATION,
            predicate_text="USES",
            arguments=(
                NamedArgument(role="subject", value=UnknownArgumentValue(reason="ambiguous")),
                NamedArgument(role="object", value=UnknownArgumentValue(reason="ambiguous")),
            ),
        ),
        factuality_assessments=(
            FactualityAssessment(
                holder_ref=HolderReference(kind="entity_mention", text="Maya"),
                factuality_degree=FactualityDegree.POSSIBLE,
                polarity=Polarity.POSITIVE,
            ),
        ),
        world_mode=WorldMode.HYPOTHETICAL,
    )
    low_policy = RubricPolicy(
        source_role_priors={**dict(policy.source_role_priors), "assistant": 0.10},
    )
    assmt_low_disputed = evaluate_candidate_rubric(
        extraction_ref="ext-ref",
        candidate_ref="cand-ref",
        candidate=_make_candidate(
            role="assistant",
            history=HistoryProposal(action="disputed_record", reason="conflict"),
        ),
        outcome=_make_outcome(RecordType.FACT_CLAIM, weak_fact),
        role_decisions={},
        snapshot_available=False,
        policy=low_policy,
    )
    assert assmt_low_disputed.deterministic_score is not None
    assert assmt_low_disputed.deterministic_score < 0.45
    assert assmt_low_disputed.outcome == "hold"
    assert assmt_low_disputed.shadow_action == "hold"
    assert assmt_low_disputed.preserved_history_action == "disputed_record"
    assert "disputed_record_below_promote_threshold_hold" in assmt_low_disputed.reason_codes

    # ONE_TIME Preference with disputed_record MUST hold (not downgrade to source_only)
    one_time_disputed = PreferencePayload(
        holder_ref=HolderReference(kind="entity_mention", text="Maya"),
        target=NamedArgument(role="target", value=LiteralValue(value="beverage")),
        preferred_value=LiteralValue(value="iced_tea"),
        source_wording="I want iced tea today",
        persistence=PreferencePersistence.ONE_TIME,
    )
    assmt_ot_disputed = evaluate_candidate_rubric(
        extraction_ref="ext-ref",
        candidate_ref="cand-ref",
        candidate=_make_candidate(
            role="user",
            history=HistoryProposal(action="disputed_record", reason="conflict"),
        ),
        outcome=_make_outcome(RecordType.PREFERENCE, one_time_disputed),
        role_decisions={},
        snapshot_available=True,
        policy=policy,
    )
    assert assmt_ot_disputed.outcome == "hold"
    assert assmt_ot_disputed.shadow_action == "hold"
    assert assmt_ot_disputed.preserved_history_action == "disputed_record"
    assert "disputed_record_below_promote_threshold_hold" in assmt_ot_disputed.reason_codes


# ---------------------------------------------------------------------------
# 7. Repeated & copied evidence (all 4 CorroborationKinds)
# ---------------------------------------------------------------------------


def test_repeated_and_copied_evidence_corroboration_kinds() -> None:
    policy = RubricPolicy()
    fact = _fact_claim_payload()

    indep = evaluate_candidate_rubric(
        extraction_ref="ext-ref",
        candidate_ref="cand-ref",
        candidate=_make_candidate(
            history=HistoryProposal(
                action="link_evidence",
                reason="equivalent",
                target_memory_id="mem-1",
                corroboration_kind="independent_origin",
            )
        ),
        outcome=_make_outcome(RecordType.FACT_CLAIM, fact),
        role_decisions={},
        snapshot_available=True,
        policy=policy,
    )
    assert indep.outcome == "link_evidence"
    assert indep.shadow_action == "link_evidence"
    assert indep.signals.corroboration == 1.0

    for non_indep in (
        "same_origin_duplicate",
        "identical_bytes_unverified_origin",
        "summary_unverified_origin",
    ):
        res = evaluate_candidate_rubric(
            extraction_ref="ext-ref",
            candidate_ref="cand-ref",
            candidate=_make_candidate(
                history=HistoryProposal(
                    action="link_evidence",
                    reason="duplicate",
                    target_memory_id="mem-1",
                    corroboration_kind=non_indep,  # type: ignore[arg-type]
                )
            ),
            outcome=_make_outcome(RecordType.FACT_CLAIM, fact),
            role_decisions={},
            snapshot_available=True,
            policy=policy,
        )
        assert res.outcome == "source_only"
        assert res.shadow_action == "source_only"
        assert res.preserved_history_action == "link_evidence"
        assert res.signals.corroboration == 0.0
        assert "non_independent_origin_source_only" in res.reason_codes


# ---------------------------------------------------------------------------
# 8. Missing signals (UNKNOWN / UNDERSPECIFIED), rare facts, & Stage 1 holds
# ---------------------------------------------------------------------------


def test_missing_signals_rare_facts_specificity_and_stage1_holds(
    pipeline: tuple[SourceIntakeService, object],
) -> None:
    policy = RubricPolicy()
    uncertain_cases = [
        (
            RecordType.FACT_CLAIM,
            _fact_claim_payload(world_mode=WorldMode.UNKNOWN),
            "uncertain_factuality_or_world_mode",
        ),
        (
            RecordType.FACT_CLAIM,
            _fact_claim_payload(degree=FactualityDegree.UNKNOWN),
            "uncertain_factuality_or_world_mode",
        ),
        (
            RecordType.FACT_CLAIM,
            _fact_claim_payload(degree=FactualityDegree.OTHER),
            "uncertain_factuality_or_world_mode",
        ),
        (
            RecordType.FACT_CLAIM,
            _fact_claim_payload(polarity=Polarity.UNDERSPECIFIED),
            "uncertain_factuality_or_world_mode",
        ),
        (
            RecordType.PREFERENCE,
            PreferencePayload(
                holder_ref=HolderReference(kind="entity_mention", text="Maya"),
                target=NamedArgument(role="target", value=LiteralValue(value="theme")),
                preferred_value=LiteralValue(value="dark"),
                source_wording="dark mode",
                persistence=PreferencePersistence.UNKNOWN,
            ),
            "unknown_preference_persistence",
        ),
        (
            RecordType.GOAL_OR_PLAN,
            GoalOrPlanPayload(
                owner_ref=HolderReference(kind="entity_mention", text="Maya"),
                action="ship release",
                status=PlanStatus.UNKNOWN,
            ),
            "unknown_plan_status",
        ),
    ]
    for rtype, payload, expected_reason in uncertain_cases:
        assmt = evaluate_candidate_rubric(
            extraction_ref="ext-ref",
            candidate_ref="cand-ref",
            candidate=_make_candidate(),
            outcome=_make_outcome(rtype, payload),
            role_decisions={},
            snapshot_available=False,
            policy=policy,
        )
        assert assmt.signals.durability is None
        assert "durability" in assmt.missing_signals
        assert assmt.outcome == "hold"
        assert expected_reason in assmt.reason_codes

    dummy_mention = Mention(
        mention_id="m1",
        candidate_id="cand-1",
        role="subject",
        wording="Project Atlas",
        source_id="src-1",
        source_digest="a" * 64,
        parser_run_id="run-1",
        extraction_id="ext-1",
        locator=_LOC,
        selector_version="v1",
        valid_time=ValidTime(precision=TimePrecision.UNKNOWN),
    )
    dec_match = IdentityDecision(
        decision_id="d1",
        mention=dummy_mention,
        outcome=IdentityOutcome.MATCH_EXISTING,
        reason="matched",
        operation_id="op-1",
        review_id="rev-1",
        entity_id="ent-1",
        entity_type="Project",
    )
    dec_new = IdentityDecision(
        decision_id="d2",
        mention=dummy_mention,
        outcome=IdentityOutcome.PROPOSE_NEW,
        reason="new_entity",
        operation_id="op-2",
        review_id="rev-2",
        entity_id=None,
        entity_type="Project",
    )
    a_match = evaluate_candidate_rubric(
        extraction_ref="e",
        candidate_ref="c",
        candidate=_make_candidate(),
        outcome=_make_outcome(RecordType.FACT_CLAIM, _fact_claim_payload()),
        role_decisions={0: dec_match},
        snapshot_available=False,
        policy=policy,
    )
    a_new = evaluate_candidate_rubric(
        extraction_ref="e",
        candidate_ref="c",
        candidate=_make_candidate(),
        outcome=_make_outcome(RecordType.FACT_CLAIM, _fact_claim_payload()),
        role_decisions={0: dec_new},
        snapshot_available=False,
        policy=policy,
    )
    assert a_match.signals.specificity is not None and a_new.signals.specificity is not None
    assert a_match.signals.specificity > a_new.signals.specificity

    intake, _ = pipeline
    resolver, reviews = _transfer_resolver()
    scenario = _make_scenario(
        intake,
        text=_FACT,
        proposals=lambda units: (
            _propose(
                "fact_claim",
                units[0].text,
                _fact_payload("Project Atlas", "Python", "USES"),
                candidate_id="c-h",
                unit_id=units[0].unit_id,
            ),
        ),
    )
    with InMemoryShadowLogSink("sink-s1", sweep_interval_seconds=60.0, utcnow=lambda: _NOW) as sink:

        def _deny_admission(c, t, op, p, *, timeout):
            raise IntakeDeniedError("denied_by_test")

        svc_denied = AdmissionService(
            intake,
            scenario.extractor,
            resolver,
            authorize=_deny_admission,
            lifecycle=scenario.lifecycle,
            authorship=scenario.authorship,
            review_mentions=reviews,
            admission_mode="shadow",
            shadow_pseudonymizer=_pseudonymizer(),
            shadow_retention_policy=_RETENTION_POLICY,
            shadow_sink=sink,
            authorize_shadow_sink=_allow_sink(),
            utcnow=lambda: _NOW,
        )
        with pytest.raises(IntakeDeniedError):
            svc_denied.evaluate(
                caller=_test_caller(_SCOPE),
                target=_TARGET,
                intake_id=scenario.receipt.intake_id,
            )
        assert sink.count() == 0

        svc_early = AdmissionService(
            intake,
            scenario.extractor,
            resolver,
            authorize=scenario.authorize,
            lifecycle=scenario.lifecycle,
            authorship=scenario.authorship,
            review_mentions=reviews,
            admission_mode="shadow",
            shadow_pseudonymizer=_pseudonymizer(),
            shadow_retention_policy=_RETENTION_POLICY,
            shadow_sink=sink,
            authorize_shadow_sink=_allow_sink(),
            utcnow=lambda: _NOW,
        )
        res_early = svc_early.evaluate(
            caller=_test_caller(_SCOPE),
            target=_TARGET,
            intake_id="nonexistent-intake-id",
        )
        assert res_early.status == "hold"
        assert res_early.shadow is not None
        assert res_early.shadow.source_ref is None
        assert res_early.shadow.stage1_hold_reason == res_early.reason
        assert res_early.shadow.comparisons == ()
        assert sink.count() == 1


# ---------------------------------------------------------------------------
# 9. Deterministic repeatability & ShadowBudget deferral
# ---------------------------------------------------------------------------


def test_deterministic_repeatability_and_shadow_budget_deferral(
    tmp_path: Path,
) -> None:
    resolver, reviews = _transfer_resolver()

    def _eval_once(tag: str, budget: ShadowBudget | None = None):
        intake = _fresh_intake(tmp_path, tag)
        scenario = _make_scenario(
            intake,
            text=_COMPLETED,
            proposals=lambda units: (
                _transfer_fact(units[0].text, valid_time=_EXACT, unit_id=units[0].unit_id),
                _event(units[0].text, unit_id=units[0].unit_id),
                _plan(units[0].text, completed=True, unit_id=units[0].unit_id),
            ),
            use_transfer_registry=True,
        )
        ticks = iter([10.0, 10.001, 10.002, 10.003, 10.004, 10.005, 10.006, 10.007, 10.008])
        svc = AdmissionService(
            intake,
            scenario.extractor,
            resolver,
            authorize=scenario.authorize,
            lifecycle=scenario.lifecycle,
            authorship=scenario.authorship,
            review_mentions=reviews,
            relation_registry=_TRANSFER_REGISTRY,
            admission_mode="shadow",
            shadow_pseudonymizer=_pseudonymizer(),
            shadow_budget=budget,
            clock=lambda: next(ticks, 10.01),
            utcnow=lambda: _NOW,
        )
        return svc.evaluate(
            caller=_test_caller(_SCOPE),
            target=_TARGET,
            intake_id=scenario.receipt.intake_id,
        )

    r1 = _eval_once("det1")
    r2 = _eval_once("det2")
    assert r1.shadow is not None and r2.shadow is not None
    assert _shadow_json(r1.shadow) == _shadow_json(r2.shadow)

    r_capped = _eval_once("cap", ShadowBudget(max_shadow_seconds=2.0, max_candidates_scored=1))
    assert r_capped.status == r1.status == "eligible"
    assert r_capped.decisions == r1.decisions
    assert r_capped.shadow is not None
    assert r_capped.shadow.summary_counts.deferred_budget_count == 2
    assert "deferred_budget" in r_capped.shadow.comparisons[1].shadow_reason_codes
    assert "deferred_budget" in r_capped.shadow.comparisons[2].shadow_reason_codes


# ---------------------------------------------------------------------------
# 10. Audit regression edge cases (sink bindings, multi-assessment, coverage,
#     rare-fact corroboration, wall-clock timeout, key ring, close clearing,
#     policy toggles, cancelled plan, pin/correction/none intent, shadow error)
# ---------------------------------------------------------------------------


def test_audit_edge_cases_bindings_coverage_budgets_and_policy_toggles(
    pipeline: tuple[SourceIntakeService, object],
) -> None:
    policy = RubricPolicy()

    # PseudonymKeyRing validation: key < 32 bytes rejected, keys immutable (MappingProxyType)
    with pytest.raises(ValueError, match="32 random bytes"):
        PseudonymKeyRing("k1", {"k1": b"too-short"})
    ring = PseudonymKeyRing("k1", {"k1": _KEY_V1})
    with pytest.raises(TypeError):
        ring.keys["k2"] = _KEY_V2  # type: ignore[index]

    # Multi-assessment FactClaimPayload: conservative min(mapped) + UNKNOWN -> hold
    multi_mixed = _fact_claim_payload(
        degree=FactualityDegree.CERTAIN,
        extra_assessment=FactualityAssessment(
            holder_ref=HolderReference(kind="entity_mention", text="Rafi"),
            factuality_degree=FactualityDegree.POSSIBLE,
            polarity=Polarity.POSITIVE,
        ),
    )
    a_multi = evaluate_candidate_rubric(
        extraction_ref="e",
        candidate_ref="c",
        candidate=_make_candidate(),
        outcome=_make_outcome(RecordType.FACT_CLAIM, multi_mixed),
        role_decisions={},
        snapshot_available=False,
        policy=policy,
    )
    assert a_multi.signals.durability == 0.45

    multi_unknown = _fact_claim_payload(
        degree=FactualityDegree.CERTAIN,
        extra_assessment=FactualityAssessment(
            holder_ref=HolderReference(kind="entity_mention", text="Rafi"),
            factuality_degree=FactualityDegree.UNKNOWN,
            polarity=Polarity.POSITIVE,
        ),
    )
    a_unk = evaluate_candidate_rubric(
        extraction_ref="e",
        candidate_ref="c",
        candidate=_make_candidate(),
        outcome=_make_outcome(RecordType.FACT_CLAIM, multi_unknown),
        role_decisions={},
        snapshot_available=False,
        policy=policy,
    )
    assert a_unk.signals.durability is None
    assert a_unk.outcome == "hold"

    # Rare single-source new_record with snapshot: corroboration is None and NOT in missing_signals
    a_rare = evaluate_candidate_rubric(
        extraction_ref="e",
        candidate_ref="c",
        candidate=_make_candidate(history=HistoryProposal(action="new_record", reason="new")),
        outcome=_make_outcome(RecordType.FACT_CLAIM, _fact_claim_payload()),
        role_decisions={},
        snapshot_available=True,
        policy=policy,
    )
    assert a_rare.signals.corroboration is None
    assert "corroboration" not in a_rare.missing_signals
    assert a_rare.outcome == "promote"

    # corroboration_kind=None on link_evidence -> hold (corroboration_kind_unverified)
    a_link_none = evaluate_candidate_rubric(
        extraction_ref="e",
        candidate_ref="c",
        candidate=_make_candidate(
            history=HistoryProposal(
                action="link_evidence", reason="eq", target_memory_id="m1", corroboration_kind=None
            )
        ),
        outcome=_make_outcome(RecordType.FACT_CLAIM, _fact_claim_payload()),
        role_decisions={},
        snapshot_available=True,
        policy=policy,
    )
    assert a_link_none.outcome == "hold"
    assert "corroboration_kind_unverified" in a_link_none.reason_codes

    # coverage_ratio < min_signal_coverage -> insufficient_signal_coverage hold
    no_auth_cand = CandidateAdmission(
        extraction_id="e1",
        candidate_id="c1",
        disposition="eligible",
        reason="ok",
        authorship=None,
        identities=("i1",),
        graph_generation=7,
    )
    a_low_cov = evaluate_candidate_rubric(
        extraction_ref="e",
        candidate_ref="c",
        candidate=no_auth_cand,
        outcome=_make_outcome(RecordType.FACT_CLAIM, _fact_claim_payload()),
        role_decisions={},
        snapshot_available=False,
        policy=RubricPolicy(min_signal_coverage=0.90),
    )
    assert a_low_cov.outcome == "hold"
    assert "insufficient_signal_coverage" in a_low_cov.reason_codes

    # non_user_personal_guard holds non-user Preference / GoalOrPlan
    pref_obj = PreferencePayload(
        holder_ref=HolderReference(kind="entity_mention", text="Maya"),
        target=NamedArgument(role="target", value=LiteralValue(value="theme")),
        preferred_value=LiteralValue(value="dark"),
        source_wording="dark mode",
        persistence=PreferencePersistence.ONGOING,
    )
    a_non_user = evaluate_candidate_rubric(
        extraction_ref="e",
        candidate_ref="c",
        candidate=_make_candidate(role="assistant"),
        outcome=_make_outcome(RecordType.PREFERENCE, pref_obj),
        role_decisions={},
        snapshot_available=False,
        policy=policy,
    )
    assert a_non_user.outcome == "hold"
    assert "non_user_personal_record_hold" in a_non_user.reason_codes

    # CANCELLED GoalOrPlan: update_prior (protected 0.80) vs new_record (0.35)
    cancelled_plan = GoalOrPlanPayload(
        owner_ref=HolderReference(kind="entity_mention", text="Maya"),
        action="cancel migration",
        status=PlanStatus.CANCELLED,
    )
    a_can_upd = evaluate_candidate_rubric(
        extraction_ref="e",
        candidate_ref="c",
        candidate=_make_candidate(history=HistoryProposal(action="update_prior", reason="upd")),
        outcome=_make_outcome(RecordType.GOAL_OR_PLAN, cancelled_plan),
        role_decisions={},
        snapshot_available=True,
        policy=policy,
    )
    a_can_new = evaluate_candidate_rubric(
        extraction_ref="e",
        candidate_ref="c",
        candidate=_make_candidate(history=HistoryProposal(action="new_record", reason="new")),
        outcome=_make_outcome(RecordType.GOAL_OR_PLAN, cancelled_plan),
        role_decisions={},
        snapshot_available=True,
        policy=policy,
    )
    assert a_can_upd.signals.durability == 0.80
    assert a_can_upd.outcome == "promote"
    assert a_can_new.signals.durability == 0.35

    # ExplicitIntentSignal kinds: pin boosts, correction/none do not
    ik = ExplicitIntentKey(_SCOPE, "src-unit", "a" * 64, "ext-1", "cand-1")
    for kind, expected_boost in (("pin", 0.15), ("correction", None), ("none", None)):
        a_ik = evaluate_candidate_rubric(
            extraction_ref="e",
            candidate_ref="c",
            candidate=_make_candidate(),
            outcome=_make_outcome(RecordType.FACT_CLAIM, _fact_claim_payload()),
            role_decisions={},
            snapshot_available=False,
            policy=policy,
            explicit_intent=ExplicitIntentSignal(key=ik, intent_kind=kind, version="v1"),  # type: ignore[arg-type]
        )
        assert a_ik.signals.user_intent_and_salience == expected_boost

    # Sink authorization binding/expiry failures MUST NOT report sink_denied_reason="authorized"
    intake, _ = pipeline
    resolver, reviews = _transfer_resolver()
    scenario = _make_scenario(
        intake,
        text=_FACT,
        proposals=lambda units: (
            _propose(
                "fact_claim",
                units[0].text,
                _fact_payload("Project Atlas", "Python", "USES"),
                candidate_id="c-auth",
                unit_id=units[0].unit_id,
            ),
        ),
    )
    caller = _test_caller(_SCOPE)

    with InMemoryShadowLogSink(
        "sink-edge", sweep_interval_seconds=60.0, utcnow=lambda: _NOW
    ) as sink:
        bad_auth_cases = [
            (
                "sink_authorization_expired",
                lambda c, t, p, s, *, timeout: ShadowSinkAuthorization(
                    authorized=True,
                    purpose=p,
                    sink_id=s,
                    scope_id=t.scope_id,
                    grant_epoch=c.access.grant_epoch or "",
                    policy_version=c.access.policy_version or "",
                    expires_at_utc=_NOW - timedelta(seconds=1),
                ),
            ),
            (
                "sink_authorization_binding_mismatch",
                lambda c, t, p, s, *, timeout: ShadowSinkAuthorization(
                    authorized=True,
                    purpose="wrong-purpose",
                    sink_id=s,
                    scope_id=t.scope_id,
                    grant_epoch=c.access.grant_epoch or "",
                    policy_version=c.access.policy_version or "",
                ),
            ),
            (
                "sink_authorization_binding_mismatch",
                lambda c, t, p, s, *, timeout: ShadowSinkAuthorization(
                    authorized=True,
                    purpose=p,
                    sink_id="wrong-sink",
                    scope_id=t.scope_id,
                    grant_epoch=c.access.grant_epoch or "",
                    policy_version=c.access.policy_version or "",
                ),
            ),
            (
                "sink_authorization_binding_mismatch",
                lambda c, t, p, s, *, timeout: ShadowSinkAuthorization(
                    authorized=True,
                    purpose=p,
                    sink_id=s,
                    scope_id="wrong-scope",
                    grant_epoch=c.access.grant_epoch or "",
                    policy_version=c.access.policy_version or "",
                ),
            ),
            (
                "sink_authorization_error",
                lambda c, t, p, s, *, timeout: (_ for _ in ()).throw(RuntimeError("auth boom")),
            ),
        ]
        for expected_reason, auth_fn in bad_auth_cases:
            svc_bad_auth = AdmissionService(
                intake,
                scenario.extractor,
                resolver,
                authorize=scenario.authorize,
                lifecycle=scenario.lifecycle,
                authorship=scenario.authorship,
                review_mentions=reviews,
                admission_mode="shadow",
                shadow_pseudonymizer=_pseudonymizer(),
                shadow_retention_policy=_RETENTION_POLICY,
                shadow_sink=sink,
                authorize_shadow_sink=auth_fn,
                utcnow=lambda: _NOW,
            )
            res = svc_bad_auth.evaluate(
                caller=caller, target=_TARGET, intake_id=scenario.receipt.intake_id
            )
            assert res.status == "eligible"
            assert res.shadow is not None
            assert res.shadow.sink_authorized is False
            assert res.shadow.sink_emitted is False
            assert res.shadow.sink_denied_reason == expected_reason
            assert res.shadow.sink_denied_reason != "authorized"
        assert sink.count() == 0

        # Emit one valid entry, then verify close() clears retained non-empty entry
        svc_ok = AdmissionService(
            intake,
            scenario.extractor,
            resolver,
            authorize=scenario.authorize,
            lifecycle=scenario.lifecycle,
            authorship=scenario.authorship,
            review_mentions=reviews,
            admission_mode="shadow",
            shadow_pseudonymizer=_pseudonymizer(),
            shadow_retention_policy=_RETENTION_POLICY,
            shadow_sink=sink,
            authorize_shadow_sink=_allow_sink(),
            utcnow=lambda: _NOW,
        )
        res_ok = svc_ok.evaluate(
            caller=caller, target=_TARGET, intake_id=scenario.receipt.intake_id
        )
        assert res_ok.shadow is not None and res_ok.shadow.sink_emitted is True
        assert sink.count() == 1
    assert sink.closed_cleared_count == 1

    # ShadowBudget wall-clock timeout -> deferred_budget hold without altering Stage 1
    shadow_clock = [1.0]

    class _ClockAdvancingPseudonymizer(HmacShadowPseudonymizer):
        def scoped_ref(self, scope_id: str, label: str, value: str) -> str:
            if label == "extraction":
                shadow_clock[0] = 100.0
            return super().scoped_ref(scope_id, label, value)

    svc_timeout = AdmissionService(
        intake,
        scenario.extractor,
        resolver,
        authorize=scenario.authorize,
        lifecycle=scenario.lifecycle,
        authorship=scenario.authorship,
        review_mentions=reviews,
        admission_mode="shadow",
        shadow_pseudonymizer=_ClockAdvancingPseudonymizer(
            PseudonymKeyRing(active_key_id="key-v1", keys={"key-v1": _KEY_V1})
        ),
        shadow_budget=ShadowBudget(max_shadow_seconds=0.5, max_candidates_scored=10),
        clock=lambda: shadow_clock[0],
        utcnow=lambda: _NOW,
    )
    res_to = svc_timeout.evaluate(
        caller=caller, target=_TARGET, intake_id=scenario.receipt.intake_id
    )
    assert res_to.status == "eligible"
    assert res_to.shadow is not None
    assert res_to.shadow.summary_counts.deferred_budget_count == 1
    assert "deferred_budget" in res_to.shadow.comparisons[0].shadow_reason_codes

    # Pseudonymizer raising during Stage 2 MUST NOT break Stage 1 AdmissionResult
    class _BrokenPseudonymizer:
        active_key_id = "broken"

        def scope_ref(self, scope_id: str) -> str:
            raise RuntimeError("pseudonymizer exploded")

        def scoped_ref(self, scope_id: str, label: str, value: str) -> str:
            raise RuntimeError("pseudonymizer exploded")

        def all_scope_refs(self, scope_id: str):
            return ()

        def all_source_refs(self, scope_id: str, source_id: str):
            return ()

    svc_broken_p = AdmissionService(
        intake,
        scenario.extractor,
        resolver,
        authorize=scenario.authorize,
        lifecycle=scenario.lifecycle,
        authorship=scenario.authorship,
        review_mentions=reviews,
        admission_mode="shadow",
        shadow_pseudonymizer=_BrokenPseudonymizer(),
        utcnow=lambda: _NOW,
    )
    res_bp = svc_broken_p.evaluate(
        caller=caller, target=_TARGET, intake_id=scenario.receipt.intake_id
    )
    assert res_bp.status == "eligible"
    assert res_bp.shadow is None


# ---------------------------------------------------------------------------
# 11. Live Neo4j zero-write shadow verification (loopback, telemetry disabled)
# ---------------------------------------------------------------------------

_NEO4J_URI = os.environ.get("NEO4J_URI", "bolt://127.0.0.1:7687")
_NEO4J_USER = os.environ.get("NEO4J_USER", "neo4j")
_NEO4J_PASSWORD = os.environ.get("NEO4J_PASSWORD")
_LIVE_NEO4J = bool(_NEO4J_PASSWORD)


@pytest.mark.skipif(not _LIVE_NEO4J, reason="NEO4J_PASSWORD not set for live Neo4j shadow test")
def test_live_neo4j_shadow_mode_zero_writes(tmp_path: Path) -> None:
    assert is_local_bolt_uri(_NEO4J_URI), f"refusing non-loopback Neo4j URI: {_NEO4J_URI}"
    assert _NEO4J_PASSWORD is not None

    run_tag = uuid4().hex[:10]
    scope_id = f"m9-step3-live-scope-{run_tag}"
    graph_id = f"m9-step3-live-graph-{run_tag}"
    target = ScopedGraph(scope_id=scope_id, graph_id=graph_id)

    driver = GraphDatabase.driver(
        _NEO4J_URI,
        auth=(_NEO4J_USER, _NEO4J_PASSWORD),
        telemetry_disabled=True,
    )

    def _db_inventory() -> tuple[int, int]:
        with driver.session(database="neo4j") as session:
            n = session.run("MATCH (x) RETURN count(x) AS c").single()["c"]
            r = session.run("MATCH ()-[e]->() RETURN count(e) AS c").single()["c"]
            return int(n), int(r)

    try:
        # Rollback preflight
        with driver.session(database="neo4j") as session:
            tx = session.begin_transaction()
            tx.run("CREATE (:M9Step3PreflightProbe {tag: $t})", t=run_tag)
            tx.rollback()
            leftover = session.run(
                "MATCH (p:M9Step3PreflightProbe {tag: $t}) RETURN count(p) AS c", t=run_tag
            ).single()["c"]
            assert leftover == 0

        with driver.session(database="neo4j") as session:
            g_node = MemoryGraphNode(
                graph_id=graph_id,
                scope_id=scope_id,
                topic_key="m9-step3-shadow-live",
                lifecycle_state=LifecycleState.ACTIVE,
                directory_generation=7,
            )
            session.run("CREATE (g:MemoryGraph $props)", props=memory_graph_properties(g_node))
            for eid, name in (("ent-atlas", "Project Atlas"), ("ent-fastapi", "Python")):
                e_node = EntityNode(
                    entity_id=f"{eid}-{run_tag}",
                    scope_id=scope_id,
                    graph_id=graph_id,
                    entity_type="test",
                    canonical_name=name,
                    resolution_state="resolved",
                )
                session.run("CREATE (e:Entity $props)", props=entity_node_properties(e_node))

        repo = Neo4jIntakeRepository(driver, database="neo4j")
        store = ContentAddressedFileStore(
            tmp_path / "blobs", repository_root=Path(__file__).parents[3]
        )
        intake = SourceIntakeService(store, repo)

        write_caller = _test_caller(scope_id, operation=Operation.MEMORY_WRITE)
        receipt = intake.accept(
            caller=write_caller,
            scope_id=scope_id,
            idempotency_key=f"m9-step3-live-{run_tag}",
            stream=BytesIO(_turn(_FACT, speaker="unverified display name")),
            declared_media_type="application/jsonl",
            source_metadata={"filename": "turn.jsonl"},
            provenance=Provenance(
                kind="conversation_turn",
                actor_id=_AUTHOR.principal_id,
                turn_id="turn-live-1",
                source_system="live-test-chat",
            ),
        )
        assert receipt.intake_id and receipt.source_id

        # Post-setup baseline (after M5 receipt/source creation)
        post_setup_baseline = _db_inventory()

        parser = ParserService(intake, build_default_registry())
        adapter = _Adapter(
            lambda units: (
                _propose(
                    "fact_claim",
                    units[0].text,
                    _fact_payload("Project Atlas", "Python", "USES"),
                    candidate_id="live-fact",
                    unit_id=units[0].unit_id,
                ),
            )
        )
        extractor = ExtractionService(EvidenceVerificationService(intake, parser), adapter)
        resolver, reviews = _transfer_resolver(target=target)
        catalog = Neo4jSemanticSnapshotCatalog(driver, database="neo4j")

        with InMemoryShadowLogSink(
            "sink-live-neo4j", sweep_interval_seconds=60.0, utcnow=lambda: _NOW
        ) as sink:
            svc = AdmissionService(
                intake,
                extractor,
                resolver,
                authorize=lambda c, t, op, p, *, timeout: c.access.model_copy(
                    update={"operation": op}
                ),
                lifecycle=lambda c, t, subj, *, timeout: LifecycleDecision(
                    t, subj, "live-s3:v1", "complete", LifecycleState.ACTIVE, True, True, False
                ),
                authorship=lambda c, k, *, timeout: AuthorshipDecision(
                    k, "user", "auth-live:v1", _AUTHOR, "live-test-chat", "turn-live-1"
                ),
                review_mentions=reviews,
                snapshot_catalog=catalog,
                snapshot_limits=SnapshotLimits(),
                admission_mode="shadow",
                shadow_pseudonymizer=_pseudonymizer(),
                shadow_retention_policy=_RETENTION_POLICY,
                shadow_sink=sink,
                authorize_shadow_sink=_allow_sink(),
                utcnow=lambda: _NOW,
            )
            read_caller = _test_caller(scope_id)
            result = svc.evaluate(caller=read_caller, target=target, intake_id=receipt.intake_id)
            assert result.status == "eligible"
            assert result.shadow is not None
            assert result.shadow.sink_emitted is True
            assert result.shadow.comparisons[0].shadow_outcome == "promote"
            assert result.shadow.comparisons[0].shadow_action == "promote_new"
            assert result.shadow.comparisons[0].assessment.advisory_status == "disabled_step3"
            blob = _shadow_json(sink.records()[0])
            assert scope_id not in blob
            assert graph_id not in blob
            assert receipt.source_id not in blob
            agg = sink.aggregate_summary()
            assert agg.retained_evaluations == 1

        # Confirm zero graph writes during M9 Step 3 shadow evaluation
        assert _db_inventory() == post_setup_baseline
    finally:
        with driver.session(database="neo4j") as session:
            session.run(
                """
                MATCH (n)
                WHERE n.scope_id = $scope_id AND NOT n:PayloadLifecycleGuard
                DETACH DELETE n
                """,
                scope_id=scope_id,
            )
        driver.close()
