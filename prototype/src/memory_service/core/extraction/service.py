"""Offline M7 orchestration and candidate validation before any memory admission."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from graphlib import CycleError, TopologicalSorter
from hashlib import sha256
from typing import Literal

from pydantic import ValidationError

from memory_service.core.contracts import CallerContext, IntakeReceipt, TimePrecision, ValidTime
from memory_service.core.extraction.adapter import (
    AdapterReply,
    ExtractionAdapter,
    ExtractionLimits,
    ExtractionRequest,
    ExtractionUnit,
    ExtractionVersions,
    FinishStatus,
)
from memory_service.core.extraction.candidates import (
    BoundCitation,
    CandidateProposal,
    CandidateResponseError,
    bind_citations,
    candidate_references,
    complete_unit,
    decode_candidates,
)
from memory_service.core.extraction.evidence import (
    EvidenceVerification,
    EvidenceVerificationService,
    VerifiedText,
)
from memory_service.core.extraction.support import Support, check_support
from memory_service.core.neo4j_storage import stable_application_id
from memory_service.core.record_schemas import (
    EventPayload,
    FactClaimPayload,
    GenericReason,
    GenericRecordPayload,
    PayloadModel,
    RecordType,
    SchemaError,
    parse_record_payload,
)
from memory_service.core.relation_registry import (
    DEFAULT_EVENT_KIND_REGISTRY,
    DEFAULT_RELATION_REGISTRY,
    EventKindRegistrySnapshot,
    RelationRegistrySnapshot,
    ResolutionState,
)
from memory_service.core.typed_validation import validate_typed_payload

CandidateStatus = Literal["eligible", "pending", "rejected", "source_only"]
BatchStatus = Literal[
    "eligible", "partial", "pending", "rejected", "source_only", "complete_empty", "work_empty"
]


@dataclass(frozen=True)
class CandidateOutcome:
    candidate_id: str | None
    status: CandidateStatus
    reason: str
    record_type: RecordType | None = None
    payload: PayloadModel | None = field(default=None, repr=False)
    valid_time: ValidTime | None = None
    citations: tuple[BoundCitation, ...] = field(default=(), repr=False)
    canonical_label: str | None = None
    canonical_label_id: str | None = None
    interpretation_kind: Literal["direct", "derived"] | None = None


@dataclass(frozen=True)
class ExtractionReport:
    request_id: str
    evidence: EvidenceVerification = field(repr=False)
    versions: ExtractionVersions
    adapter_name: str
    adapter_version: str
    adapter_model: str
    status: BatchStatus
    reason: str
    finish: FinishStatus | None = None
    response_sha256: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    elapsed_ms: int | None = None
    transport_retries: int = 0
    structural_repairable: bool = False
    outcomes: tuple[CandidateOutcome, ...] = ()
    recovery_operation_id: str | None = None

    @property
    def eligible(self) -> tuple[CandidateOutcome, ...]:
        return tuple(outcome for outcome in self.outcomes if outcome.status == "eligible")


@dataclass(frozen=True)
class _Checked:
    outcome: CandidateOutcome
    support: Support | None = None
    anchor_id: str | None = None


@dataclass(frozen=True)
class BoundCandidateSupport:
    anchor_id: str | None = None
    transfer: bool = False


class ExtractionService:
    """Call an offline adapter using evidence from the trusted M5/M6/M7 path."""

    def __init__(
        self,
        evidence: EvidenceVerificationService,
        adapter: ExtractionAdapter,
        *,
        limits: ExtractionLimits | None = None,
        relation_registry: RelationRegistrySnapshot = DEFAULT_RELATION_REGISTRY,
        event_registry: EventKindRegistrySnapshot = DEFAULT_EVENT_KIND_REGISTRY,
        versions: ExtractionVersions | None = None,
    ) -> None:
        self._evidence = evidence
        self._adapter = adapter
        self._limits = limits if limits is not None else ExtractionLimits()
        self._relation_registry = relation_registry
        self._event_registry = event_registry
        self._versions = versions or ExtractionVersions(
            relation_registry.registry_version,
            event_registry.registry_version,
        )

    def extract_accepted_source(
        self,
        *,
        caller: CallerContext,
        intake_id: str,
        scope_id: str,
        attempt_number: int = 1,
    ) -> ExtractionReport:
        verified = self._evidence.verify_accepted_source(
            caller=caller,
            intake_id=intake_id,
            scope_id=scope_id,
            attempt_number=attempt_number,
        )
        return self._extract_verified(verified)

    def extract_receipt(
        self,
        *,
        caller: CallerContext,
        receipt: IntakeReceipt,
        attempt_number: int = 1,
        before_adapter: Callable[[], None] | None = None,
    ) -> ExtractionReport:
        verified = self._evidence.verify_receipt(
            caller=caller, receipt=receipt, attempt_number=attempt_number
        )
        return self._extract_verified(verified, before_adapter=before_adapter)

    def recognizes_direct_report(self, report: ExtractionReport) -> bool:
        expected, _ = self._prepare_verified(report.evidence)
        return (
            report.recovery_operation_id is None
            and report.request_id == expected.request_id
            and report.versions == expected.versions
            and (report.adapter_name, report.adapter_version, report.adapter_model)
            == (expected.adapter_name, expected.adapter_version, expected.adapter_model)
        )

    def _extract_verified(
        self, verified: EvidenceVerification, *, before_adapter: Callable[[], None] | None = None
    ) -> ExtractionReport:
        report, units = self._prepare_verified(verified)
        if not units:
            return report
        if (
            sum(len(unit.text.encode("utf-8")) for unit in units.values())
            > self._limits.input_bytes
        ):
            return replace(report, reason="adapter_input_byte_limit")
        request = ExtractionRequest(
            report.request_id,
            tuple(ExtractionUnit(key, unit.text) for key, unit in units.items()),
            report.versions,
            self._limits,
        )
        if before_adapter is not None:
            before_adapter()
        return self._evaluate_reply(report, self._adapter.extract(request), units)

    def _prepare_verified(
        self,
        verified: EvidenceVerification,
    ) -> tuple[ExtractionReport, dict[str, VerifiedText]]:
        versions = self._versions
        request_id = stable_application_id(
            "m7-extraction",
            verified.scope_id,
            verified.source_id,
            verified.source_digest.value,
            verified.parser_run.run_id,
            versions.schema,
            versions.relation_registry,
            versions.event_registry,
            versions.prompt,
            self._adapter.name,
            self._adapter.version,
            self._adapter.model,
        )
        report = ExtractionReport(
            request_id=request_id,
            evidence=verified,
            versions=versions,
            adapter_name=self._adapter.name,
            adapter_version=self._adapter.version,
            adapter_model=self._adapter.model,
            status="pending",
            reason="no_verified_text",
        )
        if not verified.source_bytes_verified:
            return report, {}
        if verified.status == "source_only":
            outcome = CandidateOutcome(
                None,
                "source_only",
                "original_source_preserved",
                RecordType.GENERIC,
                GenericRecordPayload(reason=GenericReason.SOURCE_ONLY),
            )
            return replace(
                report, status="source_only", reason=outcome.reason, outcomes=(outcome,)
            ), {}
        if verified.status not in {"verified", "partial"}:
            return report, {}
        units = {
            item.unit_id: item.evidence for item in verified.blocks if item.evidence is not None
        }
        return report, units

    def _evaluate_reply(
        self,
        report: ExtractionReport,
        reply: AdapterReply,
        units: dict[str, VerifiedText],
    ) -> ExtractionReport:
        verified = report.evidence
        report = replace(
            report,
            finish=reply.finish,
            input_tokens=reply.input_tokens,
            output_tokens=reply.output_tokens,
            elapsed_ms=reply.elapsed_ms,
            transport_retries=reply.transport_retries,
        )
        if reply.finish != FinishStatus.COMPLETE:
            return replace(report, reason=f"adapter_{reply.finish.value}")
        if not reply.schema_transformation_supported:
            return replace(report, reason="incompatible_adapter_schema")
        try:
            raw = decode_candidates(reply.body, self._limits)
        except CandidateResponseError as exc:
            return replace(
                report, status="rejected", reason=str(exc), structural_repairable=exc.repairable
            )
        assert reply.body is not None
        report = replace(report, response_sha256=sha256(reply.body).hexdigest())
        if not raw:
            status = "complete_empty" if verified.status == "verified" else "pending"
            return replace(
                report,
                status=status,
                reason="no_candidates"
                if status == "complete_empty"
                else "no_candidates_from_partial_source",
            )
        drafts = self._check_batch(raw, units, verified.source_id)
        outcomes = _check_dependencies(drafts)
        status, reason = _batch_status(outcomes, verified.status == "partial")
        return replace(report, status=status, reason=reason, outcomes=outcomes)

    def _check_batch(
        self,
        raw: list[object],
        units: dict[str, VerifiedText],
        source_id: str,
    ) -> tuple[_Checked, ...]:
        # Even a malformed entry can reserve a candidate ID and make it ambiguous.
        counts = Counter(
            item["candidate_id"]
            for item in raw
            if isinstance(item, dict) and isinstance(item.get("candidate_id"), str)
        )
        result = []
        for item in raw:
            try:
                proposal = CandidateProposal.model_validate(item)
            except ValidationError:
                result.append(
                    _Checked(CandidateOutcome(None, "rejected", "invalid_candidate_envelope"))
                )
                continue
            if counts[proposal.candidate_id] != 1:
                outcome = CandidateOutcome(
                    proposal.candidate_id, "rejected", "duplicate_candidate_id"
                )
                result.append(_Checked(outcome))
            else:
                result.append(self._check_candidate(proposal, units, source_id))
        return tuple(result)

    def _check_candidate(
        self,
        proposal: CandidateProposal,
        units: dict[str, VerifiedText],
        source_id: str,
    ) -> _Checked:
        outcome = CandidateOutcome(
            proposal.candidate_id,
            "rejected",
            "invalid_record_schema",
            proposal.record_type,
            interpretation_kind=proposal.interpretation_kind,
        )
        if proposal.schema_version != self._versions.schema:
            return _Checked(replace(outcome, reason="record_schema_version_mismatch"))
        try:
            payload = _parse_payload(proposal, source_id)
            valid_time = _parse_time(proposal.valid_time)
        except (SchemaError, ValidationError):
            return _Checked(outcome)

        citations = bind_citations(proposal.evidence, units)
        if citations is None:
            return _Checked(replace(outcome, reason="unverified_candidate_citation"))
        return self._check_bound(
            replace(outcome, valid_time=valid_time), payload, citations, units, source_id
        )

    def revalidate_bound_candidate(
        self,
        report: ExtractionReport,
        outcome: CandidateOutcome,
        units: dict[str, VerifiedText],
    ) -> BoundCandidateSupport | None:
        """Repeat M7's local checks and return support for later dependency validation."""
        if (
            report.versions != self._versions
            or outcome.record_type is None
            or outcome.payload is None
        ):
            return None
        try:
            payload = parse_record_payload(
                outcome.record_type,
                report.versions.schema,
                outcome.payload.model_dump(mode="python"),
            )
            valid_time = _parse_time(
                outcome.valid_time.model_dump(mode="json")
                if outcome.valid_time is not None
                else None
            )
        except (SchemaError, ValidationError):
            return None
        if outcome.status == "source_only" and not outcome.citations:
            clean = report.evidence.status == "source_only" and outcome == CandidateOutcome(
                None,
                "source_only",
                "original_source_preserved",
                RecordType.GENERIC,
                GenericRecordPayload(reason=GenericReason.SOURCE_ONLY),
            )
            return BoundCandidateSupport() if clean else None
        if not outcome.citations or valid_time != outcome.valid_time:
            return None
        checked = self._check_bound(
            CandidateOutcome(
                outcome.candidate_id,
                "rejected",
                "invalid_record_schema",
                outcome.record_type,
                valid_time=valid_time,
                interpretation_kind=outcome.interpretation_kind,
            ),
            payload,
            outcome.citations,
            units,
            report.evidence.source_id,
        )
        if checked.outcome != outcome:
            return None
        return BoundCandidateSupport(
            checked.anchor_id, bool(checked.support and checked.support.transfer)
        )

    def _check_bound(
        self,
        outcome: CandidateOutcome,
        payload: PayloadModel,
        citations: tuple[BoundCitation, ...],
        units: dict[str, VerifiedText],
        source_id: str,
    ) -> _Checked:
        valid_time = outcome.valid_time
        assert valid_time is not None
        if isinstance(payload, EventPayload):
            citation_ids = {item.citation_id for item in citations}
            if any(
                ref not in citation_ids
                for link in payload.event_relations
                for ref in link.evidence_refs
            ):
                return _Checked(
                    replace(outcome, valid_time=None, reason="unverified_event_relation_citation")
                )
        outcome = replace(
            outcome, status="pending", payload=payload, valid_time=valid_time, citations=citations
        )
        if outcome.interpretation_kind != "direct":
            return _Checked(replace(outcome, reason="derived_interpretation_requires_review"))
        if isinstance(payload, GenericRecordPayload):
            if (
                payload.interpreted_content is not None
                or payload.candidate_type is not None
                or payload.processing_notes
                or valid_time.precision != TimePrecision.UNKNOWN
            ):
                return _Checked(replace(outcome, reason="unsupported_generic_interpretation"))
            return _Checked(
                replace(outcome, status="source_only", reason="explicit_generic_fallback")
            )

        registry_result = validate_typed_payload(
            payload,
            extraction_registry_version=self._versions.relation_registry,
            extraction_event_kind_registry_version=self._versions.event_registry,
            relation_registry=self._relation_registry,
            event_kind_registry=self._event_registry,
        )
        predicate = registry_result.predicate_resolution
        event = registry_result.event_kind_resolution
        resolution = predicate or event
        if resolution is not None:
            if resolution.state != ResolutionState.RESOLVED:
                status = "rejected" if resolution.state == ResolutionState.REJECTED else "pending"
                return _Checked(replace(outcome, status=status, reason=resolution.reason))
            outcome = replace(
                outcome,
                canonical_label=resolution.canonical_name,
                canonical_label_id=predicate.predicate_id if predicate else event.event_kind_id,
            )

        anchor = complete_unit(citations, units)
        if anchor is None:
            return _Checked(replace(outcome, reason="complete_single_evidence_unit_required"))
        support = check_support(
            payload,
            anchor.quote.strip(),
            label=outcome.canonical_label or "",
            source_id=source_id,
            valid_time=valid_time,
        )
        if support is None:
            return _Checked(replace(outcome, reason="source_support_unresolved"))
        if isinstance(payload, FactClaimPayload):
            (assessment,) = payload.factuality_assessments
            payload = payload.model_copy(
                update={
                    "factuality_assessments": (
                        assessment.model_copy(update={"evidence_locator": anchor.locator}),
                    )
                }
            )
        return _Checked(
            replace(outcome, payload=payload, status="eligible", reason="locally_validated"),
            support=support,
            anchor_id=anchor.unit_id,
        )


def _parse_time(raw: dict | None) -> ValidTime:
    if raw is None:
        return ValidTime(precision=TimePrecision.UNKNOWN)
    for name in ("start", "end"):
        value = raw.get(name)
        if value is not None:
            if not isinstance(value, str):
                raise SchemaError("time boundary requires a string")
            try:
                datetime.fromisoformat(value)
            except ValueError as exc:
                raise SchemaError("time boundary is not an ISO date-time") from exc
    return ValidTime.model_validate(raw)


def _parse_payload(proposal: CandidateProposal, source_id: str) -> PayloadModel:
    raw = proposal.model_dump(mode="json")["payload"]
    _reject_supplied_identity(raw)
    if proposal.record_type == RecordType.FACT_CLAIM:
        assessments = raw.get("factuality_assessments", ())
        if isinstance(assessments, list):
            for assessment in assessments:
                if not isinstance(assessment, dict):
                    continue
                holder = assessment.get("holder_ref")
                if isinstance(holder, dict) and holder.get("kind") == "source":
                    if set(holder) != {"kind"}:
                        raise SchemaError("candidate cannot supply authoritative source identity")
                    holder["source_id"] = source_id
    if proposal.record_type == RecordType.EVENT and isinstance(raw.get("occurrence_time"), dict):
        _parse_time(raw["occurrence_time"])
    if proposal.record_type == RecordType.GOAL_OR_PLAN and isinstance(raw.get("timeframe"), dict):
        _parse_time(raw["timeframe"])
    return parse_record_payload(proposal.record_type, proposal.schema_version, raw)


def _reject_supplied_identity(raw: dict) -> None:
    reserved = {
        "source_id",
        "scope_id",
        "source_digest",
        "parser_run_id",
        "run_id",
        "memory_id",
        "entity_id",
        "evidence_locator",
    }
    stack = [raw]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            if any(item.get(key) is not None for key in reserved):
                raise SchemaError("candidate cannot supply authoritative identity or locations")
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)


def _check_dependencies(drafts: tuple[_Checked, ...]) -> tuple[CandidateOutcome, ...]:
    by_id = {
        draft.outcome.candidate_id: i
        for i, draft in enumerate(drafts)
        if draft.outcome.candidate_id is not None and draft.outcome.payload is not None
    }
    outcomes = [draft.outcome for draft in drafts]
    dependencies: dict[int, tuple[int, ...]] = {}
    for index, outcome in enumerate(outcomes):
        if outcome.payload is None or outcome.status == "rejected":
            continue
        refs = candidate_references(outcome.payload)
        targets = []
        for ref in refs:
            target = by_id.get(ref.target_id)
            if target is None or outcomes[target].record_type not in ref.types:
                outcomes[index] = replace(
                    outcome, status="pending", reason="invalid_candidate_dependency"
                )
                break
            targets.append(target)
        else:
            dependencies[index] = tuple(targets)
    sorter = TopologicalSorter(dependencies)
    try:
        sorter.prepare()
    except CycleError:
        # Independent proposals still have a valid topological order.
        pass
    resolved = set()
    while ready := sorter.get_ready():
        for index in ready:
            outcome = outcomes[index]
            if outcome.status == "eligible" and any(
                outcomes[target].status != "eligible"
                or drafts[target].support is None
                or not drafts[target].support.transfer
                or drafts[target].anchor_id != drafts[index].anchor_id
                for target in dependencies.get(index, ())
            ):
                outcomes[index] = replace(
                    outcome, status="pending", reason="unvalidated_candidate_dependency"
                )
            resolved.add(index)
        sorter.done(*ready)
    for index in dependencies.keys() - resolved:
        outcomes[index] = replace(
            outcomes[index], status="pending", reason="cyclic_candidate_dependency"
        )
    return tuple(outcomes)


def _batch_status(
    outcomes: tuple[CandidateOutcome, ...], partial_source: bool
) -> tuple[BatchStatus, str]:
    statuses = {outcome.status for outcome in outcomes}
    if "eligible" in statuses:
        if partial_source or len(statuses) != 1:
            return "partial", "some_candidates_or_source_units_unresolved"
        return "eligible", "candidates_locally_validated"
    if "pending" in statuses:
        return "pending", "candidate_review_required"
    if "rejected" in statuses:
        return "rejected", "candidates_rejected"
    return "source_only", "no_semantic_candidates"
