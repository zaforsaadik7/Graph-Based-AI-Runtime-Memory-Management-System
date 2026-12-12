"""Read-only, bounded semantic snapshot catalog for M9 Step 2 history and reference checks."""

from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
from typing import Protocol

from neo4j import READ_ACCESS, Driver
from neo4j.exceptions import DriverError, Neo4jError
from pydantic import ValidationError

from memory_service.core.contracts import MemoryRecord, SourceItem
from memory_service.core.entity_resolution.models import ScopedGraph
from memory_service.core.neo4j_storage import (
    HistoryLinkKind,
    canonical_json,
    memory_record_from_properties,
    source_item_from_properties,
    stable_application_id,
)
from memory_service.core.record_schemas import SchemaError

# Prototype snapshot bounds (aligned with M8's 512 catalog row cap and M7's 32 nesting cap).
DEFAULT_MAX_SNAPSHOT_RECORDS = 512
DEFAULT_MAX_SNAPSHOT_SOURCES = 512
DEFAULT_MAX_LINEAGE_DEPTH = 32
DEFAULT_MAX_SNAPSHOT_HISTORY_EDGES = 2048
DEFAULT_MAX_SNAPSHOT_MENTIONS = 4096


class SemanticSnapshotUnavailable(RuntimeError):
    """Raised when a trustworthy scoped semantic snapshot cannot be established."""


@dataclass(frozen=True)
class SnapshotLimits:
    max_records: int = DEFAULT_MAX_SNAPSHOT_RECORDS
    max_sources: int = DEFAULT_MAX_SNAPSHOT_SOURCES
    max_lineage_depth: int = DEFAULT_MAX_LINEAGE_DEPTH
    max_history_edges: int = DEFAULT_MAX_SNAPSHOT_HISTORY_EDGES
    max_mentions: int = DEFAULT_MAX_SNAPSHOT_MENTIONS

    def __post_init__(self) -> None:
        values = (
            self.max_records,
            self.max_sources,
            self.max_lineage_depth,
            self.max_history_edges,
            self.max_mentions,
        )
        if any(type(value) is not int or value < 1 for value in values):
            raise ValueError("snapshot limits require positive integer bounds")


@dataclass(frozen=True)
class HistoryEdge:
    kind: HistoryLinkKind
    prior_memory_id: str
    newer_memory_id: str


@dataclass(frozen=True)
class StoredMention:
    memory_id: str
    entity_id: str
    mention_index: int
    mention_text: str = field(repr=False)


def record_version_digest(record: MemoryRecord) -> str:
    """Return a deterministic content/version digest for a stored MemoryRecord."""
    return stable_application_id(
        "m9-record-version", canonical_json(record.model_dump(mode="json"))
    )


@dataclass(frozen=True)
class SemanticSnapshot:
    """Immutable, bounded read-only snapshot of one authorized topic graph."""

    target: ScopedGraph
    graph_generation: int
    records: tuple[MemoryRecord, ...] = field(default=(), repr=False)
    history_edges: tuple[HistoryEdge, ...] = ()
    mentions: tuple[StoredMention, ...] = field(default=(), repr=False)
    sources: tuple[SourceItem, ...] = field(default=(), repr=False)
    records_capped: bool = False
    history_edges_capped: bool = False
    mentions_capped: bool = False
    sources_capped: bool = False
    lineage_depth_exceeded: bool = False
    lineage_cycle_detected: bool = False
    lineage_incomplete: bool = False
    complete: bool = True

    def digest(self) -> str:
        payload = {
            "scope_id": self.target.scope_id,
            "graph_id": self.target.graph_id,
            "graph_generation": self.graph_generation,
            "records": sorted(
                (record.memory_id, record_version_digest(record)) for record in self.records
            ),
            "history_edges": sorted(
                (edge.kind.value, edge.prior_memory_id, edge.newer_memory_id)
                for edge in self.history_edges
            ),
            "mentions": sorted(
                (m.memory_id, m.entity_id, m.mention_index, m.mention_text) for m in self.mentions
            ),
            "sources": sorted(
                (
                    source.source_id,
                    source.content_digest.value if source.content_digest else None,
                    source.parent_source_id,
                    source.supersedes_source_id,
                )
                for source in self.sources
            ),
        }
        return sha256(canonical_json(payload).encode("utf-8")).hexdigest()


class SemanticSnapshotCatalog(Protocol):
    def fetch(
        self,
        target: ScopedGraph,
        *,
        candidate_source_id: str,
        candidate_source_digest: str | None,
        limits: SnapshotLimits,
        timeout: float,
    ) -> SemanticSnapshot | None: ...

    def generation(self, target: ScopedGraph, *, timeout: float) -> int | None: ...


_GRAPH = """
MATCH (g:MemoryGraph {scope_id: $scope, graph_id: $graph, lifecycle_state: 'ACTIVE'})
RETURN g.directory_generation AS generation
LIMIT 2
"""

_RECORDS = """
MATCH (m:MemoryRecord {scope_id: $scope, graph_id: $graph})
RETURN properties(m) AS props
ORDER BY m.memory_id
LIMIT $limit
"""

_HISTORY_EDGES = """
MATCH (prior:MemoryRecord {scope_id: $scope, graph_id: $graph})
      -[r:UPDATES|EXTENDS]->
      (newer:MemoryRecord {scope_id: $scope, graph_id: $graph})
RETURN type(r) AS kind, prior.memory_id AS prior_id, newer.memory_id AS newer_id
ORDER BY kind, prior_id, newer_id
LIMIT $limit
"""

_MENTIONS = """
MATCH (m:MemoryRecord {scope_id: $scope, graph_id: $graph})
      -[r:MENTIONS]->
      (e:Entity {scope_id: $scope, graph_id: $graph})
RETURN m.memory_id AS memory_id, e.entity_id AS entity_id,
       r.mention_index AS mention_index, r.mention_text AS mention_text
ORDER BY memory_id, mention_index, entity_id
LIMIT $limit
"""

# M4/M5 SourceItem nodes carry scope_id and no graph_id; filter strictly by scope_id.
_SOURCES_BY_IDS = """
MATCH (s:SourceItem {scope_id: $scope})
WHERE s.source_id IN $source_ids
RETURN properties(s) AS props
ORDER BY s.source_id
LIMIT $limit
"""

_SOURCES_BY_DIGEST = """
MATCH (s:SourceItem {scope_id: $scope, digest_value: $digest})
RETURN properties(s) AS props
ORDER BY s.source_id
LIMIT $limit
"""


class Neo4jSemanticSnapshotCatalog:
    """Read-only snapshot reader backed by the existing M4/M5 Neo4j layout."""

    def __init__(self, driver: Driver, *, database: str) -> None:
        if not database.strip():
            raise ValueError("database is required")
        self._driver = driver
        self._database = database

    @staticmethod
    def _generation(tx, target: ScopedGraph) -> int | None:
        rows = list(tx.run(_GRAPH, scope=target.scope_id, graph=target.graph_id))
        if not rows:
            return None
        generation = rows[0]["generation"]
        if len(rows) != 1 or type(generation) is not int or generation < 0:
            raise SemanticSnapshotUnavailable("invalid_graph_generation")
        return generation

    def generation(self, target: ScopedGraph, *, timeout: float) -> int | None:
        try:
            with self._driver.session(
                database=self._database, default_access_mode=READ_ACCESS
            ) as session:
                with session.begin_transaction(timeout=timeout) as tx:
                    return self._generation(tx, target)
        except SemanticSnapshotUnavailable:
            raise
        except (DriverError, Neo4jError) as exc:
            raise SemanticSnapshotUnavailable("semantic_snapshot_unavailable") from exc

    def fetch(
        self,
        target: ScopedGraph,
        *,
        candidate_source_id: str,
        candidate_source_digest: str | None,
        limits: SnapshotLimits,
        timeout: float,
    ) -> SemanticSnapshot | None:
        try:
            with self._driver.session(
                database=self._database, default_access_mode=READ_ACCESS
            ) as session:
                with session.begin_transaction(timeout=timeout) as tx:
                    generation = self._generation(tx, target)
                    if generation is None:
                        return None

                    record_rows = list(
                        tx.run(
                            _RECORDS,
                            scope=target.scope_id,
                            graph=target.graph_id,
                            limit=limits.max_records + 1,
                        )
                    )
                    if len(record_rows) > limits.max_records:
                        return SemanticSnapshot(
                            target=target,
                            graph_generation=generation,
                            records_capped=True,
                            complete=False,
                        )

                    records = []
                    record_ids = set()
                    for row in record_rows:
                        record = memory_record_from_properties(row["props"])
                        if record.scope_id != target.scope_id or record.memory_id in record_ids:
                            raise SemanticSnapshotUnavailable("invalid_snapshot_record_boundary")
                        record_ids.add(record.memory_id)
                        records.append(record)

                    edge_rows = list(
                        tx.run(
                            _HISTORY_EDGES,
                            scope=target.scope_id,
                            graph=target.graph_id,
                            limit=limits.max_history_edges + 1,
                        )
                    )
                    if len(edge_rows) > limits.max_history_edges:
                        return SemanticSnapshot(
                            target=target,
                            graph_generation=generation,
                            history_edges_capped=True,
                            complete=False,
                        )
                    edges = []
                    for row in edge_rows:
                        prior_id, newer_id = row["prior_id"], row["newer_id"]
                        if (
                            prior_id not in record_ids
                            or newer_id not in record_ids
                            or prior_id == newer_id
                        ):
                            raise SemanticSnapshotUnavailable("invalid_snapshot_history_edge")
                        edges.append(HistoryEdge(HistoryLinkKind(row["kind"]), prior_id, newer_id))

                    mention_rows = list(
                        tx.run(
                            _MENTIONS,
                            scope=target.scope_id,
                            graph=target.graph_id,
                            limit=limits.max_mentions + 1,
                        )
                    )
                    if len(mention_rows) > limits.max_mentions:
                        return SemanticSnapshot(
                            target=target,
                            graph_generation=generation,
                            mentions_capped=True,
                            complete=False,
                        )
                    mentions = []
                    for row in mention_rows:
                        m_id, e_id = row["memory_id"], row["entity_id"]
                        idx, text = row["mention_index"], row["mention_text"]
                        if (
                            m_id not in record_ids
                            or not isinstance(e_id, str)
                            or not e_id.strip()
                            or type(idx) is not int
                            or idx < 0
                            or not isinstance(text, str)
                            or not text.strip()
                        ):
                            raise SemanticSnapshotUnavailable("invalid_snapshot_mention_edge")
                        mentions.append(StoredMention(m_id, e_id, idx, text))

                    (
                        sources,
                        sources_capped,
                        depth_exceeded,
                        cycle_detected,
                        lineage_incomplete,
                    ) = self._fetch_sources(
                        tx,
                        target=target,
                        records=records,
                        candidate_source_id=candidate_source_id,
                        candidate_source_digest=candidate_source_digest,
                        limits=limits,
                    )
                    complete = not (
                        sources_capped or depth_exceeded or cycle_detected or lineage_incomplete
                    )
                    return SemanticSnapshot(
                        target=target,
                        graph_generation=generation,
                        records=tuple(records),
                        history_edges=tuple(edges),
                        mentions=tuple(mentions),
                        sources=tuple(sources),
                        records_capped=False,
                        sources_capped=sources_capped,
                        lineage_depth_exceeded=depth_exceeded,
                        lineage_cycle_detected=cycle_detected,
                        lineage_incomplete=lineage_incomplete,
                        complete=complete,
                    )
        except SemanticSnapshotUnavailable:
            raise
        except (DriverError, Neo4jError, ValidationError, SchemaError, ValueError, KeyError) as exc:
            raise SemanticSnapshotUnavailable("semantic_snapshot_unavailable") from exc

    @staticmethod
    def _fetch_sources(
        tx,
        *,
        target: ScopedGraph,
        records: list[MemoryRecord],
        candidate_source_id: str,
        candidate_source_digest: str | None,
        limits: SnapshotLimits,
    ) -> tuple[list[SourceItem], bool, bool, bool, bool]:
        seed_ids = {candidate_source_id}
        for record in records:
            for ref in record.source_refs:
                seed_ids.add(ref.source_id)

        sources_by_id: dict[str, SourceItem] = {}

        def _ingest_rows(rows) -> bool:
            for row in rows:
                item = source_item_from_properties(row["props"])
                if item.scope_id != target.scope_id:
                    raise SemanticSnapshotUnavailable("invalid_snapshot_source_scope")
                if item.source_id in sources_by_id:
                    raise SemanticSnapshotUnavailable("invalid_snapshot_source_boundary")
                sources_by_id[item.source_id] = item
                if len(sources_by_id) > limits.max_sources:
                    return True
            return False

        if candidate_source_digest:
            digest_rows = list(
                tx.run(
                    _SOURCES_BY_DIGEST,
                    scope=target.scope_id,
                    digest=candidate_source_digest,
                    limit=limits.max_sources + 1,
                )
            )
            if len(digest_rows) > limits.max_sources or _ingest_rows(digest_rows):
                return [], True, False, False, False

        pending = sorted(seed_ids - sources_by_id.keys())
        if len(pending) + len(sources_by_id) > limits.max_sources:
            return [], True, False, False, False

        if pending:
            seed_rows = list(
                tx.run(
                    _SOURCES_BY_IDS,
                    scope=target.scope_id,
                    source_ids=pending,
                    limit=limits.max_sources + 1,
                )
            )
            if len(seed_rows) > limits.max_sources or _ingest_rows(seed_rows):
                return [], True, False, False, False

        # Bounded transitive walk over parent_source_id and supersedes_source_id within scope_id.
        frontier = set(sources_by_id.keys())
        depth = 0
        while frontier:
            next_ids: set[str] = set()
            for sid in frontier:
                item = sources_by_id[sid]
                for upstream in (item.parent_source_id, item.supersedes_source_id):
                    if upstream is not None and upstream not in sources_by_id:
                        next_ids.add(upstream)
            if not next_ids:
                break
            depth += 1
            if depth > limits.max_lineage_depth:
                return [], False, True, False, False
            if len(sources_by_id) + len(next_ids) > limits.max_sources:
                return [], True, False, False, False
            rows = list(
                tx.run(
                    _SOURCES_BY_IDS,
                    scope=target.scope_id,
                    source_ids=sorted(next_ids),
                    limit=limits.max_sources + 1,
                )
            )
            if len(rows) > limits.max_sources or _ingest_rows(rows):
                return [], True, False, False, False
            if next_ids - sources_by_id.keys():
                return [], False, False, False, True
            frontier = next_ids

        if _has_lineage_cycle(sources_by_id):
            return [], False, False, True, False
        if _exceeds_lineage_depth(sources_by_id, limits.max_lineage_depth):
            return [], False, True, False, False

        ordered = [sources_by_id[key] for key in sorted(sources_by_id)]
        return ordered, False, False, False, False


def _has_lineage_cycle(sources: dict[str, SourceItem]) -> bool:
    """Iteratively detect any cycle in parent_source_id / supersedes_source_id links."""
    state: dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done
    for start_id in sources:
        if state.get(start_id, 0) != 0:
            continue
        stack: list[tuple[str, int]] = [(start_id, 0)]
        state[start_id] = 1
        while stack:
            node_id, edge_idx = stack.pop()
            item = sources.get(node_id)
            upstreams = (
                tuple(
                    u for u in (item.parent_source_id, item.supersedes_source_id) if u is not None
                )
                if item is not None
                else ()
            )
            if edge_idx < len(upstreams):
                stack.append((node_id, edge_idx + 1))
                upstream = upstreams[edge_idx]
                if upstream == node_id or state.get(upstream) == 1:
                    return True
                if upstream in sources and state.get(upstream, 0) == 0:
                    state[upstream] = 1
                    stack.append((upstream, 0))
            else:
                state[node_id] = 2
    return False


def _exceeds_lineage_depth(sources: dict[str, SourceItem], max_depth: int) -> bool:
    """Iteratively verify no acyclic source lineage chain exceeds max_depth hops."""
    memo: dict[str, int] = {}
    for start_id in sources:
        if start_id in memo:
            continue
        stack: list[tuple[str, bool]] = [(start_id, False)]
        while stack:
            node_id, expanded = stack.pop()
            if node_id in memo:
                continue
            item = sources.get(node_id)
            upstreams = (
                tuple(
                    u for u in (item.parent_source_id, item.supersedes_source_id) if u is not None
                )
                if item is not None
                else ()
            )
            if expanded:
                best = 0
                for upstream in upstreams:
                    best = max(best, 1 + memo.get(upstream, 0))
                memo[node_id] = best
                if best > max_depth:
                    return True
            else:
                stack.append((node_id, True))
                for upstream in upstreams:
                    if upstream in sources and upstream not in memo:
                        stack.append((upstream, False))
    return False
