"""Request-local authorization, deadline, and lifecycle checks."""

from collections.abc import Callable
from datetime import datetime

from memory_service.core.admission.contracts import (
    ADMISSION_PURPOSE,
    AuthorizeAdmission,
    LifecycleDecision,
    LifecyclePolicy,
    LifecycleSubject,
)
from memory_service.core.contracts import CallerContext, EffectiveAccess, LifecycleState, Operation
from memory_service.core.entity_resolution.identity_evidence import IdentityAnchor
from memory_service.core.entity_resolution.models import ScopedGraph
from memory_service.core.source_intake import IntakeDeniedError


class AdmissionHold(Exception):
    """A content-free reason that a required admission check could not pass."""


class AdmissionChecks:
    def __init__(
        self,
        caller: CallerContext,
        target: ScopedGraph,
        authorize: AuthorizeAdmission,
        lifecycle: LifecyclePolicy,
        clock: Callable[[], float],
        utcnow: Callable[[], datetime],
        seconds: float,
    ) -> None:
        self.caller = caller
        self.target = target
        self._authorize = authorize
        self._lifecycle = lifecycle
        self._clock = clock
        self._utcnow = utcnow
        self._deadline = clock() + seconds
        self.observed: dict[LifecycleSubject, LifecycleDecision] = {}

    def remaining(self) -> float:
        remaining = self._deadline - self._clock()
        if remaining <= 0:
            raise AdmissionHold("admission_deadline")
        return remaining

    def _check_access(self, access: EffectiveAccess, operation: Operation) -> None:
        principal = self.caller.principal
        expiry = principal.delegation_expires_at if principal else None
        original = self.caller.access
        if (
            principal is None
            or not isinstance(access, EffectiveAccess)
            or access.principal != principal
            or not access.permits(operation, self.target.scope_id)
            or not access.grant_epoch
            or not access.policy_version
            or (access.grant_epoch, access.policy_version)
            != (original.grant_epoch, original.policy_version)
            or (expiry is not None and expiry <= self._utcnow())
        ):
            raise IntakeDeniedError("admission scope or permission is unavailable")

    def read_context(self) -> CallerContext:
        self._check_access(self.caller.access, Operation.MEMORY_WRITE)
        for operation in (Operation.MEMORY_WRITE, Operation.RECORD_READ):
            try:
                access = self._authorize(
                    self.caller, self.target, operation, ADMISSION_PURPOSE, timeout=self.remaining()
                )
            except (OSError, LookupError) as exc:
                raise IntakeDeniedError("admission authorization is unavailable") from exc
            self._check_access(access, operation)
        self.remaining()
        return CallerContext(
            request_id=self.caller.request_id, principal=self.caller.principal, access=access
        )

    def inspect_lifecycle(self, subject: LifecycleSubject) -> LifecycleDecision:
        """Read and pin a lifecycle decision without raising on non-ACTIVE states."""
        read = self.read_context()
        try:
            result = self._lifecycle(read, self.target, subject, timeout=self.remaining())
        except IntakeDeniedError:
            raise
        except (LookupError, OSError) as exc:
            raise AdmissionHold("lifecycle_unavailable") from exc
        self.remaining()
        if (
            not isinstance(result, LifecycleDecision)
            or result.target != self.target
            or result.subject != subject
            or not isinstance(result.version, str)
            or not result.version.strip()
        ):
            raise AdmissionHold("lifecycle_unavailable")
        if self.observed.setdefault(subject, result) != result:
            raise AdmissionHold("lifecycle_changed")
        return result

    def require_active(self, subject: LifecycleSubject) -> LifecycleDecision:
        result = self.inspect_lifecycle(subject)
        if result.coverage != "complete":
            raise AdmissionHold("lifecycle_coverage_incomplete")
        if (
            result.readable is not True
            or result.retainable is not True
            or result.suppressed is not False
        ):
            raise AdmissionHold("lifecycle_restricted")
        if result.state is not LifecycleState.ACTIVE:
            raise AdmissionHold("lifecycle_inactive")
        return result

    def identity_reads(
        self, entity_ids: tuple[str, ...], anchors: tuple[IdentityAnchor, ...]
    ) -> bool:
        if any(anchor.target != self.target for anchor in anchors):
            return False
        subjects = [LifecycleSubject("entity", key) for key in entity_ids]
        subjects.extend(LifecycleSubject("source", anchor.source_id) for anchor in anchors)
        try:
            for subject in dict.fromkeys(subjects):
                self.require_active(subject)
        except AdmissionHold:
            return False
        return True

    def recheck(self) -> None:
        for subject in tuple(self.observed):
            self.inspect_lifecycle(subject)
        self.read_context()
