"""Safe cleanup of stale temporary and unreferenced source objects."""

from __future__ import annotations

import time
from dataclasses import dataclass

from memory_service.core.source_intake import IntakeRepository
from memory_service.core.source_store import SourceStore


@dataclass(frozen=True)
class ReconciliationResult:
    """Counts from one bounded, explicitly invoked reconciliation pass."""

    candidates_checked: int
    referenced_kept: int
    orphan_candidates_pending: int
    orphaned_eligible: int
    orphaned_deleted: int
    staging_files_eligible: int
    staging_files_deleted: int
    dry_run: bool


class SourceReconciler:
    """Remove only aged objects proven unreferenced while holding their lock."""

    def __init__(
        self,
        source_store: SourceStore,
        repository: IntakeRepository,
        *,
        grace_period_seconds: int = 24 * 60 * 60,
    ) -> None:
        if grace_period_seconds <= 0:
            raise ValueError("grace_period_seconds must be positive")
        self.source_store = source_store
        self.repository = repository
        self.grace_period_seconds = grace_period_seconds

    def run(self, *, now: float | None = None, dry_run: bool = False) -> ReconciliationResult:
        """Clean old staging files and old orphan blobs; never delete a referenced blob."""
        current_time = time.time() if now is None else now
        cutoff = current_time - self.grace_period_seconds
        checked = 0
        kept = 0
        pending = 0
        orphaned_eligible = 0
        deleted = 0
        for candidate in self.source_store.iter_objects_older_than(cutoff):
            with self.source_store.object_lock(candidate.payload_ref):
                # Recheck age after waiting for an active intake/cleanup lock.
                if not self.source_store.object_is_older_than(candidate.payload_ref, cutoff):
                    continue
                checked += 1
                if self.repository.has_payload_reference(candidate.payload_ref):
                    if not dry_run:
                        self.source_store.clear_orphan_marker(candidate.payload_ref)
                    kept += 1
                else:
                    marked_at = (
                        self.source_store.orphan_marked_at(candidate.payload_ref)
                        if dry_run
                        else self.source_store.mark_orphan_candidate(
                            candidate.payload_ref, at=current_time
                        )
                    )
                    if marked_at is None:
                        pending += 1
                    elif current_time - marked_at >= self.grace_period_seconds:
                        orphaned_eligible += 1
                        if not dry_run and self.source_store.delete_object(candidate.payload_ref):
                            deleted += 1
                    else:
                        pending += 1
        staging_eligible = self.source_store.count_staging_older_than(cutoff)
        staging_deleted = 0 if dry_run else self.source_store.cleanup_staging(cutoff)
        return ReconciliationResult(
            candidates_checked=checked,
            referenced_kept=kept,
            orphan_candidates_pending=pending,
            orphaned_eligible=orphaned_eligible,
            orphaned_deleted=deleted,
            staging_files_eligible=staging_eligible,
            staging_files_deleted=staging_deleted,
            dry_run=dry_run,
        )
