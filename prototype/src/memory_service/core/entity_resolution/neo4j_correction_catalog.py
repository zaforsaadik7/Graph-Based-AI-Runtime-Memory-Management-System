"""Read-only live baseline for the current M4 graph layout."""

from memory_service.core.entity_resolution.correction_models import CorrectionIntent, CorrectionRead
from memory_service.core.entity_resolution.models import ScopedGraph
from memory_service.core.entity_resolution.neo4j_catalog import Neo4jEntityCatalog


class Neo4jCorrectionCatalog:
    """Read scoped graph state and report missing correction coverage on M4."""

    def __init__(self, catalog: Neo4jEntityCatalog) -> None:
        self._catalog = catalog

    def read(
        self, target: ScopedGraph, intent: CorrectionIntent, *, limit: int, timeout: float
    ) -> CorrectionRead:
        generation = self._catalog.generation(target, timeout=timeout)
        return CorrectionRead(
            target=target,
            generation=generation,
            issue="target_unavailable" if generation is None else "impact_coverage_unavailable",
        )
