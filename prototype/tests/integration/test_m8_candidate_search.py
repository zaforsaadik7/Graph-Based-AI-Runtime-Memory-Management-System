"""Scoped search and original-source mention coverage through the M7 handoff."""

import os
from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from neo4j import GraphDatabase

from memory_service.core.contracts import Operation, ValidTime
from memory_service.core.entity_resolution.identity_evidence import IdentityAnchor, MentionReview
from memory_service.core.entity_resolution.mentions import mentions_from_report
from memory_service.core.entity_resolution.models import (
    CatalogSlice,
    CatalogUnavailable,
    Channel,
    EntityEntry,
    Identifier,
    ScopedGraph,
    SearchAlias,
    SearchLimits,
    SemanticHints,
)
from memory_service.core.entity_resolution.neo4j_catalog import Neo4jEntityCatalog
from memory_service.core.entity_resolution.resolution import IdentityOutcome, IdentityResolver
from memory_service.core.entity_resolution.search import CandidateSearch
from memory_service.core.extraction.service import ExtractionService
from memory_service.core.neo4j_storage import EntityNode
from memory_service.core.neo4j_target import is_local_bolt_uri
from memory_service.core.source_intake import IntakeDeniedError

from .test_m7_evidence_verification import _READ, _SCOPE, _WRITE, _accept, _service, _turn
from .test_m7_evidence_verification import pipeline as pipeline
from .test_m7_offline_extraction import (
    _FACT,
    _extract,
    _fact_payload,
    _ForWindows,
    _preference,
    _propose,
    _verified,
)
from .test_neo4j_source_intake import _caller

_TARGET = ScopedGraph(_SCOPE, "graph:m8")


def _entry(
    entity_id,
    name,
    *,
    target=_TARGET,
    names=(),
    aliases=(),
    identifiers=(),
    terms=(),
    state="resolved",
):
    node = EntityNode(
        entity_id=entity_id,
        graph_id=target.graph_id,
        scope_id=target.scope_id,
        canonical_name=name,
        aliases=names,
        entity_type="test",
        resolution_state=state,
    )
    return EntityEntry(node, identifiers, aliases, terms)


class _Catalog:
    def __init__(self, entries=(), *, generation=7, capped=False, current=7):
        self.slice = CatalogSlice(generation, tuple(entries), capped, has_identity_metadata=True)
        self.current = current
        self.calls = []

    def fetch(self, target, *, limit, timeout):
        self.calls.append(("fetch", target, limit))
        return self.slice

    def generation(self, target, *, timeout):
        self.calls.append(("freshness", target))
        return self.current


def _fact(subject="Project Atlas", object_name="Python", *, scope=_SCOPE):
    text = f"{subject} uses {object_name}."
    payload = _fact_payload(subject=subject, object_name=object_name)
    return _extract(replace(_verified(text), scope_id=scope), _propose("fact_claim", text, payload))


def _search(catalog, report=None, *, caller=_READ, ids=None, target=_TARGET, **options):
    if "refresh_access" not in options:
        options["refresh_access"] = lambda caller, target: caller.access
    return CandidateSearch(catalog, **options).search(
        caller=caller,
        target=target,
        report=report or _fact(),
        identifiers=ids,
    )


def _found(result, role="subject"):
    (mention,) = [item for item in result.mentions if item.mention.role == role]
    return mention, {item.entity.entity_id: item for item in mention.candidates}


def test_exact_names_and_same_name_entities_remain_separate_candidates():
    catalog = _Catalog(
        (_entry("b", "Project Atlas"), _entry("a", "Project Atlas"), _entry("py", "Python"))
    )
    result = _search(catalog)
    mention, found = _found(result)
    assert (
        result.complete
        and result.generation == 7
        and result.grant_epoch == _READ.access.grant_epoch
    )
    assert tuple(found) == ("a", "b") and all(
        item.channels == (Channel.NAME,) for item in found.values()
    )
    assert tuple(_found(result, "object")[1]) == ("py",)
    assert mention.mention.wording == "Project Atlas" and not hasattr(mention, "selected_entity")


def test_alias_lexical_context_and_semantic_remain_distinct_rank_signals():
    catalog = _Catalog(
        (
            _entry(
                "alias", "Atlas Service", aliases=(SearchAlias("Project Atlas", timeless=True),)
            ),
            _entry("noise", "Project Atlos"),
            _entry("context", "Migration project", terms=("Python",)),
            _entry("semantic", "Accounting Service"),
        )
    )

    class Semantic:
        def search(self, mention, entries, *, timeout):
            assert {item.node.scope_id for item in entries} == {_SCOPE}
            return SemanticHints(("semantic",))

    result = _search(catalog, semantic=Semantic())
    _, observed = _found(result)
    assert tuple(observed) == ("alias", "noise", "context", "semantic")
    assert [(item.channels, item.alias_time) for item in observed.values()] == [
        ((Channel.ALIAS,), "valid"),
        ((Channel.LEXICAL,), None),
        ((Channel.CONTEXT,), None),
        ((Channel.SEMANTIC,), None),
    ]


def test_namespaced_identifiers_are_exact_and_require_source_wording():
    report = _fact("EMP-731")
    mention, _ = tuple(mentions_from_report(report))
    catalog = _Catalog(
        (
            _entry("one", "Maya", identifiers=(Identifier("org-a:staff", "EMP-731"),)),
            _entry("two", "Mira", identifiers=(Identifier("org-b:staff", "EMP-731"),)),
            _entry("three", "Maya", identifiers=(Identifier("org-a:staff", "EMP-846"),)),
        )
    )
    _, found = _found(
        _search(catalog, report, ids={mention.mention_id: Identifier("org-a:staff", "EMP-731")})
    )
    assert tuple(found) == ("one",) and found["one"].channels == (Channel.IDENTIFIER,)
    assert not _found(_search(catalog, report))[1]
    invalid, _ = _found(
        _search(catalog, report, ids={mention.mention_id: Identifier("org-a:staff", "EMP-846")})
    )
    assert invalid.issues == ("identifier_not_in_mention",)


def test_unavailable_namespace_cannot_look_like_a_complete_empty_lookup():
    report = _fact("EMP-731")
    mention, _ = tuple(mentions_from_report(report))
    catalog = _Catalog()
    catalog.slice = replace(catalog.slice, has_identity_metadata=False)

    class Semantic:
        def search(self, item, entries, *, timeout):
            assert item.identifier is None
            return SemanticHints(())

    result = _search(
        catalog,
        report,
        ids={mention.mention_id: Identifier("org-a:staff", "EMP-731")},
        semantic=Semantic(),
    )
    row, found = _found(result)
    assert not result.complete and not result.has_identity_metadata and not found
    assert row.issues == ("identifier_namespace_unavailable",)


@pytest.mark.parametrize("changed_at", ["semantic", "return"])
def test_grant_changes_fence_semantic_access_and_final_results(changed_at):
    calls = []

    class Semantic:
        def search(self, mention, entries, *, timeout):
            calls.append(mention.role)
            return SemanticHints(())

    checks = 0

    def refresh(caller, target):
        nonlocal checks
        checks += 1
        if (changed_at == "semantic" and checks == 2) or (changed_at == "return" and checks == 4):
            return caller.access.model_copy(update={"grant_epoch": "revoked-snapshot"})
        return caller.access

    with pytest.raises(IntakeDeniedError, match="authorization changed"):
        _search(
            _Catalog((_entry("atlas", "Project Atlas"),)),
            semantic=Semantic(),
            refresh_access=refresh,
        )
    assert calls == ([] if changed_at == "semantic" else ["subject", "object"])


def test_search_requires_reauthorization_callback():
    with pytest.raises(TypeError, match="refresh_access"):
        CandidateSearch(_Catalog(), semantic=object())


def test_rejected_and_deprecated_entities_cannot_rank_or_reach_semantic_search():
    catalog = _Catalog(
        (
            _entry("resolved", "Project Atlas"),
            _entry("pending", "Project Atlas", state="pending"),
            _entry("rejected", "Project Atlas", state="rejected"),
            _entry("deprecated", "Project Atlas", state="deprecated"),
        )
    )

    class Semantic:
        def search(self, mention, entries, *, timeout):
            assert {entry.node.entity_id for entry in entries} == {"resolved", "pending"}
            return SemanticHints(())

    assert set(_found(_search(catalog, semantic=Semantic()))[1]) == {"resolved", "pending"}


@pytest.mark.parametrize(
    "year,time_state", [(2024, "absent"), (2025, "valid"), (2026, "absent"), (None, "unknown")]
)
def test_versioned_aliases_respect_half_open_time_and_do_not_reappear_as_legacy(year, time_state):
    start, end = (datetime(y, 1, 1, tzinfo=UTC) for y in (2025, 2026))
    alias = SearchAlias("Maya", valid_from=start, valid_to=end)
    entity = _entry("dated", "Different Name", names=("Maya",), aliases=(alias,))
    report = _fact("Maya")
    if year:
        time = ValidTime(start=datetime(year, 1, 1, tzinfo=UTC), precision="exact")
        report = replace(report, outcomes=(replace(report.outcomes[0], valid_time=time),))
    _, candidates = _found(_search(_Catalog((entity,)), report))
    if time_state == "absent":
        assert not candidates
    else:
        assert candidates["dated"].alias_time == time_state


def test_expired_exact_alias_cannot_resurface_through_context_or_semantic_hints():
    alias = SearchAlias("Maya", valid_to=datetime(2025, 1, 1, tzinfo=UTC))
    past = _entry("past", "Different Name", names=("Maya",), aliases=(alias,), terms=("Python",))
    same_canonical_name = _entry("canonical", "Maya", names=("Maya",), aliases=(alias,))
    report = _fact("Maya")
    time = ValidTime(start=datetime(2026, 1, 1, tzinfo=UTC), precision="exact")
    report = replace(report, outcomes=(replace(report.outcomes[0], valid_time=time),))

    class Semantic:
        def search(self, mention, entries, *, timeout):
            assert all(not entry.aliases and "Maya" not in entry.node.aliases for entry in entries)
            if mention.role == "subject":
                assert [entry.node.entity_id for entry in entries] == ["canonical"]
            return SemanticHints(tuple(entry.node.entity_id for entry in entries))

    _, found = _found(_search(_Catalog((past, same_canonical_name)), report, semantic=Semantic()))
    assert tuple(found) == ("canonical",)
    assert found["canonical"].channels == (Channel.NAME, Channel.SEMANTIC)
    assert found["canonical"].alias_time is None


def test_role_search_without_verified_source_bytes_stays_incomplete():
    report = _fact()
    unverified = replace(report, evidence=replace(report.evidence, source_bytes_verified=False))
    catalog = _Catalog()
    result = _search(catalog, unverified)
    assert result.issues == ("extraction_coverage_incomplete",) and not result.mentions
    assert not catalog.calls


def test_bangla_alias_preserves_spelling_and_original_utf8_offsets():
    # Use a Unicode mention fixture independently of M7's narrow support grammar.
    text = "নোট 🙂 মায়া uses Python."
    template = _fact()
    original = _verified(text, status="verified")
    evidence = replace(original, scope_id=_SCOPE)
    unit = evidence.blocks[0].evidence
    candidate = template.outcomes[0]
    payload = candidate.payload
    subject, target = payload.proposition.arguments
    subject = subject.model_copy(update={"value": subject.value.model_copy(update={"text": "মায়া"})})
    payload = payload.model_copy(
        update={
            "proposition": payload.proposition.model_copy(
                update={
                    "arguments": (subject, target),
                }
            )
        }
    )
    bound = replace(candidate.citations[0], locator=unit.locator, quote=text)
    report = replace(
        template,
        evidence=evidence,
        outcomes=(replace(candidate, payload=payload, citations=(bound,)),),
    )
    result = _search(_Catalog((_entry("maya", "Maya", names=("মায়া",)),)), report)
    row, observed = _found(result)
    assert (
        observed["maya"].channels == (Channel.ALIAS,) and observed["maya"].alias_time == "unknown"
    )
    coords = row.mention.locator.coordinates
    assert text.encode()[coords["byte_start"] : coords["byte_end"]] == "মায়া".encode()


def test_repeated_surface_forms_keep_roles_and_hold_inexact_locations():
    report = _fact("Maya", "Maya")
    result = _search(_Catalog((_entry("maya", "Maya"),)), report)
    assert {item.mention.role for item in result.mentions} == {"subject", "object"}
    assert len({item.mention.mention_id for item in result.mentions}) == 2
    assert all(
        item.issues == ("mention_location_unverified",)
        and not item.candidates
        and item.mention.source_context_locator is not None
        for item in result.mentions
    )


def test_preference_keeps_holder_and_ignores_literal_values():
    text = "Maya prefers CSV for weekly exports."
    report = _extract(replace(_verified(text), scope_id=_SCOPE), _preference())
    assert [(item.role, item.wording) for item in mentions_from_report(report)] == [
        ("holder", "Maya")
    ]


def test_authorization_and_report_scope_gate_before_catalog_and_semantic_calls():
    catalog = _Catalog()
    with pytest.raises(IntakeDeniedError):
        _search(catalog, caller=_WRITE)
    with pytest.raises(IntakeDeniedError):
        _search(catalog, _fact(scope="foreign"))
    with pytest.raises(IntakeDeniedError):
        _search(catalog, target=ScopedGraph("foreign", _TARGET.graph_id))
    assert not catalog.calls


@pytest.mark.parametrize(
    "target", [ScopedGraph("foreign", _TARGET.graph_id), ScopedGraph(_SCOPE, "different-topic")]
)
def test_foreign_catalog_row_never_reaches_semantic_comparison(target):
    class Semantic:
        def search(self, mention, entries, *, timeout):
            pytest.fail("scope validation must happen first")

    catalog = _Catalog((_entry("foreign", "Project Atlas", target=target),))
    result = _search(catalog, semantic=Semantic())
    assert result.issues == ("invalid_catalog_boundary",) and not _found(result)[1]
    assert len(catalog.calls) == 1


@pytest.mark.parametrize("semantic_state", ["foreign", "timeout", "partial"])
def test_optional_semantic_channel_cannot_inject_or_hide_incomplete_results(semantic_state):
    class Semantic:
        def search(self, mention, entries, *, timeout):
            if semantic_state == "timeout":
                raise TimeoutError
            if semantic_state == "foreign":
                return SemanticHints(("outside",))
            return SemanticHints(("atlas",), complete=False)

    result = _search(_Catalog((_entry("atlas", "Project Atlas"),)), semantic=Semantic())
    row, found = _found(result)
    assert not result.complete and tuple(found) == ("atlas",)
    assert row.issues == (
        {
            "foreign": "invalid_semantic_candidates",
            "timeout": "semantic_unavailable",
            "partial": "semantic_incomplete",
        }[semantic_state],
    )


def test_complete_no_match_is_distinct_from_caps_stale_and_partial_source():
    report = _fact()
    empty = _search(_Catalog(), report)
    assert empty.complete and empty.generation == 7 and not _found(empty)[1]
    stale = _search(_Catalog((_entry("a", "Project Atlas"),), current=8), report)
    assert stale.issues == ("catalog_stale",) and not _found(stale)[1]
    capped = _search(_Catalog(capped=True), report)
    assert capped.issues == ("catalog_limit",) and not capped.complete
    partial = _search(
        _Catalog(), replace(report, evidence=replace(report.evidence, status="partial"))
    )
    assert partial.issues == ("extraction_coverage_incomplete",) and not partial.complete


def test_candidate_and_mention_caps_are_visible_and_stable():
    entries = (_entry("b", "Project Atlas"), _entry("a", "Project Atlas"))
    limits = SearchLimits(mentions=1, candidates_per_mention=1)
    reports = [
        _search(_Catalog(order), limits=limits) for order in (entries, tuple(reversed(entries)))
    ]
    for result in reports:
        assert result.issues == ("mention_limit",) and len(result.mentions) == 1
        row, found = _found(result)
        assert row.issues == ("candidate_limit",) and tuple(found) == ("a",)
    assert reports[0].mentions == reports[1].mentions


@pytest.mark.parametrize(
    "failure,issue", [(TimeoutError, "search_timeout"), (CatalogUnavailable, "catalog_unavailable")]
)
def test_catalog_failure_never_returns_a_complete_empty_search(failure, issue):
    class Failing(_Catalog):
        def fetch(self, target, *, limit, timeout):
            raise failure

    result = _search(Failing())
    assert result.issues == (issue,) and not result.complete and not _found(result)[1]


@pytest.mark.skipif(
    os.name != "nt" or not os.environ.get("NEO4J_PASSWORD"),
    reason="requires the Windows parser and configured local Neo4j",
)
def test_live_neo4j_search_from_real_windows_m7_report_is_read_only(pipeline):
    uri = os.environ.get("NEO4J_URI", "bolt://127.0.0.1:7687")
    assert is_local_bolt_uri(uri)
    database = os.environ.get("NEO4J_DATABASE", "neo4j")
    intake, _ = pipeline
    source_bytes = _turn(_FACT, speaker="মায়া") + b"\r\n"
    receipt = _accept(intake, source_bytes, filename="mentions.jsonl", media="application/jsonl")
    report = ExtractionService(_service(intake), _ForWindows()).extract_accepted_source(
        caller=_READ,
        intake_id=receipt.intake_id,
        scope_id=_SCOPE,
    )
    graph, other_graph, foreign = (uuid4().hex for _ in range(3))
    rows = [
        {
            "entity_id": uuid4().hex,
            "scope_id": scope,
            "graph_id": graph_id,
            "canonical_name": "Project Atlas",
            "aliases": [],
            "entity_type": "project",
            "resolution_state": "resolved",
        }
        for scope, graph_id in ((_SCOPE, graph), (_SCOPE, other_graph), (foreign, graph))
    ]
    with GraphDatabase.driver(
        uri,
        auth=(os.getenv("NEO4J_USERNAME", "neo4j"), os.environ["NEO4J_PASSWORD"]),
        telemetry_disabled=True,
    ) as driver:
        with driver.session(database=database) as session:

            def inventory():
                return session.run(
                    "MATCH (n) WHERE n.graph_id IN $ids "
                    "RETURN elementId(n) AS id, properties(n) AS props "
                    "ORDER BY id",
                    ids=[graph, other_graph],
                ).data()

            try:
                session.run(
                    "CREATE (:MemoryGraph {graph_id:$graph,scope_id:$scope,"
                    "lifecycle_state:'ACTIVE',directory_generation:13,topic_key:$graph})",
                    graph=graph,
                    scope=_SCOPE,
                ).consume()
                session.run(
                    "UNWIND $rows AS row CREATE (n:Entity) SET n = row", rows=rows
                ).consume()
                before = inventory()
                catalog = Neo4jEntityCatalog(driver, database=database)
                result = _search(catalog, report, target=ScopedGraph(_SCOPE, graph))
                subject, found = _found(result)
                assert tuple(found) == (rows[0]["entity_id"],) and result.generation == 13
                assert not result.has_identity_metadata
                assert result.issues == ("extraction_coverage_incomplete",)
                loc = subject.mention.locator.coordinates
                assert source_bytes[loc["byte_start"] : loc["byte_end"]] == b"Project Atlas"
                target = ScopedGraph(_SCOPE, graph)
                mention = subject.mention
                anchor = IdentityAnchor(
                    target,
                    mention.source_id,
                    mention.source_digest,
                    "test-source-origin",
                    mention.locator,
                    mention.selector_version,
                )
                resolver = IdentityResolver(
                    CandidateSearch(catalog, refresh_access=lambda caller, target: caller.access)
                )
                reviewed = MentionReview(mention.mention_id, anchor, "project", True)
                batch = resolver.resolve(
                    caller=_READ,
                    target=target,
                    report=report,
                    reviewed_mentions={reviewed.mention_id: reviewed},
                )
                (decision,) = [item for item in batch.decisions if item.mention.role == "subject"]
                assert (decision.outcome, decision.reason) == (
                    IdentityOutcome.UNRESOLVED,
                    "identity_coverage_unavailable",
                )
                assert decision.entity_id is None and not decision.source_anchors
                assert resolver.is_current(_READ, batch.fence)
                unauthorized = _caller(frozenset({foreign}), Operation.RECORD_READ)
                with pytest.raises(IntakeDeniedError):
                    _search(catalog, report, target=ScopedGraph(_SCOPE, graph), caller=unauthorized)
                with pytest.raises(IntakeDeniedError):
                    resolver.resolve(caller=unauthorized, target=target, report=report)
                assert inventory() == before
                session.run(
                    "MATCH (g:MemoryGraph {scope_id:$scope,graph_id:$graph}) "
                    "MATCH (n:Entity {scope_id:$scope,graph_id:$graph,entity_id:$entity}) "
                    "SET n.aliases = ['Atlas workspace'], g.directory_generation = 14",
                    scope=_SCOPE,
                    graph=graph,
                    entity=rows[0]["entity_id"],
                ).consume()
                assert not resolver.is_current(_READ, batch.fence)
            finally:
                session.run(
                    "MATCH (n:Entity) WHERE n.entity_id IN $ids DELETE n",
                    ids=[row["entity_id"] for row in rows],
                ).consume()
                session.run(
                    "MATCH (n:MemoryGraph {graph_id:$graph,scope_id:$scope}) DELETE n",
                    graph=graph,
                    scope=_SCOPE,
                ).consume()
