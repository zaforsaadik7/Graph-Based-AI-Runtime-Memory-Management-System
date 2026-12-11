"""Internal M8 contracts. Search results carry evidence and never choose an identity."""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from math import isfinite
from typing import Protocol

from memory_service.core.contracts import Locator, ValidTime
from memory_service.core.neo4j_storage import EntityNode


class Channel(StrEnum):
    IDENTIFIER = "identifier"
    NAME = "name"
    ALIAS = "alias"
    LEXICAL = "lexical"
    CONTEXT = "context"
    SEMANTIC = "semantic"


@dataclass(frozen=True)
class ScopedGraph:
    scope_id: str
    graph_id: str

    def __post_init__(self) -> None:
        if any(not value.strip() or len(value) > 255 for value in (self.scope_id, self.graph_id)):
            raise ValueError("scope and graph IDs must be nonempty and bounded")


@dataclass(frozen=True)
class Identifier:
    namespace: str
    value: str = field(repr=False)

    def __post_init__(self) -> None:
        if not self.namespace.strip() or not self.value.strip():
            raise ValueError("identifier namespace and value are required")


@dataclass(frozen=True)
class SearchAlias:
    text: str = field(repr=False)
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    # Undated legacy graph aliases supply weak hints. Only explicitly timeless aliases
    # or aliases with a source-backed interval can be labelled valid at a given time.
    timeless: bool = False

    def __post_init__(self) -> None:
        times = tuple(value for value in (self.valid_from, self.valid_to) if value is not None)
        if any(value.utcoffset() is None for value in times):
            raise ValueError("alias boundaries require timezones")
        if (self.timeless and times) or (len(times) == 2 and times[0] >= times[1]):
            raise ValueError("alias interval is inconsistent")


@dataclass(frozen=True)
class EntityEntry:
    node: EntityNode = field(repr=False)
    identifiers: tuple[Identifier, ...] = field(default=(), repr=False)
    aliases: tuple[SearchAlias, ...] = field(default=(), repr=False)
    context_terms: tuple[str, ...] = field(default=(), repr=False)


@dataclass(frozen=True)
class CatalogSlice:
    generation: int
    entries: tuple[EntityEntry, ...] = field(repr=False)
    capped: bool = False
    has_identity_metadata: bool = False
    # A trusted catalog may certify absence only for these entity types.
    covered_entity_types: frozenset[str] = frozenset()
    # Only issuer-qualified namespaces with stable, non-reassigned exact values.
    stable_namespaces: frozenset[str] = frozenset()


class Catalog(Protocol):
    def fetch(self, target: ScopedGraph, *, limit: int, timeout: float) -> CatalogSlice | None: ...

    def generation(self, target: ScopedGraph, *, timeout: float) -> int | None: ...


class CatalogUnavailable(RuntimeError):
    """A backend could not establish a trustworthy scoped graph snapshot."""


@dataclass(frozen=True)
class Mention:
    mention_id: str
    role: str
    wording: str = field(repr=False)
    source_id: str
    source_digest: str
    parser_run_id: str
    extraction_id: str
    candidate_id: str
    locator: Locator | None
    valid_time: ValidTime | None
    source_context_locator: Locator | None = None
    selector_version: str | None = None
    context: str = field(default="", repr=False)
    identifier: Identifier | None = None


@dataclass(frozen=True)
class SemanticHints:
    entity_ids: tuple[str, ...]
    complete: bool = True


class SemanticSearch(Protocol):
    """Trusted local search only. Hosted routes require their own recipient authorization."""

    def search(
        self,
        mention: Mention,
        entries: tuple[EntityEntry, ...],
        *,
        timeout: float,
    ) -> SemanticHints: ...


@dataclass(frozen=True)
class Candidate:
    entity: EntityNode = field(repr=False)
    channels: tuple[Channel, ...]
    alias_time: str | None = None
    matching_aliases: tuple[SearchAlias, ...] = field(default=(), repr=False)


@dataclass(frozen=True)
class MentionResult:
    mention: Mention
    candidates: tuple[Candidate, ...] = ()
    issues: tuple[str, ...] = ()

    @property
    def complete(self) -> bool:
        return not self.issues


@dataclass(frozen=True)
class SearchResult:
    target: ScopedGraph
    generation: int | None
    grant_epoch: str | None
    policy_version: str | None
    mentions: tuple[MentionResult, ...]
    issues: tuple[str, ...]
    elapsed_ms: int
    has_identity_metadata: bool = False
    covered_entity_types: frozenset[str] = frozenset()
    stable_namespaces: frozenset[str] = frozenset()

    @property
    def complete(self) -> bool:
        return not self.issues and all(result.complete for result in self.mentions)


@dataclass(frozen=True)
class SearchLimits:
    catalog_rows: int = 512
    candidates_per_mention: int = 12
    mentions: int = 64
    seconds: float = 2.0

    def __post_init__(self) -> None:
        counts = (self.catalog_rows, self.candidates_per_mention, self.mentions)
        if any(type(count) is not int or count < 1 for count in counts):
            raise ValueError("search limits require positive counts")
        if not isfinite(self.seconds) or self.seconds <= 0:
            raise ValueError("search deadline must be finite and positive")
