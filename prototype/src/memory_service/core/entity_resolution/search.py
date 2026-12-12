"""Read and rank evidence-backed entity candidates inside one authorized topic graph."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from difflib import SequenceMatcher
from itertools import islice
from math import isfinite
from time import monotonic

from memory_service.core.contracts import (
    CallerContext,
    EffectiveAccess,
    Operation,
    TimePrecision,
    ValidTime,
)
from memory_service.core.entity_resolution.mentions import mentions_from_report
from memory_service.core.entity_resolution.models import (
    Candidate,
    Catalog,
    CatalogUnavailable,
    Channel,
    EntityEntry,
    Identifier,
    Mention,
    MentionResult,
    ScopedGraph,
    SearchAlias,
    SearchLimits,
    SearchResult,
    SemanticSearch,
)
from memory_service.core.extraction.recovery import OfflineExtractionRecovery, RecoveryHandle
from memory_service.core.extraction.service import ExtractionReport
from memory_service.core.relation_registry import ResolutionState
from memory_service.core.source_intake import IntakeDeniedError

_MAX_NAME = 256
_MAX_ATTRIBUTES = 32
_WORD = re.compile(r"(?<!\w)\w+(?!\w)")
_SEARCHABLE = {ResolutionState.RESOLVED, ResolutionState.PENDING}


def _normal(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).casefold().split())


def alias_status(alias: SearchAlias, time: ValidTime | None) -> str:
    if alias.timeless:
        return "valid"
    if (alias.valid_from is None and alias.valid_to is None) or (
        time is None or time.precision != TimePrecision.EXACT or time.start is None
    ):
        return "unknown"
    if alias.valid_to is not None and time.start >= alias.valid_to:
        return "expired"
    if alias.valid_from is not None and time.start < alias.valid_from:
        return "unknown" if time.end is not None and time.end >= alias.valid_from else "future"
    if alias.valid_to is not None and time.end is not None and time.end >= alias.valid_to:
        return "unknown"
    return "valid"


def _has_identifier(mention: Mention, entry: EntityEntry) -> bool:
    identifier = mention.identifier
    return identifier is not None and (
        identifier in entry.identifiers
        or (identifier.namespace == "m8:entity-id" and identifier.value == entry.node.entity_id)
    )


def _time_scoped_entry(mention: Mention, entry: EntityEntry, query: str) -> EntityEntry | None:
    active = tuple(
        alias
        for alias in entry.aliases
        if alias_status(alias, mention.valid_time) not in {"future", "expired"}
    )
    registered = {_normal(alias.text) for alias in entry.aliases}
    legacy = tuple(text for text in entry.node.aliases if _normal(text) not in registered)
    if (
        query in registered
        and not any(_normal(alias.text) == query for alias in active)
        and query != _normal(entry.node.canonical_name)
        and not _has_identifier(mention, entry)
    ):
        return None
    # Keep dated aliases out of an undated legacy view, including for semantic search.
    return replace(entry, aliases=active, node=entry.node.model_copy(update={"aliases": legacy}))


def _local_channels(mention: Mention, entry: EntityEntry) -> tuple[set[Channel], str | None]:
    query = _normal(mention.wording)
    channels = set()
    if _has_identifier(mention, entry):
        channels.add(Channel.IDENTIFIER)
    canonical = _normal(entry.node.canonical_name)
    if query == canonical:
        channels.add(Channel.NAME)
    names = [canonical]
    alias_time = None
    for alias in (*entry.aliases, *(SearchAlias(text) for text in entry.node.aliases)):
        status = alias_status(alias, mention.valid_time)
        if status in {"future", "expired"}:
            continue
        alias_name = _normal(alias.text)
        names.append(alias_name)
        if query == alias_name:
            channels.add(Channel.ALIAS)
            if alias_time != "valid":
                alias_time = status
    if (
        not channels.intersection({Channel.NAME, Channel.ALIAS})
        and len(query) >= 4
        and any(
            SequenceMatcher(None, query, name, autojunk=False).ratio() >= 0.76 for name in names
        )
    ):
        channels.add(Channel.LEXICAL)
    context = _normal(mention.context)
    words = set(_WORD.findall(context)) - set(_WORD.findall(query))
    if any(
        (term := _normal(value)) in words
        or (
            " " in term
            and re.search(rf"(?<!\w){re.escape(term)}(?!\w)", context)
            and term not in query
        )
        for value in entry.context_terms
    ):
        channels.add(Channel.CONTEXT)
    return channels, alias_time


def _catalog_safe(entries: tuple[EntityEntry, ...], target: ScopedGraph, limit: int) -> bool:
    if len(entries) > limit:
        return False
    seen = set()
    for entry in entries:
        node = entry.node
        if (node.scope_id, node.graph_id) != (
            target.scope_id,
            target.graph_id,
        ) or node.entity_id in seen:
            return False
        seen.add(node.entity_id)
    return True


def _entry_bounded(entry: EntityEntry) -> bool:
    if (
        max(
            len(entry.node.aliases),
            len(entry.aliases),
            len(entry.context_terms),
            len(entry.identifiers),
        )
        > _MAX_ATTRIBUTES
    ):
        return False
    values = (
        entry.node.canonical_name,
        *entry.node.aliases,
        *(alias.text for alias in entry.aliases),
        *entry.context_terms,
        *(
            part
            for identifier in entry.identifiers
            for part in (identifier.namespace, identifier.value)
        ),
    )
    return all(0 < len(value) <= _MAX_NAME and bool(_normal(value)) for value in values)


class CandidateSearch:
    """Internal service operating on a trusted M7 report and the server's selected graph."""

    def __init__(
        self,
        catalog: Catalog,
        *,
        refresh_access: Callable[[CallerContext, ScopedGraph], EffectiveAccess],
        recovery: OfflineExtractionRecovery | None = None,
        limits: SearchLimits | None = None,
        semantic: SemanticSearch | None = None,
        clock: Callable[[], float] = monotonic,
        utcnow: Callable[[], datetime] | None = None,
    ) -> None:
        self._catalog = catalog
        self._limits = limits if limits is not None else SearchLimits()
        self._semantic = semantic
        self._clock = clock
        self._utcnow = utcnow if utcnow is not None else lambda: datetime.now(UTC)
        self._refresh_access = refresh_access
        self._recovery = recovery

    def _authorize(self, caller: CallerContext, scope: str) -> None:
        expiry = caller.principal.delegation_expires_at if caller.principal else None
        if (
            not scope
            or not caller.access.permits(Operation.RECORD_READ, scope)
            or (expiry is not None and expiry <= self._utcnow())
        ):
            raise IntakeDeniedError("entity search is not authorized for this scope")

    def _recheck_access(self, caller: CallerContext, target: ScopedGraph) -> None:
        self._authorize(caller, target.scope_id)
        latest = self._refresh_access(caller, target)
        if (
            latest.principal != caller.principal
            or not latest.permits(Operation.RECORD_READ, target.scope_id)
            or latest.policy_version != caller.access.policy_version
            or latest.grant_epoch != caller.access.grant_epoch
        ):
            raise IntakeDeniedError("entity search authorization changed during the request")

    def recheck(
        self,
        caller: CallerContext,
        target: ScopedGraph,
        *,
        generation: int | None = None,
        timeout: float = 0,
    ) -> bool:
        """Check authorization and, when requested, refresh the graph generation."""
        if generation is None:
            self._recheck_access(caller, target)
            return True
        current = self.graph_generation(caller, target, timeout=timeout)
        return type(generation) is int and generation == current

    def graph_generation(
        self, caller: CallerContext, target: ScopedGraph, *, timeout: float
    ) -> int | None:
        """Read an active scoped graph's generation without searching entities."""
        self._recheck_access(caller, target)
        if not isfinite(timeout) or timeout <= 0:
            return None
        seconds = min(self._limits.seconds, timeout)
        started = self._clock()
        try:
            current = self._catalog.generation(target, timeout=seconds)
        except (CatalogUnavailable, TimeoutError):
            current = None
        self._recheck_access(caller, target)
        if type(current) is int and current >= 0 and self._clock() - started < seconds:
            return current
        return None

    def search(
        self,
        *,
        caller: CallerContext,
        target: ScopedGraph,
        report: ExtractionReport,
        recovery_handle: RecoveryHandle | None = None,
        candidate_ids: frozenset[str] | None = None,
        identifiers: Mapping[str, Identifier] | None = None,
        identity_lookup: bool = False,
        timeout: float | None = None,
    ) -> SearchResult:
        """Search for exact-source mentions and server-attested identifiers.

        Identity decisions retain dated name candidates until a reviewed reference time
        can be applied. That lookup uses the local catalog only. For recovery work,
        read the parent coverage from the configured service without resuming work.
        """
        started = self._clock()
        seconds = (
            min(self._limits.seconds, timeout) if timeout is not None else self._limits.seconds
        )
        self._recheck_access(caller, target)
        if (
            report.evidence.scope_id != target.scope_id
            or report.evidence.parser_run.source_id != report.evidence.source_id
        ):
            raise IntakeDeniedError("extraction report does not match the authorized source scope")
        recovered_complete = False
        if recovery_handle is not None:
            if (
                not isinstance(recovery_handle, RecoveryHandle)
                or recovery_handle.scope_id != target.scope_id
                or recovery_handle.operation_id != report.recovery_operation_id
                or self._recovery is None
            ):
                raise IntakeDeniedError("recovery handle does not match the extraction report")
            recovery = self._recovery.observe(recovery_handle, caller=caller)
            if recovery.results and not recovery.contains_report(report):
                raise IntakeDeniedError("recovery operation does not contain the extraction report")
            recovered_complete = recovery.source_coverage != "incomplete"
        mentions = (
            item
            for item in mentions_from_report(report)
            if candidate_ids is None or item.candidate_id in candidate_ids
        )
        observations = list(islice(mentions, self._limits.mentions + 1))
        issues = []
        if (
            not report.evidence.source_bytes_verified
            or report.evidence.status != "verified"
            or report.status not in {"eligible", "complete_empty", "work_empty"}
            or (report.recovery_operation_id is not None and not recovered_complete)
        ):
            issues.append("extraction_coverage_incomplete")
        if len(observations) > self._limits.mentions:
            issues.append("mention_limit")
            observations.pop()
        if identifiers is not None:
            observations = [
                replace(item, identifier=identifiers.get(item.mention_id)) for item in observations
            ]

        def finish(generation, results, extra=None, *, snapshot=None):
            self._recheck_access(caller, target)
            return SearchResult(
                target,
                generation,
                caller.access.grant_epoch,
                caller.access.policy_version,
                tuple(results),
                tuple(issues) + ((extra,) if extra else ()),
                round(max(0, (self._clock() - started) * 1000)),
                snapshot.has_identity_metadata if snapshot else False,
                snapshot.covered_entity_types if snapshot else frozenset(),
                snapshot.stable_namespaces if snapshot else frozenset(),
            )

        def held(reason):
            return (MentionResult(mention, issues=(reason,)) for mention in observations)

        if not observations:
            return finish(None, ())

        def remaining() -> float:
            return seconds - (self._clock() - started)

        try:
            timeout = remaining()
            if timeout <= 0:
                raise TimeoutError
            snapshot = self._catalog.fetch(target, limit=self._limits.catalog_rows, timeout=timeout)
            if snapshot is None:
                return finish(None, held("target_unavailable"), "target_unavailable")
            if not _catalog_safe(snapshot.entries, target, self._limits.catalog_rows):
                return finish(None, held("invalid_catalog_boundary"), "invalid_catalog_boundary")
            eligible = tuple(
                entry for entry in snapshot.entries if entry.node.resolution_state in _SEARCHABLE
            )
            entries = tuple(entry for entry in eligible if _entry_bounded(entry))
            if len(entries) != len(eligible):
                issues.append("catalog_value_limit")
            if snapshot.capped:
                issues.append("catalog_limit")
            results = tuple(
                replace(
                    self._search_mention(
                        replace(item, valid_time=None) if identity_lookup else item,
                        entries,
                        remaining,
                        caller,
                        target,
                        has_identity_metadata=snapshot.has_identity_metadata,
                        use_semantic=not identity_lookup,
                    ),
                    mention=item,
                )
                for item in observations
            )
            timeout = remaining()
            if timeout <= 0:
                raise TimeoutError
            generation = self._catalog.generation(target, timeout=timeout)
            if remaining() <= 0:
                raise TimeoutError
            if generation != snapshot.generation:
                return finish(None, held("catalog_stale"), "catalog_stale")
        except TimeoutError:
            return finish(None, held("search_timeout"), "search_timeout")
        except CatalogUnavailable:
            return finish(None, held("catalog_unavailable"), "catalog_unavailable")
        return finish(generation, results, snapshot=snapshot)

    def _search_mention(
        self,
        mention: Mention,
        entries: tuple[EntityEntry, ...],
        remaining: Callable[[], float],
        caller: CallerContext,
        target: ScopedGraph,
        *,
        has_identity_metadata: bool,
        use_semantic: bool,
    ) -> MentionResult:
        if mention.locator is None:
            return MentionResult(mention, issues=("mention_location_unverified",))
        if len(mention.wording) > _MAX_NAME:
            return MentionResult(mention, issues=("mention_value_limit",))
        if mention.identifier is not None and mention.identifier.value != mention.wording:
            return MentionResult(mention, issues=("identifier_not_in_mention",))
        query = _normal(mention.wording)
        visible = []
        for entry in entries:
            if remaining() <= 0:
                raise TimeoutError
            if (scoped := _time_scoped_entry(mention, entry, query)) is not None:
                visible.append(scoped)
        entries = tuple(visible)
        hints = set()
        issues = []
        namespace_unavailable = (
            mention.identifier is not None
            and mention.identifier.namespace != "m8:entity-id"
            and not has_identity_metadata
        )
        if namespace_unavailable:
            issues.append("identifier_namespace_unavailable")
        if use_semantic and self._semantic is not None and not namespace_unavailable:
            self._recheck_access(caller, target)
            timeout = remaining()
            if timeout <= 0:
                raise TimeoutError
            try:
                observed = self._semantic.search(mention, entries, timeout=timeout)
            except (TimeoutError, CatalogUnavailable):
                issues.append("semantic_unavailable")
            else:
                allowed = {entry.node.entity_id for entry in entries}
                if len(observed.entity_ids) <= len(entries) and set(observed.entity_ids) <= allowed:
                    hints.update(observed.entity_ids)
                    if not observed.complete:
                        issues.append("semantic_incomplete")
                else:
                    issues.append("invalid_semantic_candidates")

        candidates = []
        for entry in entries:
            if remaining() <= 0:
                raise TimeoutError
            channels, alias_time = _local_channels(mention, entry)
            if entry.node.entity_id in hints:
                channels.add(Channel.SEMANTIC)
            if channels:
                candidates.append(
                    Candidate(
                        entry.node,
                        tuple(channel for channel in Channel if channel in channels),
                        alias_time,
                        tuple(alias for alias in entry.aliases if _normal(alias.text) == query),
                    )
                )
        candidates.sort(
            key=lambda item: (
                tuple(channel not in item.channels for channel in Channel),
                item.entity.entity_id,
            )
        )
        limit = self._limits.candidates_per_mention
        if len(candidates) > limit:
            issues.append("candidate_limit")
        return MentionResult(mention, tuple(candidates[:limit]), tuple(issues))
