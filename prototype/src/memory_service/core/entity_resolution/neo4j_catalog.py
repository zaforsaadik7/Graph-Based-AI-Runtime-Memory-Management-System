"""Bounded, read-only entity catalog backed by the existing M4 graph layout."""

from neo4j import READ_ACCESS, Driver
from neo4j.exceptions import DriverError, Neo4jError
from pydantic import ValidationError

from memory_service.core.entity_resolution.models import (
    CatalogSlice,
    CatalogUnavailable,
    EntityEntry,
    ScopedGraph,
)
from memory_service.core.neo4j_storage import entity_node_from_properties

_GRAPH = """
MATCH (g:MemoryGraph {scope_id: $scope, graph_id: $graph, lifecycle_state: 'ACTIVE'})
RETURN g.directory_generation AS generation
LIMIT 2
"""
_ENTITIES = """
MATCH (n:Entity {scope_id: $scope, graph_id: $graph})
WHERE n.resolution_state IS NULL OR NOT n.resolution_state IN ['rejected', 'deprecated']
RETURN n { .entity_id, .graph_id, .scope_id, .canonical_name, .aliases,
           .entity_type, .resolution_state } AS entity
ORDER BY n.entity_id
LIMIT $limit
"""


class Neo4jEntityCatalog:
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
            raise CatalogUnavailable("invalid graph generation")
        return generation

    def fetch(self, target: ScopedGraph, *, limit: int, timeout: float) -> CatalogSlice | None:
        try:
            with self._driver.session(
                database=self._database, default_access_mode=READ_ACCESS
            ) as session:
                with session.begin_transaction(timeout=timeout) as tx:
                    generation = self._generation(tx, target)
                    if generation is None:
                        return None
                    rows = list(
                        tx.run(
                            _ENTITIES, scope=target.scope_id, graph=target.graph_id, limit=limit + 1
                        )
                    )
                    entries = []
                    for row in rows[:limit]:
                        properties = row["entity"]
                        if properties["aliases"] is None:
                            properties = {
                                key: value for key, value in properties.items() if key != "aliases"
                            }
                        entries.append(EntityEntry(entity_node_from_properties(properties)))
                    return CatalogSlice(generation, tuple(entries), len(rows) > limit)
        except (DriverError, Neo4jError, ValidationError, ValueError, KeyError) as exc:
            raise CatalogUnavailable("could not read scoped entity catalog") from exc

    def generation(self, target: ScopedGraph, *, timeout: float) -> int | None:
        try:
            with self._driver.session(
                database=self._database, default_access_mode=READ_ACCESS
            ) as session:
                with session.begin_transaction(timeout=timeout) as tx:
                    return self._generation(tx, target)
        except (DriverError, Neo4jError) as exc:
            raise CatalogUnavailable("could not verify graph generation") from exc
